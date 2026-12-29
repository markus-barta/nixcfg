# shellcheck shell=bash disable=SC2154 # root, versions, whole, arch and compose come from workshop.nix
# A new version of the workshop's program goes live, or the version before comes back by itself (OPS-1183). Used by workshop.nix.
# Everything around the program (user, limits, folders, routes, keys) stays in the reviewed compose spec, which names one
# local image: workshop:live. This command is the only thing that moves that name.
# Exit code 0: it runs. 2: nothing changed. 3: the version from before runs again. 4, or any other: somebody must look.
usage() {
  echo "usage: sudo workshop-version put ARCHIVE.tar.gz SHA256 [--new-tables] | back [--with-data] | list" >&2
  exit 2
}
[ "$(id -u)" = 0 ] || usage
new_tables=no with_data=no
case "${1:-} $# ${!#}" in
"put 3 "* | "back 1 back" | "list 1 list") ;;
"put 4 --new-tables") new_tables=yes ;; # only by hand
"back 2 --with-data") with_data=yes ;;  # only by hand: what was drawn since that version came is set aside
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
cd "$root" || refuse "there is no $root"
# Half copies and old states wait here. Never a name that is taken for a version or for a state of the data.
fresh() { install -d -m 700 .work "$versions/.work"; }
tidy() {
  if [ -e .work ]; then rm -r ./.work; fi
  if [ -e "${versions:?}/.work" ]; then rm -r "${versions:?}/.work"; fi
}
trap tidy EXIT
tidy
fresh
work=$versions/.work

# The running program is exactly this image, and healthy. (docker shows the name only while it still means the container's image.)
healthy() {
  for _ in $(seq 60); do
    if [ "$(docker images -q --no-trunc workshop:live)" = "$1" ] &&
      [ "$(docker ps --filter 'name=^workshop$' --filter health=healthy --format '{{.Image}}')" = workshop:live ]; then return 0; fi
    sleep 1
  done
  return 1
}
live=$(docker images -q --no-trunc workshop:live)
[ -n "$live" ] || refuse "there is no image workshop:live"
now=$(running | cut -d' ' -f1)
[[ $now =~ $number ]] || now=0
if [ "$1" = put ]; then
  healthy "$live" || refuse "the workshop is not healthy now, look at that first"
  # Checked and used is the same copy, whatever happens to the file meanwhile.
  install -m 600 "$2" "$work/given"
  [ "$(sha256sum "$work/given" | cut -d' ' -f1)" = "$3" ] || refuse "the archive has another checksum"
  # Written again under a name that we choose; the names inside a foreign archive never reach docker.
  archive=$work/image.tar
  skopeo --policy "$policy" --tmpdir "$work" copy --quiet "docker-archive:$work/given" "docker-archive:$archive:workshop:new" || refuse "this is no image archive"
  # Docker's own configuration, out of the very archive that is loaded later. skopeo's view of it leaves fields out.
  config=$(tar -xOf "$archive" manifest.json | jq -er 'if length == 1 then .[0].Config else error("not one image") end') || refuse "this is no image archive"
  tar -xOf "$archive" "$config" >"$work/config" || refuse "this is no image archive"
  version=$(jq -r '.config.Labels["org.opencontainers.image.version"] // ""' "$work/config")
  commit=$(jq -r '.config.Labels["org.opencontainers.image.revision"] // ""' "$work/config")
  [[ $version =~ $number && $commit =~ ^[0-9a-f]{7,40}$ ]] || refuse "the image doesn't say its version and commit"
  last=$(cat "$versions/last" 2>/dev/null || echo 0)
  for old in "$now" "$last"; do
    [ "$(printf '%s\n' "$old" "$version" | sort -V | tail -1)" = "$version" ] && [ "$old" != "$version" ] || refuse "$version is not newer than $old"
  done
  # What an image can bring along besides its files. Something new here needs a reviewed change of this list.
  # Labels too: a container inherits them, and Traefik would take routes from there.
  jq -e '.os == "linux" and .architecture == $arch
    and (.config.Labels | keys) == ["org.opencontainers.image.revision", "org.opencontainers.image.version"]
    and (.config | del(.Labels, .ArgsEscaped)
      | with_entries(select(.value != null and .value != "" and .value != false and .value != [] and .value != {})) | .Env |= map(select(test("^(NODE_VERSION|YARN_VERSION)=[0-9.]+$") | not))) == {
      User: "node", WorkingDir: "/workshop", Entrypoint: ["docker-entrypoint.sh"], Cmd: ["node", "server.mjs", "start"],
      ExposedPorts: {"3080/tcp": {}},
      Env: ["PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "SD_DB=/data/workshop.sqlite", "SD_HOST=0.0.0.0", "SD_ONLINE=1"]
    }' --arg arch "$arch" "$work/config" >/dev/null || refuse "the image brings other settings along"
  # There is always a way back: the running version is written down again, whatever is there under its number.
  [ "$now" != 0 ] || refuse "the running version doesn't say its number, so there would be no way back"
  { docker tag "$live" workshop:new && docker save -o "$work/live.tar" workshop:new && mv "$work/live.tar" "$versions/$now.tar"; } ||
    refuse "the running version can't be kept"
else
  version='' commit='' given=''
  if [ "$with_data" = yes ]; then
    # The program and the data that belonged together right before the running version came.
    if [ -e "$versions/copies" ]; then
      while read -r v folder from; do if [ "$v" = "$now" ]; then given=$folder version=$from; fi; done <"$versions/copies"
    fi
    { [ -n "$given" ] && "$whole" "$given"; } || refuse "the data from before $now is not kept any more"
  else
    for old in $(kept); do
      if [ "$old" != "$now" ] && [ "$(printf '%s\n' "$old" "$now" | sort -V | head -1)" = "$old" ]; then
        version=$old
        break
      fi
    done
  fi
  archive=$versions/$version.tar
  { [ -n "$version" ] && [ -e "$archive" ]; } || refuse "no version before $now is kept"
fi
# Every archive here has the same name inside, so this name says what was loaded a moment ago.
docker load -q -i "$archive" 9>&- || refuse "docker doesn't take the image"
new=$(docker images -q --no-trunc workshop:new)
{ [ -n "$new" ] && [ "$new" != "$live" ]; } || refuse "the image is not there after loading"

use() { docker tag "$1" workshop:live && "${compose[@]}" up -d --no-deps workshop 9>&- && healthy "$1"; }
# Only docker's own answer counts, no answer is not a yes.
stopped() {
  local ids
  docker stop workshop >/dev/null || return 1
  ids=$(docker ps -q --filter 'name=^workshop$') || return 1
  [ -z "$ids" ]
}
# The files belong to nobody else now. What the program left beside them goes into them.
settle() {
  local f
  for f in data/workshop.sqlite data/drafts.sqlite data/drafts.sqlite.from; do
    if [ -s "$f" ]; then sqlite3 "$f" "PRAGMA wal_checkpoint(TRUNCATE); SELECT count(*) FROM sqlite_master;" >/dev/null || return 1; fi
    if [ -s "$f-wal" ] || [ -s "$f-journal" ]; then return 1; fi
  done
  "$whole" data
}
# The same questions to a copy at rest and, through the program's own node, to the live files.
q_tables="SELECT sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type, name"
# One line for each table, its name in hex: a name can have spaces.
q_each="SELECT group_concat('SELECT ''' || hex(name) || ' '' || count(*) FROM \"' || replace(name, '\"', '\"\"') || '\"', ' UNION ALL ') FROM sqlite_master WHERE type = 'table' AND name NOT GLOB 'sqlite_*'"
at_rest() { sqlite3 "file:$1?immutable=1" "$2"; }
in_use() {
  docker exec workshop timeout 20 node -e '
    const { DatabaseSync } = require("node:sqlite");
    const database = new DatabaseSync(process.argv[1], { readOnly: true, timeout: 5000 });
    for (const row of database.prepare(process.argv[2]).all()) console.log(Object.values(row)[0]);' "/$1" "$2" 9>&-
}
# Lines "file table rows". Every file that is there must be undamaged and give an answer, else this fails. "-" is an empty file.
rows() {
  local f x line
  for f in workshop.sqlite drafts.sqlite drafts.sqlite.from; do
    if [ ! -e "$2/$f" ]; then continue; fi
    if [ ! -s "$2/$f" ]; then
      echo "$f - 0"
      continue
    fi
    x=$("$1" "$2/$f" "PRAGMA quick_check") || return 1
    if [ "$x" != ok ]; then return 1; fi
    x=$("$1" "$2/$f" "$q_each") || return 1
    if [ -z "$x" ]; then return 1; fi
    x=$("$1" "$2/$f" "$x") || return 1
    while read -r line; do
      if ! [[ $line =~ ^[0-9A-F]+\ [0-9]+$ ]]; then return 1; fi
      echo "$f $line"
    done <<<"$x"
  done
}
tables() {
  local f x
  for f in workshop.sqlite drafts.sqlite drafts.sqlite.from; do
    if [ ! -s "$2/$f" ]; then continue; fi
    x=$("$1" "$2/$f" "$q_tables") || return 1
    if [ -z "$x" ]; then return 1; fi
    echo "== $f $x"
  done
}
name() { basenc -d --base16 <<<"$1"; }
# Somebody can already work with it again, so there may be more rows than before, never fewer. And no new file that stayed empty.
missing() {
  local f t n m
  declare -A had have
  while read -r f t n; do had["$f $t"]=$n; done <<<"$1"
  while read -r f t n; do
    have["$f $t"]=$n
    if [ "$t" = - ] && [ -z "${had["$f -"]:-}" ]; then echo -n "$f is empty; "; fi
  done <<<"$2"
  while read -r f t n; do
    m=${have["$f $t"]:-none}
    if [ "$t" != - ] && { [ "$m" = none ] || [ "$m" -lt "$n" ]; }; then echo -n "$f $(name "$t"): $n -> $m; "; fi
  done <<<"$1"
}

stamp=$(date +%Y%m%dT%H%M%S)
before=before-version-$stamp
[ ! -e "$before" ] || refuse "$before is already there"
saved=no
# The version from before with the data from right before. What the other one did to the data is kept beside it.
undo() {
  trap '' ERR INT TERM
  set +e
  say "$version didn't work: $why"
  docker logs --tail 30 workshop 9>&-
  if ! stopped; then
    say "LOOK NOW: the program can't be stopped, no data was moved"
    exit 4
  fi
  if [ "$saved" != no ]; then
    aside=damaged-version-$stamp
    if settle; then aside=failed-version-$stamp; fi
    # The copy is whole before anything moves. Data that was damaged before comes back as it was.
    if ! { fresh && cp -a "$before" .work/undo && { [ "$saved" = damaged ] || "$whole" .work/undo; } &&
      { [ ! -e data ] || mv -T data "$aside"; } && mv -T .work/undo data; }; then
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
stopped || {
  why="the program can't be stopped"
  undo
}
# Before SQLite touches anything: what can't be read must stay exactly as it was found.
if [ "$with_data" = yes ]; then cp -a data .work/untouched; fi
if settle; then
  # A copy gets its name only when it is whole.
  cp -a data .work/before
  "$whole" .work/before
  mv -T .work/before "$before"
  saved=yes
  if [ -e .work/untouched ]; then rm -r ./.work/untouched; fi
elif [ "$with_data" = yes ]; then
  # Just for this there is the way back with the data. The name is one that is never taken back.
  before=damaged-before-$stamp
  mv -T .work/untouched "$before"
  saved=damaged
else
  why="the data was damaged before"
  undo
fi
base=$before
if [ "$with_data" = yes ]; then
  base=$given
  cp -a "$given" .work/given
  "$whole" .work/given
fi
rows_before=$(rows at_rest "$base")
tables_before=$(tables at_rest "$base")
if [ "$with_data" = yes ]; then
  mv -T data .work/data
  mv -T .work/given data
fi

use "$new" || {
  why="not healthy within a minute"
  undo
}
rows_now=$(rows in_use data) || {
  why="a file is damaged or gives no answer"
  undo
}
lost=$(missing "$rows_before" "$rows_now")
[ -z "$lost" ] || {
  why="something is missing: $lost"
  undo
}
tables_now=$(tables in_use data) || {
  why="a file gives no answer"
  undo
}
if [ "$new_tables" = no ] && [ "$tables_now" != "$tables_before" ]; then
  why="it changes the tables"
  undo
fi
{ healthy "$new" && [ "$(running | cut -d' ' -f1)" = "$version" ]; } || {
  why="it didn't stay healthy, or it is another version"
  undo
}
trap - INT TERM
trap 'say "LOOK NOW: $version runs, but that could not be written down"; exit 4' ERR

if [ "$1" = put ]; then
  mv "$archive" "$versions/$version.tar"
  echo "$version" >"$work/last"
  mv "$work/last" "$versions/last"
  echo "$version $before $now" >>"$versions/copies"
  # The running version and the two before it.
  kept | tail -n +4 | while read -r old; do mv "$versions/$old.tar" "$work/"; done
elif [ -e "$versions/$now.tar" ]; then
  # Whoever goes back again must not land on the version that was just left.
  mv "$versions/$now.tar" "$versions/left.tar"
fi
# The data from around the last twenty changes. Under another name first: half a copy must never look like a state to take back.
find . -maxdepth 1 \( -name 'before-version-*' -o -name 'failed-version-*' -o -name 'damaged-version-*' -o -name 'damaged-before-*' \) -printf '%f\n' | sort -t- -k3 | head -n -20 |
  while read -r old; do mv -T "$old" ".work/$old.old"; done
counts=$(while read -r f t n; do if [ "$t" != - ]; then echo -n "$(name "$t") $n, "; fi; done <<<"$rows_before")
say "live: $version${commit:+ (commit $commit)}; before: ${counts%, }; the data from before: $root/$before"
