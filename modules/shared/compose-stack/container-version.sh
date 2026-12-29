# shellcheck shell=bash disable=SC2154,SC2016 # settings comes from versions.nix; $n in single quotes is jq's
# A new version of one of our own programs goes live without a switch, or the version before comes back (OPS-1184).
# Everything around the program stays in the reviewed compose spec. Which version runs stands in one file on this host, the
# record; only this command writes it, and compose reads it as a second file with nothing but image lines ("render").
# Exit code 0: it runs. 2: nothing changed. 3: the version from before runs again. 4, or any other: somebody must look.
usage() {
  echo "usage: sudo container-version put NAME TAG@sha256:DIGEST | back NAME [--with-data] | list | check" >&2
  jq -r '"names here: " + (.services | keys | join(" "))' "$settings" >&2
  exit 2
}
[ "$(id -u)" = 0 ] || usage
with_data=no
case "${1:-} $# ${!#}" in
"put 3 "* | "back 2 "* | "list 1 list" | "check 1 check" | "render 1 render") ;;
"back 3 --with-data") with_data=yes ;; # what the program wrote since that version came is set aside
*) usage ;;
esac
conf() { jq -er --arg n "${name:-}" "$1" "$settings"; }
stack=$(conf .stack) record=$(conf .record) override=$(conf .override)

# The image of a service: from the record, else the base image of the spec. Only our own repository, always with a digest.
wanted='def ok($s): startswith($s.repository + ":") and test("^[^@ ]+@sha256:[0-9a-f]{64}$");
  $s[0].services[$n] as $c | (($r[0] // {})[$n].now.image // $c.base) | if type == "string" and ok($c) then . else error("no image of ours for " + $n) end'
image_of() { jq -enr --slurpfile s "$settings" --slurpfile r "${2:-$record}" --arg n "$1" "$wanted"; }
names() { jq -r '.services | keys[]' "$settings"; }
# compose's second file, from this record. A name that the spec no longer knows never gets into it.
render() {
  local n image all='{}'
  while read -r n; do
    image=$(image_of "$n" "$1") || return 1
    all=$(jq -c --arg n "$n" --arg i "$image" --slurpfile s "$settings" \
      'reduce ([$n] + $s[0].services[$n].with)[] as $x (.; .[$x] = {image: $i})' <<<"$all") || return 1
  done < <(names)
  install -d -m 755 "$(dirname "$override")" || return 1
  jq -n --argjson all "$all" '{services: $all}' >"$override.new" && mv "$override.new" "$override"
}
if [ ! -e "$record" ]; then
  install -d -m 755 "$(dirname "$record")"
  echo '{}' >"$record.new"
  mv "$record.new" "$record"
fi
if [ "$1" = render ]; then # by the compose units, which hold the lock
  render "$record"
  exit
fi

# The containers of a name: "container|image|status". The image is docker's own word, with the digest.
containers() {
  local c
  while read -r c; do
    docker ps -a --no-trunc --filter "name=^$c\$" --format '{{.Names}}|{{.Image}}|{{.Status}}' | grep . || echo "$c||missing"
  done < <(jq -r --arg n "$1" '.services[$n].containers[]' "$settings")
}
# Healthy, or, without a health check in the image, up for 15 seconds without a restart.
state_ok() {
  case "$1" in
  *"(healthy)") return 0 ;;
  *"("*) return 1 ;;
  esac
  [[ $1 =~ ^Up\ (1[5-9]|[2-5][0-9])\ seconds$ || $1 =~ ^Up\ (About\ an?\ |[0-9]+\ )(minute|hour|day|week|month|year)s?$ ]]
}
runs() { # name image: every container of the name runs exactly this image and is well
  local c image status
  while IFS='|' read -r c image status; do
    if [ "$image" != "$2" ] || ! state_ok "$status"; then return 1; fi
  done < <(containers "$1")
}
if [ "$1" = list ] || [ "$1" = check ]; then
  bad=0
  if [ "$1" = check ]; then # not in the middle of a change
    exec 9>"$(conf .lock)"
    flock -w 300 9 || exit 0
  fi
  while read -r name; do
    image=$(image_of "$name")
    if runs "$name" "$image"; then
      state=ok
    else
      state="NOT AS WRITTEN DOWN: $(containers "$name" | tr '\n' ' ')"
      bad=1
    fi
    jq -r --arg n "$name" --arg i "$image" --arg s "$state" '.[$n] as $e | $n + ": " + ($i | split("@")[0] | split("/")[-1])
      + (if $e then " since " + $e.now.since else " (base image of the configuration)" end)
      + (if ($e.before // []) == [] then "" else ", before: " + ($e.before | map(.image | split("@")[0] | split(":")[-1]) | join(" ")) end) + " | " + $s' "$record"
  done < <(names)
  if [ "$1" = check ]; then exit "$bad"; fi
  exit 0
fi

name=$2
conf '.services[$n]' >/dev/null 2>&1 || usage
if [ "$1" = put ]; then [[ $3 =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}@sha256:[0-9a-f]{64}$ ]] || usage; fi
# In a unit of its own: a lost connection must not stop it halfway, and there is never a second one.
if [ -z "${CONTAINER_VERSION_UNIT:-}" ]; then
  if systemctl is-active -q container-version; then
    echo "nothing changed: another one is running" >&2
    exit 2
  fi
  exec systemd-run --quiet --pipe --wait --collect --unit=container-version --setenv=CONTAINER_VERSION_UNIT=1 \
    --setenv="CONTAINER_VERSION_BY=${SUDO_USER:-root}" --property=RuntimeDirectory=container-version --property=RuntimeDirectoryMode=0700 \
    --property=RuntimeMaxSec=1200 --property=TimeoutStopSec=400 "$0" "$@"
fi

trap '' PIPE HUP
home=$(dirname "$record")
exec 3>&1 >>"$home/$stack.log" 2>&1
say() {
  echo "$(date '+%F %T') $*"
  echo "$*" >&3 || true
}
refuse() {
  say "nothing changed: $*"
  exit 2
}
echo "$(date '+%F %T') == $* (${CONTAINER_VERSION_BY:-root})"

clock=$(date +%H:%M)
while IFS=- read -r from to; do
  if { [[ ! $from > $to ]] && [[ ! $clock < $from ]] && [[ $clock < $to ]]; } ||
    { [[ $from > $to ]] && { [[ ! $clock < $from ]] || [[ $clock < $to ]]; }; }; then
    refuse "$name is not changed between $from and $to"
  fi
done < <(jq -r --arg n "$name" '.services[$n].notAt[]' "$settings")
# Read the kernel's lock table, never try such a lock (OPS-789).
while read -r lock; do
  [ -e "$lock" ] || continue
  read -r major minor inode < <(stat -L -c '%Hd %Ld %i' -- "$lock")
  if grep -qF "$(printf ' %02x:%02x:%d ' "$major" "$minor" "$inode")" /proc/locks; then refuse "a switch or a deploy is running"; fi
done < <(jq -r '.deployLocks[]' "$settings")
exec 9>"$(conf .lock)"
flock -w 240 9 || refuse "a switch, an update or a backup holds the lock"

work=$home/.work
store=$home/data
tidy() {
  if [ -e "${home:?}/.work" ]; then rm -r "${home:?}/.work"; fi
  if [ -e "${RUNTIME_DIRECTORY:?}/config.json" ]; then rm "${RUNTIME_DIRECTORY:?}/config.json"; fi
}
trap tidy EXIT
tidy
install -d -m 700 "$work" "$store"

live=$(image_of "$name") || refuse "the record is not readable"
runs "$name" "$live" || refuse "$name doesn't run as written down, or not well: look at that first (container-version list)"
repository=$(conf '.services[$n].repository')
mapfile -t services < <(jq -r --arg n "$name" '$n, .services[$n].with[]' "$settings")
mapfile -t data < <(jq -r --arg n "$name" '.services[$n].data[]' "$settings")
wait=$(conf '.services[$n].wait')
question=$(conf '.services[$n].check')
mapfile -t compose < <(jq -r '.compose[]' "$settings")

entry='{}'
if [ "$1" = put ]; then
  new=$repository:$3
else
  entry=$(jq -ec --arg n "$name" '.[$n].before[0]' "$record") || refuse "no version before this one is written down"
  new=$(jq -er .image <<<"$entry")
  [[ $new == "$repository":* ]] || refuse "the version before is not one of ours"
fi
if [ "${new#*@}" = "${live#*@}" ]; then refuse "this version runs already"; fi

# The login lives in this unit's own folder and goes with it.
export DOCKER_CONFIG=${RUNTIME_DIRECTORY:?}
while IFS=$'\t' read -r registry user file; do
  docker login "$registry" --username "$user" --password-stdin <"$file" >/dev/null 2>&1 || refuse "the login at $registry doesn't work"
done < <(jq -r '.logins[] | [.registry, .username, .passwordFile] | @tsv' "$settings")
# What an image says about itself: created, version, commit.
facts() {
  local json
  json=$(skopeo inspect --config "docker://$repository@${1#*@}") || return 1
  jq -ec --arg a "$(conf .arch)" 'if .os == "linux" and .architecture == $a then
    {created: (.created // ""), version: (.config.Labels["org.opencontainers.image.version"] // ""), commit: (.config.Labels["org.opencontainers.image.revision"] // "")}
    else error("another platform") end' <<<"$json"
}
if [ "$1" = put ]; then
  said=$(facts "$new") || refuse "this image is not in $repository, or it is for another platform"
  was=$(facts "$live") || refuse "the running image is no longer in $repository, so its age is unknown"
  # Calendar versions decide where both have one and they differ, else the time of the build.
  jq -en --argjson a "$was" --argjson b "$said" 'def v: if test("^[0-9]+(\\.[0-9]+)*$") then split(".") | map(tonumber) else null end;
    ($a.version | v) as $x | ($b.version | v) as $y | if $x and $y and $x != $y then $y > $x else ($b.created | sub("\\.[0-9]+"; "")) > ($a.created | sub("\\.[0-9]+"; "")) end' >/dev/null ||
    refuse "this version is not newer than the running one (for the one before: container-version back $name)"
  entry=$(jq -nc --arg i "$new" --argjson f "$said" '{image: $i} + $f')
fi
docker pull -q "$new" || refuse "the image can't be fetched"

# The record as it will be. What is left by "back" is forgotten: whoever goes back again must not land on it.
stamp=$(date +%Y%m%dT%H%M%S)
copy=$store/$name-$stamp
jq --arg n "$name" --arg how "$1" --argjson e "$entry" --arg base "$live" --arg since "$(date '+%F %T')" --arg by "${CONTAINER_VERSION_BY:-root}" --arg copy "$copy" \
  '(.[$n] // {now: {image: $base, since: "the configuration"}, before: []}) as $o
  | .[$n] = (if $how == "put" then {now: ($e + {since: $since, by: $by, copy: $copy}), before: ([$o.now] + $o.before)[0:3]}
      else {now: ($e + {since: $since, by: $by}), before: $o.before[1:]} end)' "$record" >"$work/record"
back_copy=""
if [ "$with_data" = yes ]; then
  back_copy=$(jq -r --arg n "$name" '.[$n].now.copy // ""' "$record")
  [ ${#data[@]} -gt 0 ] && [ -n "$back_copy" ] && [ -e "$back_copy/whole" ] || refuse "there is no copy of the data from before this version"
fi
if [ ${#data[@]} -gt 0 ]; then
  for path in "${data[@]}"; do [ -d "$path" ] || refuse "there is no $path"; done
  need=$(du -scm -- "${data[@]}" | awk 'END {print $1}')
  free=$(df -Pm -- "$store" | awk 'NR == 2 {print $4}')
  [ "$free" -gt $((need * 3 + 1024)) ] || refuse "too little space for a copy of the data ($need MB, $free MB free)"
fi

up() { "${compose[@]}" up -d --no-deps --pull never "${services[@]}" 9>&-; }
well() { # image: runs, well, and answers the question of the configuration
  local end=$((SECONDS + wait))
  while [ $SECONDS -lt $end ]; do
    if runs "$name" "$1" && { [ -z "$question" ] || timeout 20 "$question"; }; then return 0; fi
    sleep 1
  done
  return 1
}
stopped() { # nothing of it runs any more; no answer from docker counts as "it runs"
  local out c
  "${compose[@]}" stop "${services[@]}" 9>&- || return 1
  while read -r c; do
    out=$(docker ps --filter "name=^$c\$" --format '{{.ID}}') || return 1
    [ -z "$out" ] || return 1
  done < <(jq -r --arg n "$name" '.services[$n].containers[]' "$settings")
}
# copy_to FOLDER / put_back FOLDER NAME-FOR-WHAT-IS-THERE-NOW. The paths are numbered in the order of the configuration.
copy_to() {
  local i
  install -d -m 700 "$work/copy" || return 1
  for i in "${!data[@]}"; do cp -a --reflink=auto -T -- "${data[i]}" "$work/copy/$i" || return 1; done
  printf '%s\n' "${data[@]}" >"$work/copy/whole" && mv -T "$work/copy" "$1"
}
put_back() {
  local i
  [ "$(cat "$1/whole")" = "$(printf '%s\n' "${data[@]}")" ] || return 1
  for i in "${!data[@]}"; do
    if [ -e "${data[i]}.new" ]; then return 1; fi
    cp -a --reflink=auto -T -- "$1/$i" "${data[i]}.new" || return 1
  done
  install -d -m 700 "$2" || return 1
  # Within one file system each step is only a change of names, except the first, whose original stays until it is whole.
  for i in "${!data[@]}"; do
    mv -T -- "${data[i]}" "${data[i]}.old" && mv -T -- "${data[i]}.new" "${data[i]}" && mv -T -- "${data[i]}.old" "$2/$i" || return 1
  done
}

saved=no
undo() {
  trap '' ERR INT TERM
  set +e
  say "${new#"$repository":} didn't work: $why"
  containers "$name"
  docker logs --tail 30 "$(conf '.services[$n].containers[0]')" 9>&-
  if ! stopped; then
    say "LOOK NOW: $name can't be stopped, no data was moved"
    exit 4
  fi
  if [ "$saved" = yes ] && ! put_back "$copy" "$store/failed-$name-$stamp"; then
    say "LOOK NOW: the data from before could not be put back, $name stands still; the data is in $copy"
    exit 4
  fi
  if render "$record" && up && well "$live"; then
    say "the version from before runs again: ${live#"$repository":}"
    exit 3
  fi
  say "LOOK NOW: the version from before doesn't get well either"
  exit 4
}
why="a step failed or it was stopped"
trap undo ERR INT TERM
if [ ${#data[@]} -gt 0 ]; then
  stopped || {
    why="it can't be stopped"
    undo
  }
  copy_to "$copy"
  saved=yes
  if [ -n "$back_copy" ]; then put_back "$back_copy" "$store/left-$name-$stamp"; fi
fi
render "$work/record"
up || {
  why="compose could not start it"
  undo
}
well "$new" || {
  why="not well within $wait seconds"
  undo
}
trap - INT TERM
trap 'say "LOOK NOW: ${new#"$repository":} runs, but that could not be written down"; exit 4' ERR
chmod 644 "$work/record"
mv "$work/record" "$record"
# The data from around the last three changes of this name; of each kind, under names that are never taken for a copy.
for kind in "$name" "failed-$name" "left-$name"; do
  find "$store" -maxdepth 1 -regextype posix-extended -regex ".*/$kind-[0-9]{8}T[0-9]{6}" -printf '%f\n' | sort | head -n -3 |
    while read -r old; do mv -T "$store/$old" "$work/$old.old"; done
done
say "live: $name ${new#"$repository":}$(jq -r 'if .commit then " (version " + .version + ", commit " + .commit[0:7] + ", built " + .created[0:16] + ")" else "" end' <<<"$entry")"
