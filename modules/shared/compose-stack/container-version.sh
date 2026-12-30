# shellcheck shell=bash disable=SC2154,SC2016 # settings comes from versions.nix; $n in single quotes is jq's
# A new version of one of our own programs goes live without a switch, or the version before comes back (OPS-1184).
# Everything around the program stays in the reviewed compose spec. Which version runs stands in one file on this host, the
# record; only this command writes it, and compose reads it as a second file with nothing but image lines.
# While a change runs, the record also says "trying": who finds that and holds the lock knows that nobody is at work any
# more, puts back the data from before and starts the version from before. "trying" without a copy means that the data is as it
# was and only the start is missing. So a crash or a power cut is repaired by the next start, switch or check.
# Some programs need more care than this command knows, for example one that changes its database at the start. They are marked
# `handOver` in the configuration: a script of their own does the backups, the questions and the way back, and takes from here
# only the one step in the middle, "set": this version counts from now on, start it. There is no time limit, no question and no
# way back in it. Cut off before the version is written down, the old one counts; after that the new one, and the next start of
# the stack brings it. The image has to be on the host already. A script that keeps the stack still with the lock of the stack
# says so with --lock-held; as long as that script lives, nobody can start the old version in between.
# Exit code 0: it runs (after "set": it was started and is up, nothing more is known). 2: nothing changed. 3: the version from before runs again. 4, or any other: somebody must look.
usage() {
  echo "usage: sudo container-version put NAME TAG@sha256:DIGEST | back NAME [--with-data] | list | check" >&2
  jq -r '"names here: " + ([.services | to_entries[] | select(.value.handOver | not) | .key] | join(" "))' "$settings" >&2
  jq -r '[.services | to_entries[] | select(.value.handOver) | .key] | select(. != []) |
    "for a script: container-version set NAME TAG@sha256:DIGEST [--lock-held]; names: " + join(" ")' "$settings" >&2
  exit 2
}
[ "$(id -u)" = 0 ] || usage
umask 077
with_data=no lock_held=no
case "${1:-} $# ${!#}" in
"set 3 "*) ;;
"set 4 --lock-held") lock_held=yes ;;
"put 3 "* | "back 2 "* | "list 1 list" | "check 1 check") ;;
"back 3 --with-data") with_data=yes ;; # what the program wrote since that version came is set aside
"compose "*) [ $# -gt 1 ] || usage ;;  # by the units of the stack, which hold the lock
*) usage ;;
esac
conf() { jq -er --arg n "${name:-}" "$1" "$settings"; }
stack=$(conf .stack)
record=$(conf .record)
override=$(conf .override)
names=$(conf '.services | keys[]')
home=$(dirname "$record")
log=$home/$stack.log work=$home/.work
mark=.container-version # of the folders next to the data while they change places
stamp=$(date +%Y%m%dT%H%M%S)

# The record must be one object with whole entries. Only a name that isn't in it at all gets the base image of the spec.
# Only our own repository, always with a digest.
valid='def after($p; $rest): type == "string" and startswith($p) and (.[($p | length):] | test("\\A(" + $rest + ")\\z"));
  def ours($c): after($c.repository + ":"; "[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}@sha256:[0-9a-f]{64}");
  length == 1 and (.[0] | type) == "object" and (.[0] as $r | [$s[0].services | to_entries[] | .key as $n | .value as $c
    | def copy: . == "" or after($s[0].data + "/" + $n + "/"; "copy-[0-9]{8}T[0-9]{6}");
      $r | if has($n) then .[$n] | (.now | type) == "object" and (.before | type) == "array"
        and all(.now, .before[]; type == "object" and (.image | ours($c)) and ((has("copy") | not) or (.copy | copy)))
        and ((has("trying") | not) or (.trying | type == "object" and (.image | ours($c)) and (.copy | copy)))
      else $c.base | ours($c) end] | all)'
good_record() { [ -s "$1" ] && jq -es --slurpfile s "$settings" "$valid" "$1" >/dev/null 2>&1; }
image_of() { jq -er --slurpfile s "$settings" --arg n "$1" '.[$n].now.image // $s[0].services[$n].base' "$record"; }
# Whole and on the disk before it counts.
write() { sync "$1" && mv -T "$1" "$2" && sync "$(dirname "$2")"; }
edit() { # jq arguments: the record changes in one step
  jq "$@" "$record" >"$record.new" && good_record "$record.new" && chmod 644 "$record.new" && write "$record.new" "$record"
}
# compose's second file, for the record as it is, or with another image for one name.
images() { # FILE [NAME IMAGE]
  install -d -m 755 "$(dirname "$1")" && jq -e --slurpfile s "$settings" --arg n "${2:-}" --arg i "${3:-}" '. as $r
    | {services: ([$s[0].services | to_entries[] | .key as $k
        | (if $k == $n then $i else $r[$k].now.image // .value.base end) as $image
        | ([$k] + .value.with)[] | {key: ., value: {image: $image}}] | from_entries)}' "$record" >"$1.new" && mv -T "$1.new" "$1"
}
load() { # NAME: what the configuration says about it, all of it or nothing
  local x
  name=$1
  repository=$(conf '.services[$n].repository') && wait=$(conf '.services[$n].wait') && question=$(conf '.services[$n].check') || return 1
  hand_over=$(conf '.services[$n].handOver | tostring') || return 1
  x=$(conf '.services[$n] | [$n] + .with | join("\n")') && mapfile -t services <<<"$x" || return 1
  x=$(conf '.services[$n].containers | join("\n")') && mapfile -t containers <<<"$x" || return 1
  x=$(conf '.services[$n].data | join("\n")') || return 1
  store=$home/data/$name
  data=()
  if [ -n "$x" ]; then mapfile -t data <<<"$x"; fi
}

# Healthy, or, without a health check in the image, up for 15 seconds without a restart.
state_ok() {
  case "$1" in
  *"(healthy)") return 0 ;;
  *"("*) return 1 ;;
  esac
  [[ $1 =~ ^Up\ (1[5-9]|[2-5][0-9])\ seconds$ || $1 =~ ^Up\ (About\ an?\ |[0-9]+\ )(minute|hour|day|week|month|year)s?$ ]]
}
seen() { docker ps -a --no-trunc --filter "name=^$1\$" --format '{{.Image}}|{{.Status}}'; }
runs() { # IMAGE: each container of the name runs exactly this image and is well, or with handOver only up
  local c x
  for c in "${containers[@]}"; do
    x=$(seen "$c") && [ "${x%%|*}" = "$1" ] || return 1
    # Whether a handed over program is well, its own script asks: its first start may take long. Up for less than four
    # seconds doesn't count: one that dies at once is started again and again, and is up for a moment each time.
    if [ "$hand_over" = true ]; then
      [[ ${x#*|} == "Up "* && ${x#*|} != *"(Paused)" && ! ${x#*|} =~ ^Up\ (Less|[1-3]\ second) ]] || return 1
    else
      state_ok "${x#*|}" || return 1
    fi
  done
}
well() { # IMAGE: runs, within the time it gets, and answers the question of the configuration
  local end=$((SECONDS + wait))
  while [ $SECONDS -lt $end ]; do
    if runs "$1" && { [ -z "$question" ] || timeout 20 "$question"; }; then return 0; fi
    sleep 1
  done
  return 1
}
compose() { # FILE WITH THE IMAGES, ARGUMENTS
  local x main
  x=$(conf '.compose | join("\n")') && mapfile -t main <<<"$x" && "${main[@]}" -f "$@" 9>&-
}
up() { compose "$1" up -d --no-deps --pull never "${services[@]}"; }
stopped() { # nothing of it runs any more; no answer from docker counts as "it runs"
  local c x
  compose "$override" stop "${services[@]}" || return 1
  for c in "${containers[@]}"; do
    x=$(docker ps -q --filter "name=^$c\$") && [ -z "$x" ] || return 1
  done
}

# The folders of a copy are numbered in the order of the configuration. A copy gets its name only when it is whole.
copy_to() {
  local i
  install -d -m 700 "$work/copy" || return 1
  for i in "${!data[@]}"; do cp -a --reflink=auto -T -- "${data[i]}" "$work/copy/$i" || return 1; done
  printf '%s\n' "${data[@]}" >"$work/copy/whole" && sync -f "$work/copy" && mv -T "$work/copy" "$1" && sync "$store"
}
set_aside() { # FOLDER FOR: never over something that is there
  local k=0
  while [ -e "$2.$k" ]; do k=$((k + 1)); done
  mv -T -- "$1" "$2.$k"
}
# The data becomes what it was in this copy, and what was there is kept in ASIDE. Whoever is cut off here starts again from
# the beginning, with the same result: the copy itself is only read.
restore() { # COPY ASIDE
  local i path
  [ "$(cat "$1/whole")" = "$(printf '%s\n' "${data[@]}")" ] && install -d -m 700 "$2" || return 1
  for i in "${!data[@]}"; do
    path=${data[i]}
    if [ -e "$path$mark-new" ]; then rm -r "${path:?}${mark:?}-new" || return 1; fi
    if [ -e "$path$mark-old" ]; then set_aside "$path$mark-old" "$2/$i" || return 1; fi
    cp -a --reflink=auto -T -- "$1/$i" "$path$mark-new" && sync -f "$path$mark-new" || return 1
  done
  for i in "${!data[@]}"; do
    path=${data[i]}
    if [ -e "$path" ]; then mv -T -- "$path" "$path$mark-old" || return 1; fi
    mv -T -- "$path$mark-new" "$path" || return 1
    if [ -e "$path$mark-old" ]; then set_aside "$path$mark-old" "$2/$i" || return 1; fi
    sync -f "$path" || return 1
  done
}
# After a change that didn't come through: the data from before is back and the version from before is started.
repair() {
  local copy
  images "$override" || return 1
  copy=$(jq -r --arg n "$name" '.[$n].trying.copy // ""' "$record") || return 1
  if [ -n "$copy" ]; then
    stopped && restore "$copy" "$store/failed-$stamp" && edit --arg n "$name" '.[$n].trying.copy = ""' || return 1
  fi
  up "$override" && edit --arg n "$name" 'if .[$n] then del(.[$n].trying) else . end'
}
# The copies that the record names stay, and the last three of the others.
clean_up() {
  local named old
  if [ ! -d "$store" ]; then return 0; fi
  named=$(jq -r --arg n "$name" '[.[$n] // {} | .now.copy, .before[]?.copy, .trying.copy | select((. // "") != "")] | join("\n")' "$record") || return 1
  old=$(find "$store" -maxdepth 1 -regextype posix-extended -regex '.*/(copy|failed|left)-[0-9]{8}T[0-9]{6}' -printf '%f %p\n' |
    { grep -vF -- "${named:-none}" || true; } | sort -t- -k2,2 | head -n -3 | cut -d' ' -f2-) || return 1
  while read -r path; do
    if [ -n "$path" ]; then rm -r "${path:?}" || return 1; fi
  done <<<"$old"
}
# Under the lock: the record is there and good, and nothing is left of a change that nobody finished.
repaired=no
ready() {
  local n left
  if [ ! -e "$record" ]; then
    if [ -e "$log" ]; then
      echo "LOOK NOW: $record is gone, but this host had one" >&2
      return 1
    fi
    install -d -m 755 "$home" && echo '{}' >"$record.new" && write "$record.new" "$record" || return 1
  fi
  good_record "$record" || {
    echo "LOOK NOW: $record can't be used" >&2
    return 1
  }
  left=$(jq -r 'to_entries[] | select(.value.trying) | .key' "$record") || return 1
  for n in $left; do
    echo "$(date '+%F %T') $n: a change was cut off, the version and the data from before come back" | tee -a "$log" >&2
    if ! { load "$n" && repair; }; then
      echo "LOOK NOW: $n could not be put back, see $record and $store" | tee -a "$log" >&2
      return 1
    fi
    clean_up || true
    repaired=yes
  done
  images "$override"
}
command=$1
current() { [ "$(readlink -e "$(conf .active)")" = "$settings" ]; }

if [ "$command" = compose ]; then
  # The weekly update brings the lock along on this descriptor, then this doesn't wait. Everybody else gets it here, and it is
  # held until the command given is done.
  lock=$(realpath -m "$(conf .lock)")
  if [ "$(readlink /proc/self/fd/9 || true)" != "$lock" ]; then exec 9>"$lock"; fi
  flock -w 570 9 || {
    echo "the lock $lock is held by somebody else" >&2
    exit 1
  }
  ready || exit 1
  exec "${@:2}"
fi
if [ "$command" = check ]; then
  exec 9>"$(conf .lock)"
  if ! flock -w 300 9; then # somebody is at work; but not for hours
    [ -n "$(find "$home" -maxdepth 1 -name "$stack.checked" -mmin -360)" ] && exit 0
    echo "LOOK: the lock was held each time for six hours, nothing was compared"
    exit 1
  fi
  current || exit 0 # in the middle of a switch
  ready || exit 1
fi
if [ "$command" = list ] || [ "$command" = check ]; then
  bad=$repaired
  if [ ! -e "$record" ]; then
    echo "no record on this host yet"
    exit 0
  fi
  good_record "$record" || {
    echo "LOOK NOW: $record can't be used"
    exit 1
  }
  for n in $names; do
    load "$n"
    image=$(image_of "$n")
    if [ "$command" = check ] && [ "$repaired" = yes ]; then well "$image" || true; fi
    if runs "$image"; then
      state=ok
    else
      state="NOT AS WRITTEN DOWN:$(for c in "${containers[@]}"; do echo -n " $c $(seen "$c")"; done)"
      bad=yes
    fi
    jq -r --arg n "$n" --arg i "$image" --arg s "$state" '.[$n] as $e | $n + ": " + ($i | split("@")[0] | split("/")[-1])
      + (if $e then " since " + $e.now.since else " (base image of the configuration)" end)
      + (if ($e.before // []) == [] then "" else ", before: " + ($e.before | map(.image | split("@")[0] | split(":")[-1]) | join(" ")) end)
      + (if $e.trying then ", A CHANGE IS RUNNING OR WAS CUT OFF" else "" end) + " | " + $s' "$record"
  done
  if [ "$command" = check ]; then touch "$home/$stack.checked"; fi
  [ "$bad" = no ]
  exit
fi

name=$2
conf '.services[$n]' >/dev/null 2>&1 || usage
if [ "$command" != back ]; then [[ $3 =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}@sha256:[0-9a-f]{64}$ ]] || usage; fi
if [ "$command" = set ]; then own=true; else own=false; fi
[ "$(conf '.services[$n].handOver | tostring')" = "$own" ] || usage
# In a unit of its own: a lost connection must not stop it halfway, and there is never a second one. Not "set": its script takes
# care of that, and a unit has a time limit.
if [ "$command" != set ] && [ -z "${CONTAINER_VERSION_UNIT:-}" ]; then
  if systemctl is-active -q container-version; then
    echo "nothing changed: another one is running" >&2
    exit 2
  fi
  exec systemd-run --quiet --pipe --wait --collect --unit=container-version --setenv=CONTAINER_VERSION_UNIT=1 \
    --setenv="CONTAINER_VERSION_BY=${SUDO_USER:-root}" --property=RuntimeDirectory=container-version --property=RuntimeDirectoryMode=0700 \
    --property=RuntimeMaxSec=1200 --property=TimeoutStopSec=600 "$0" "$@"
fi

trap '' PIPE HUP
exec 9>"$(conf .lock)"
if [ "$lock_held" = yes ]; then
  if flock -n 9; then
    echo "nothing changed: nobody holds the lock, so somebody could have started the old version" >&2
    exit 2
  fi
else
  flock -w 240 9 || {
    echo "nothing changed: a switch, an update or a backup holds the lock" >&2
    exit 2
  }
fi
current || {
  echo "nothing changed: a switch has just brought another configuration, start this again" >&2
  exit 2
}
ready || exit 4
exec 3>&1 >>"$log" 2>&1
say() {
  echo "$(date '+%F %T') $*" || true
  echo "$*" >&3 || true
}
refuse() {
  say "nothing changed: $*"
  exit 2
}
echo "$(date '+%F %T') == $* (${CONTAINER_VERSION_BY:-root})"
tidy() {
  if [ -e "${home:?}/.work" ]; then rm -r "${home:?}/.work"; fi
  if [ -e "${RUNTIME_DIRECTORY:?}/config.json" ]; then rm "${RUNTIME_DIRECTORY:?}/config.json"; fi
}
load "$2" || refuse "the configuration is not readable"
if [ "$command" != set ]; then
  trap tidy EXIT
  tidy
  install -d -m 700 "$work" "$store"
fi
quiet=$(conf '.services[$n].notAt | join("\n")')
locks=$(conf '.deployLocks | join("\n")')
# The login lives in this unit's own folder and goes with it.
login() {
  local logins registry user file
  export DOCKER_CONFIG=${RUNTIME_DIRECTORY:?}
  logins=$(conf '[.logins[] | [.registry, .username, .passwordFile] | @tsv] | join("\n")')
  while IFS=$'\t' read -r registry user file; do
    [ -n "$registry" ] || continue
    docker login "$registry" --username "$user" --password-stdin <"$file" >/dev/null 2>&1 || refuse "the login at $registry doesn't work"
  done <<<"$logins"
}
free_to_go() {
  local clock from to lock major minor inode
  clock=$(date +%H:%M)
  while IFS=- read -r from to; do
    [ -n "$from" ] || continue
    if { [[ ! $from > $to ]] && [[ ! $clock < $from ]] && [[ $clock < $to ]]; } ||
      { [[ $from > $to ]] && { [[ ! $clock < $from ]] || [[ $clock < $to ]]; }; }; then
      refuse "$name is not changed between $from and $to"
    fi
  done <<<"$quiet"
  # Read the kernel's lock table, never try such a lock (OPS-789).
  while read -r lock; do
    [ -e "$lock" ] || continue
    read -r major minor inode < <(stat -L -c '%Hd %Ld %i' -- "$lock")
    if grep -qF "$(printf ' %02x:%02x:%d ' "$major" "$minor" "$inode")" /proc/locks; then refuse "a switch or a deploy is running"; fi
  done <<<"$locks"
}

if [ "$command" = set ]; then
  quiet=""
  free_to_go # only: no switch and no deployment is under way
  live=$(image_of "$name")
  new=$repository:$3
  docker image inspect -f ok "$new" >/dev/null 2>&1 || refuse "the image is not on this host yet: docker pull $new"
  trap '' INT TERM
  # Also when it is the base image: written down, a later switch can't change it any more.
  if [ "$new" != "$live" ] || ! jq -e --arg n "$name" 'has($n)' "$record" >/dev/null; then
    if ! edit --arg n "$name" --arg base "$live" --arg i "$new" --arg since "$(date '+%F %T')" --arg by "${SUDO_USER:-root}" '.[$n] = ((.[$n]
      // {now: {image: $base, since: "the configuration"}, before: []}) | {now: {image: $i, since: $since, by: $by},
        before: (if .now.image == $i then .before else ([.now] + .before)[0:3] end)})'; then
      # Only what is read again and still says the old version has not changed.
      if good_record "$record" && was=$(jq -r --arg n "$name" '.[$n].now.image // ""' "$record") && [ "$was" != "$new" ]; then
        refuse "the record can't be written"
      fi
      say "LOOK NOW: $3 may be written down, the disk doesn't confirm it. It is not started"
      exit 4
    fi
  fi
  { images "$override" && up "$override"; } || {
    say "LOOK NOW: $3 is written down, but compose could not start it"
    exit 4
  }
  # The lock may belong to the script: if that is gone meanwhile, somebody else can have been at the stack.
  end=$((SECONDS + 15))
  until runs "$new"; do
    [ $SECONDS -lt $end ] || {
      say "LOOK NOW: $3 is written down and was started, but nobody can confirm that it is up"
      exit 4
    }
    sleep 1
  done
  say "started: $name $3 (before: ${live#"$repository":}). Whether it is well, its own script asks"
  exit
fi
free_to_go

live=$(image_of "$name")
if [ "$repaired" = yes ]; then well "$live" || true; fi
runs "$live" || refuse "$name doesn't run as written down, or not well: look at that first (container-version list)"
entry='{}' given=""
if [ "$command" = put ]; then
  new=$repository:$3
else
  entry=$(jq -ec --arg n "$name" '.[$n].before[0]' "$record") || refuse "no version before this one is written down"
  new=$(jq -er .image <<<"$entry")
fi
short=${new#"$repository":}
if [ "${new#*@}" = "${live#*@}" ]; then
  well "$live" || refuse "this version runs already, but it doesn't answer as it should: look at that first"
  refuse "this version runs already and is well"
fi

login
# What an image says about itself: created, version, commit.
facts() {
  local json
  json=$(skopeo inspect --config "docker://$repository@${1#*@}") || return 1
  jq -ec --arg a "$(conf .arch)" 'if .os == "linux" and .architecture == $a then
    {created: (.created // ""), version: (.config.Labels["org.opencontainers.image.version"] // ""), commit: (.config.Labels["org.opencontainers.image.revision"] // "")}
    else error("another platform") end' <<<"$json"
}
if [ "$command" = put ]; then
  said=$(facts "$new") || refuse "this image is not in $repository, or it is for another platform"
  was=$(facts "$live") || refuse "the running image is no longer in $repository, so its age is unknown"
  # Calendar versions decide where both have one and they differ, else the time of the build.
  jq -en --argjson a "$was" --argjson b "$said" 'def v: if test("^[0-9]+(\\.[0-9]+)*$") then split(".") | map(tonumber) else null end;
    ($a.version | v) as $x | ($b.version | v) as $y | if $x and $y and $x != $y then $y > $x else ($b.created | sub("\\.[0-9]+"; "")) > ($a.created | sub("\\.[0-9]+"; "")) end' >/dev/null ||
    refuse "this version is not newer than the running one (for the one before: container-version back $name)"
  entry=$(jq -nc --arg i "$new" --argjson f "$said" '{image: $i} + $f')
fi
docker pull -q "$new" || refuse "the image can't be fetched"
accept=$(conf '.services[$n].accept')
[ -z "$accept" ] || timeout 120 "$accept" "$new" || refuse "this image doesn't have what the configuration asks for before it may start"

if [ "$with_data" = yes ]; then
  given=$(jq -r --arg n "$name" '.[$n].now.copy // ""' "$record")
  [ ${#data[@]} -gt 0 ] && [ -n "$given" ] && [ -e "$given/whole" ] || refuse "there is no copy of the data from before this version"
fi
if [ ${#data[@]} -gt 0 ]; then
  for path in "${data[@]}"; do
    if [ -e "$path$mark-new" ] || [ -e "$path$mark-old" ]; then refuse "$path$mark-new or -old is there and not from here"; fi
    if [ ! -d "$path" ] || [ "$(realpath -e -- "$path")" != "$path" ] || mountpoint -q -- "$path"; then refuse "$path must be a plain folder"; fi
  done
  need=$(du -scm -- "${data[@]}" ${given:+"$given"} | awk 'END {print $1}')
  for path in "$store" "${data[@]}"; do
    free=$(df -Pm -- "$path" | awk 'NR == 2 {print $4}')
    [ "$free" -gt $((need * 3 + 1024)) ] || refuse "too little space for a copy of the data ($need MB, $free MB free at $path)"
  done
fi

undo() {
  trap '' INT TERM
  say "$short didn't work: $why"
  for c in "${containers[@]}"; do
    { echo "$c $(seen "$c")" && docker logs --tail 30 "$c" 9>&-; } || true
  done
  if ! repair; then
    say "LOOK NOW: the state from before could not be put back, $name may stand still; the copy of the data: $store/copy-$stamp"
    exit 4
  fi
  clean_up || true
  live=$(image_of "$name")
  if well "$live"; then
    say "the version from before runs again: ${live#"$repository":}"
    exit 3
  fi
  say "LOOK NOW: the version from before doesn't get well either"
  exit 4
}
change() { # called as "change || undo", so each step says itself what happens when it fails
  local copy=""
  why="the record can't be written"
  edit --arg n "$name" --arg base "$live" --arg i "$new" '.[$n] = (.[$n] // {now: {image: $base, since: "the configuration"}, before: []})
    + {trying: {image: $i, copy: ""}}' || return 1
  if [ ${#data[@]} -gt 0 ]; then
    why="it can't be stopped"
    stopped || return 1
    why="the data can't be copied"
    copy=$store/copy-$stamp
    copy_to "$copy" || return 1
    why="the record can't be written"
    edit --arg n "$name" --arg copy "$copy" '.[$n].trying.copy = $copy' || return 1
  fi
  if [ -n "$given" ]; then
    why="the data from before that version can't be put in place"
    restore "$given" "$store/left-$stamp" || return 1
  fi
  why="compose could not start it"
  images "$work/images.json" "$name" "$new" && up "$work/images.json" || return 1
  why="not well within $wait seconds"
  well "$new" || return 1
  trap '' INT TERM
  why="the record can't be written"
  # What is left by "back" is forgotten: whoever goes back again must not land on it.
  if ! edit --arg n "$name" --arg how "$command" --argjson e "$entry" --arg since "$(date '+%F %T')" --arg by "${CONTAINER_VERSION_BY:-root}" --arg copy "$copy" '.[$n] |=
    (if $how == "put" then {now: ($e + {since: $since, by: $by, copy: $copy}), before: ([.now] + .before)[0:3]}
      else {now: ($e + {since: $since, by: $by}), before: .before[1:]} end)'; then
    [ "$(image_of "$name")" = "$new" ] || return 1
    sync "$home" || {
      say "LOOK NOW: $short runs and is written down, but the disk doesn't confirm it"
      exit 4
    }
  fi
}
free_to_go
why="it was stopped"
trap 'why="it was stopped"; undo' INT TERM
change || undo
images "$override" || true # made again before each use
clean_up || true
say "live: $name $short$(jq -r 'if .commit then " (version " + .version + ", commit " + .commit[0:7] + ", built " + .created[0:16] + ")" else "" end' <<<"$entry")"
