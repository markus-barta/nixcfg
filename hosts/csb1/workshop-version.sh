# shellcheck shell=bash disable=SC2154 # root, versions, whole, arch and compose come from workshop.nix
# A new version of the workshop's program goes live, or the version before comes back by itself (OPS-1183). Used by workshop.nix.
# Everything around the program (user, limits, folders, routes, keys) stays in the reviewed compose spec, which names one
# local image: workshop:live. This command is the only thing that moves that name.
# Exit code 0: it runs. 2: nothing changed. 3: the version from before runs again. 4, or any other: somebody must look.
usage() {
  echo "usage: sudo workshop-version put ARCHIVE.tar.gz SHA256 [--new-tables] | back | list" >&2
  exit 2
}
[ "$(id -u)" = 0 ] || usage
new_tables=no
case "${1:-} $# ${4:-}" in
"put 3 " | "back 1 " | "list 1 ") ;;
"put 4 --new-tables") new_tables=yes ;; # only by hand
*) usage ;;
esac
number='^[0-9]{12}\.[0-9]+\.[0-9]+$'
# Newest first.
kept() { find "$versions" -maxdepth 1 -name '[0-9]*.tar' -printf '%f\n' | sed 's/\.tar$//' | sort -rV; }
running() { docker ps -a --filter 'name=^workshop$' --format '{{.Label "org.opencontainers.image.version"}} {{.Status}}'; }
if [ "$1" = list ]; then
  echo "now:  $(running)"
  echo "kept: $(kept | tr '\n' ' ')"
  exit 0
fi

# In a unit of its own: a lost connection must not stop it halfway, and there is never a second one.
if [ -z "${WORKSHOP_VERSION_UNIT:-}" ]; then
  if [ "$1" = put ]; then
    file=$(realpath -e "$2") || exit 2
    set -- put "$file" "${@:3}"
  fi
  if systemctl is-active -q workshop-version; then
    echo "nothing changed: another one is running" >&2
    exit 2
  fi
  exec systemd-run --quiet --pipe --wait --collect --unit=workshop-version --setenv=WORKSHOP_VERSION_UNIT=1 \
    --property=RuntimeMaxSec=600 --property=TimeoutStopSec=240 "$0" "$@"
fi

trap '' PIPE HUP
install -d -m 700 "$versions"
exec 3>&1 >>"$versions/log" 2>&1
say() {
  echo "$(date '+%F %T') $*"
  echo "$*" >&3 || true
}
refuse() {
  say "nothing changed: $*"
  exit 2
}
echo "$(date '+%F %T') == $*"

# Databases are dumped and restic runs from 00:50, images are cleaned up and compose is updated from 03:50.
clock=$((10#$(date +%H%M)))
if [ "$1" = put ] && { [ $clock -ge 50 ] && [ $clock -lt 145 ] || [ $clock -ge 350 ] && [ $clock -lt 520 ]; }; then
  refuse "not at this time of the night"
fi
exec 9>/run/lock/compose-csb1.lock
flock -w 120 9 || refuse "a switch, an update, a backup or a restore holds the lock"
cd "$root" || exit 1
tidy() { rm -rf "$versions/.new" "$versions/.new.tar" "$versions/.config"; }
trap tidy EXIT
tidy

live=$(docker images -q --no-trunc workshop:live)
[ -n "$live" ] || refuse "there is no image workshop:live"
now=$(running | cut -d' ' -f1)
[[ $now =~ $number ]] || now=0
if [ "$1" = put ]; then
  # Checked and used is the same copy, whatever happens to the file meanwhile.
  install -m 600 "$2" "$versions/.new"
  [ "$(sha256sum "$versions/.new" | cut -d' ' -f1)" = "$3" ] || refuse "the archive has another checksum"
  skopeo --tmpdir "$versions" inspect --config "docker-archive:$versions/.new" >"$versions/.config" || refuse "this is no image archive"
  version=$(jq -r '.config.Labels["org.opencontainers.image.version"] // ""' "$versions/.config")
  commit=$(jq -r '.config.Labels["org.opencontainers.image.revision"] // ""' "$versions/.config")
  [[ $version =~ $number && $commit =~ ^[0-9a-f]{7,40}$ ]] || refuse "the image doesn't say its version and commit"
  last=$(cat "$versions/last" 2>/dev/null || echo 0)
  for old in "$now" "$last"; do
    [ "$(printf '%s\n' "$old" "$version" | sort -V | tail -1)" = "$version" ] && [ "$old" != "$version" ] || refuse "$version is not newer than $old"
  done
  # What an image can bring along besides its files. Something new here needs a reviewed change of this list.
  jq -e '.os == "linux" and .architecture == $arch and (.config | del(.Labels, .ArgsEscaped)
      | .Env |= map(select(test("^(PATH|NODE_VERSION|YARN_VERSION)=") | not))) == {
      User: "node", WorkingDir: "/workshop", Entrypoint: ["docker-entrypoint.sh"], Cmd: ["node", "server.mjs", "start"],
      ExposedPorts: {"3080/tcp": {}}, Env: ["SD_DB=/data/workshop.sqlite", "SD_HOST=0.0.0.0", "SD_ONLINE=1"]
    }' --arg arch "$arch" "$versions/.config" >/dev/null || refuse "the image brings other settings along"
  # Written again under a name that we choose; the names inside a foreign archive never reach docker.
  skopeo --tmpdir "$versions" copy --quiet "docker-archive:$versions/.new" "docker-archive:$versions/.new.tar:workshop:$version" ||
    refuse "the archive is damaged"
  archive=$versions/.new.tar
else
  version='' commit=
  for old in $(kept); do
    if [ "$old" != "$now" ] && [ "$(printf '%s\n' "$old" "$now" | sort -V | head -1)" = "$old" ]; then
      version=$old
      break
    fi
  done
  [ -n "$version" ] || refuse "no version before $now is kept"
  archive=$versions/$version.tar
fi
docker load -q -i "$archive" 9>&- || refuse "docker doesn't take the image"
new=$(docker images -q --no-trunc "workshop:$version")
[ -n "$new" ] || refuse "the image is not there after loading"

# The running program has this image and is healthy.
healthy() {
  for _ in $(seq 60); do
    if [ -n "$(docker ps -q --filter 'name=^workshop$' --filter health=healthy --filter "ancestor=$1")" ]; then return 0; fi
    sleep 1
  done
  return 1
}
use() { docker tag "$1" workshop:live && "${compose[@]}" up -d --no-deps workshop 9>&- && healthy "$1"; }
# Counts first, then the tables. The same questions to a copy at rest and, through the program's own node, to the live files.
q_sets="SELECT (SELECT count(*) FROM sets) || ' ' || (SELECT count(*) FROM nights)"
q_drafts="SELECT count(*) FROM drafts"
q_tables="SELECT group_concat(sql, ' ') FROM (SELECT sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type, name)"
at_rest() { sqlite3 "file:$1?immutable=1" "$2"; }
in_use() {
  docker exec workshop timeout 20 node -e '
    const { DatabaseSync } = require("node:sqlite");
    const database = new DatabaseSync(process.argv[1], { readOnly: true });
    console.log(Object.values(database.prepare(process.argv[2]).get())[0]);' "$1" "$2" 9>&-
}

if [ "$1" = put ]; then healthy "$live" || refuse "the workshop is not healthy now, look at that first"; fi
stamp=$(date +%Y%m%dT%H%M%S)
before=before-version-$stamp
[ ! -e "$before" ] || refuse "$before is already there"
saved=no
# The version from before with the data from right before. What the new one did to the data is kept beside it.
undo() {
  trap '' ERR INT TERM
  set +e
  say "$version didn't work: $why"
  docker logs --tail 30 workshop 9>&-
  docker stop workshop >/dev/null
  if [ "$saved" = yes ]; then
    # The copy is whole before anything moves.
    if ! { cp -a "$before" "back-$stamp" && mv -T data "failed-version-$stamp" && mv -T "back-$stamp" data; }; then
      say "LOOK NOW: the data from before could not be put back, the workshop stands still; the data is in $root/$before"
      exit 4
    fi
  fi
  if use "$live"; then
    say "the version from before runs again: $(running)"
    exit 3
  fi
  say "LOOK NOW: the version from before doesn't get healthy either"
  exit 4
}
why="a step failed or it was stopped"
trap undo ERR INT TERM
docker stop workshop >/dev/null
for f in data/workshop.sqlite data/drafts.sqlite; do
  if [ -e "$f" ]; then sqlite3 "$f" "PRAGMA wal_checkpoint(TRUNCATE);" >/dev/null; fi
done
"$whole" data || {
  why="the data was damaged before"
  undo
}
cp -a data "$before"
"$whole" "$before"
saved=yes
read -r sets nights <<<"$(at_rest "$before/workshop.sqlite" "$q_sets")"
tables=$(at_rest "$before/workshop.sqlite" "$q_tables")
drafts=none
if [ -e "$before/drafts.sqlite" ]; then
  drafts=$(at_rest "$before/drafts.sqlite" "$q_drafts")
  draft_tables=$(at_rest "$before/drafts.sqlite" "$q_tables")
fi

use "$new" || {
  why="not healthy within a minute"
  undo
}
# Somebody can already work with it again, so there may be more than before, never less.
read -r sets_now nights_now <<<"$(in_use /data/workshop.sqlite "$q_sets")"
[ "$sets_now" -ge "$sets" ] && [ "$nights_now" -ge "$nights" ] || {
  why="sets $sets -> $sets_now, nights $nights -> $nights_now"
  undo
}
if [ "$new_tables" = no ] && [ "$(in_use /data/workshop.sqlite "$q_tables")" != "$tables" ]; then
  why="it changes the tables"
  undo
fi
if [ "$drafts" != none ]; then
  drafts_now=$(in_use /data/drafts.sqlite "$q_drafts")
  [ "$drafts_now" -ge "$drafts" ] || {
    why="drafts $drafts -> $drafts_now"
    undo
  }
  if [ "$new_tables" = no ] && [ "$(in_use /data/drafts.sqlite "$q_tables")" != "$draft_tables" ]; then
    why="it changes the drafts' tables"
    undo
  fi
fi
trap - ERR INT TERM

if [ "$1" = put ]; then
  mv "$archive" "$versions/$version.tar"
  echo "$version" >"$versions/last"
  # Three versions to go back to, and the data from before the last twenty changes.
  kept | tail -n +4 | while read -r old; do rm "$versions/$old.tar"; done
elif [ -e "$versions/$now.tar" ]; then
  # Whoever goes back again must not land on the version that was just left.
  mv "$versions/$now.tar" "$versions/left.tar"
fi
find . -maxdepth 1 \( -name 'before-version-*' -o -name 'failed-version-*' \) -printf '%f\n' | sort -t- -k3 | head -n -20 | while read -r old; do rm -r "$old"; done
say "live: $version${commit:+ (commit $commit)}; sets $sets, nights $nights, drafts $drafts as before; the data from before: $root/$before"
