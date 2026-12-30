# shellcheck shell=bash disable=SC2154 # default.nix puts `settings=...` and `set -euo pipefail` in front
# hausnetz-version put vVERSION | back | list | check (OPS-1184)
# Two links and nothing else say which hausnetz runs. The profile holds what counts; it exists once per pinned release, so a
# program never meets another frame than the one it was tried with. Without a profile the pinned program counts. The link in
# /run is what the units start; the activation makes it from the profile. A try only moves the link in /run. So whatever cuts
# it off, the next start brings what counts, and only a program that is well gets into the profile.
# Exit: 0 it runs, 2 nothing was changed, 3 what counted before runs again, 4 somebody has to look now.
usage() {
  echo "usage: hausnetz-version put vVERSION | back | list | check" >&2
  exit 2
}
command=${1:-}
case $command in
put) { [ $# = 2 ] && [[ $2 =~ ^v[0-9]{12}\.[0-9]+\.[0-9]+$ ]]; } || usage ;;
back | list | check | settle) [ $# = 1 ] || usage ;; # settle is for the unit below
*) usage ;;
esac
[ "$(id -u)" = 0 ] || {
  echo "nothing changed: needs root" >&2
  exit 2
}
conf() { jq -er "$1" "$settings"; }
home=$(conf .home)
profile=$(conf .profile)
link=$(conf .link)
pinned=$(conf .pinned.path)
# A profile that is there and leads nowhere is an error, not the pinned one.
counts() { if [ -L "$profile" ]; then readlink -e "$profile"; else echo "$pinned"; fi; }
version_of() { basename "$1" | sed -E 's/^[0-9a-z]{32}-hausnetz-//'; }
running() {
  local pid
  pid=$(systemctl show hausnetz.service -P MainPID)
  if [ "${pid:-0}" -gt 0 ]; then readlink -f "/proc/$pid/exe" || true; fi
}
# Two lines, written after a version came in and taken away before the next try: this version, and the one it can go back to.
# Without them nobody knows whether an older version reads the data as it is now. The activation takes those of other pinned
# releases away, because their program has written since.
way=$home/back-$(basename "$link")
way_back() {
  local before
  [ "$(sed -n 1p "$way" 2>/dev/null)" = "$(counts)" ] || return 0
  before=$(sed -n 2p "$way")
  if [ -x "$before/bin/hausnetz" ]; then echo "$before"; fi # else it was collected as garbage
}

if [ "$command" = list ]; then
  before=$(way_back)
  echo "counts   $(version_of "$(counts || echo "nothing, $profile leads nowhere")")"
  echo "back to  $(if [ -n "$before" ]; then version_of "$before"; else echo nothing; fi)"
  echo "pinned   $(version_of "$pinned")"
  exit
fi
if [ "$command" = check ]; then
  if systemctl is-active -q hausnetz-version; then exit 0; fi # a try says itself how it ended
  now=$(running)
  if [ -n "$now" ] && [ "$now" = "$(readlink -e "$link/bin/hausnetz")" ] && [ "$(readlink -e "$link")" = "$(counts)" ]; then exit 0; fi
  echo "what runs is not what counts" >&2
  exit 1
fi

# In a unit of its own: a lost connection must not stop it halfway, and there is never a second one.
if [ -z "${HAUSNETZ_VERSION_UNIT:-}" ]; then
  if systemctl is-active -q hausnetz-version; then
    echo "nothing changed: another one is running" >&2
    exit 2
  fi
  self=$(readlink -f "$0")
  exec systemd-run --quiet --pipe --wait --collect --unit=hausnetz-version --setenv=HAUSNETZ_VERSION_UNIT=1 --setenv=HOME=/root \
    --property=RuntimeMaxSec=1800 --property=TimeoutStopSec=1200 --property="ExecStopPost=$self settle" "$self" "$@"
fi
trap '' PIPE HUP
exec 3>&1
install -d -m 700 "$home" "$home/data"
say() {
  echo "$(date '+%F %T') $*" >>"$home/log" || true
  echo "$*" >&3 || true
}
refuse() {
  say "nothing changed: $*"
  exit 2
}
# There while hausnetz is in our hands, with what "settle" has to know. A restart of the host takes it away.
trying=$link.trying
hold=$link.hold # while it is there, the unit does not start, whoever asks for it
start_next() { ln -sfn "$1" "$link.new" && mv -T "$link.new" "$link"; }

# This very program answers, and all its parts say that they are well.
well() {
  local end=$((SECONDS + 60)) answer
  while [ $SECONDS -lt $end ]; do
    if [ "$(running)" = "$1/bin/hausnetz" ] &&
      answer=$(curl -fsS -m 5 "$(conf .address)/readyz" 2>/dev/null) &&
      jq -e --arg v "$2" '.ok == true and .version == $v and (.checks | length > 0 and all(. == true))' <<<"$answer" >/dev/null 2>&1 &&
      { [ "$radio" != active ] || systemctl is-active -q hausnetz-shelly-radio.service; } &&
      [ "$(systemctl show hausnetz-leases.service -P Result)" = success ]; then
      return 0
    fi
    sleep 1
  done
  return 1
}
old=$(counts) || refuse "$profile leads nowhere, look there first"
oldversion=$(version_of "$old")
# What counts runs, or tries to. Asked before the work starts and again right before the change.
as_expected() {
  local state
  state=$(systemctl show hausnetz.service -P ActiveState)
  case $state in
  active) [ "$(running)" = "$old/bin/hausnetz" ] || refuse "another program runs than the one that counts" ;;
  activating | failed) ;; # it does not start: another version may be what helps
  *) refuse "hausnetz is $state, somebody stopped it" ;;
  esac
  [ "$(counts)" = "$old" ] && [ "$(readlink -e "$link")" = "$old" ] || refuse "what counts has changed, start this again"
}

nobody_else() {
  local lock major minor inode
  exec 8>>"$(conf .deployLock)"
  flock -n 8 || refuse "a deployment is running"
  # Read the kernel's lock table, never try this one (OPS-789).
  lock=/run/nixos/switch-to-configuration.lock
  if [ -e "$lock" ]; then
    read -r major minor inode < <(stat -L -c '%Hd %Ld %i' -- "$lock")
    if grep -qF "$(printf ' %02x:%02x:%d ' "$major" "$minor" "$inode")" /proc/locks; then refuse "a switch is running"; fi
  fi
  [ "$(readlink -f /run/current-system/sw/bin/hausnetz-version)" = "$0" ] ||
    refuse "a switch brought another configuration meanwhile, start this again"
}
# The try is over and this version counts.
came_in() {
  if [ "$command" = put ]; then printf '%s\n' "$path" "$old" >"$way" || say "ATTENTION: the way back could not be written down, there is none"; fi
  rm -f -- "${trying:?}"
  say "$version runs (before: $oldversion, its data: $copied)"
  sync -f "$profile" "$home" || say "ATTENTION: the disk did not confirm that this is written down"
  nix-env --profile "$profile" --delete-generations +10 >/dev/null 2>&1 || true
}
# Stopped before the link moves, so what runs at the stop is still the program that ran; nothing starts until start() says so.
# The copy of the leases as well: one that is still under way would count as the next program's.
stop() { : >"$hold" && systemctl stop hausnetz.service hausnetz-leases.service; }
start() { start_next "$1" && rm -f -- "${hold:?}" && systemctl restart hausnetz.service && well "$1" "$(version_of "$1")"; }
# Whatever happened: what counts runs again.
undo() {
  local now
  trap '' INT TERM
  now=$(counts) || now=
  say "$version did not work: $why"
  journalctl -u hausnetz.service -n 30 --no-pager -o cat >>"$home/log" 2>&1 || true
  stop || true
  if [ -n "$now" ] && start "$now"; then
    if [ "$now" = "$path" ]; then
      came_in # it counted already, and now it is well
      exit 0
    fi
  elif [ -n "$path" ] && [ "$now" = "$path" ] && nix-env --profile "$profile" --set "$old" && now=$old && { stop || true; } && start "$old"; then
    : # it was well, then it counted, and then it was not well any more
  else
    rm -f -- "${trying:?}" "${hold:?}"
    say "LOOK NOW: $(version_of "${now:-nothing}") does not come back either. The data from before the try: ${copied:-not copied, not touched}"
    exit 4
  fi
  rm -f -- "${trying:?}"
  say "$(version_of "$now") runs, with the data as it is now. The data from before the try: ${copied:-not copied, not touched}"
  exit 3
}
if [ "$command" = settle ]; then
  # After the command, however it ended. Only if it was killed on the spot there is something left to do.
  [ -e "$trying" ] || exit 0
  radio='' version='' copied=''
  { read -r radio && read -r version && read -r copied; } <"$trying" || true
  exec 8>>"$(conf .deployLock)"
  flock -w 900 8 || {
    say "LOOK NOW: the command was killed, and a deployment holds the lock for 15 minutes. Then: hausnetz-version check"
    exit 4
  }
  if ! systemctl cat hausnetz.service | grep -qF "$(conf .program)"; then
    rm -f -- "${trying:?}" "${hold:?}" # a switch brought another pinned release meanwhile, and started it
    exit 0
  fi
  path=
  why="the command was killed"
  undo
fi

exchange() { # PATH
  local copy
  path=$1
  version=$(version_of "$path")
  nobody_else
  as_expected
  radio=$(systemctl is-active hausnetz-shelly-radio.service || true)
  find "${home:?}/data" -mindepth 1 -maxdepth 1 -name '*.part' | while read -r copy; do rm -r -- "${copy:?}"; done
  find "${home:?}/data" -mindepth 1 -maxdepth 1 -type d | sort | head -n -4 | while read -r copy; do rm -r -- "${copy:?}"; done
  copied=
  copy=$home/data/$(date +%Y%m%dT%H%M%S)-$oldversion
  why="it was stopped"
  trap undo INT TERM
  printf '%s\n' "$radio" "$version" >"$trying"
  stop || { why="the old one does not stop" && undo; }
  { cp -a --reflink=auto /var/lib/private/hausnetz "$copy.part" && mv "$copy.part" "$copy"; } || { why="its data can't be copied" && undo; }
  copied=$copy
  echo "$copied" >>"$trying"
  # On the disk before the new one writes: the copy, its name, and that there is no way back until this one is well.
  { echo "$(date '+%F %T') trying $version. The data from before the try: $copied" >>"$home/log" && rm -f -- "${way:?}" && sync -f "$home"; } ||
    { why="the disk did not take the copy" && undo; }
  start "$path" || { why="it does not start, or is not well after a minute" && undo; }
  # The first change also writes down the pinned one, so it is kept as what ran before.
  [ -e "$profile" ] || nix-env --profile "$profile" --set "$pinned" || { why="the profile can't be made" && undo; }
  nix-env --profile "$profile" --set "$path" || { why="it can't be made to count" && undo; }
  { start_next "$path" && well "$path" "$version"; } || { why="it is not well any more" && undo; }
  trap - INT TERM
  came_in
}
as_expected

if [ "$command" = back ]; then
  path=$(way_back)
  [ -n "$path" ] || refuse "there is no way back from here. It is there right after a new version came in"
  exchange "$path"
  exit
fi

tag=$2
repo=$home/repo.git
[ -d "$repo" ] || git init -q --bare "$repo"
tags=("+refs/tags/$tag:refs/tags/$tag")
base=$(conf .pinned.revision)
from=$base
if [ "$old" != "$pinned" ]; then
  tags+=("+refs/tags/v$oldversion:refs/tags/v$oldversion")
  from=refs/tags/v$oldversion
fi
timeout 120 git -C "$repo" fetch -q --no-tags "$(conf .repository)" +refs/heads/main:refs/heads/main "${tags[@]}" || refuse "$tag can't be fetched"
commit=$(git -C "$repo" rev-parse --verify "refs/tags/$tag^{commit}")
git -C "$repo" merge-base --is-ancestor "$commit" refs/heads/main || refuse "$tag is not on main"
[ "$(git -C "$repo" show "$commit:VERSION")" = "${tag#v}" ] || refuse "$tag holds another version"
[ "$tag" != "v$oldversion" ] || refuse "$oldversion counts already"
git -C "$repo" merge-base --is-ancestor "$from" "$commit" || refuse "$tag is older than $oldversion, that way only goes back"
mapfile -t frame < <(conf '.frame[]')
git -C "$repo" diff --quiet "$base" "$commit" -- "${frame[@]}" ||
  refuse "$tag comes through the server's configuration, it changes $(git -C "$repo" diff --name-only "$base" "$commit" -- "${frame[@]}" | tr '\n' ' ')"
# The review of the release names the versions whose data it was compared with, in one line of the tag's message.
words=" $(git -C "$repo" cat-file tag "refs/tags/$tag" 2>/dev/null | sed -n 's/^By command: from //p') "
[[ $words == *" v$oldversion "* ]] || refuse "$tag does not say 'By command: from v$oldversion'"
say "building ${tag#v} (${commit:0:9})"
path=$(nice -n 10 nix --extra-experimental-features 'nix-command flakes' build --no-write-lock-file --print-out-paths --out-link "$home/next" \
  --override-input nixpkgs "path:$(conf .nixpkgs)" "git+file://$repo?ref=refs/tags/$tag&rev=$commit#default" 2>>"$home/log") || {
  tail -n 12 "$home/log" >&3 || true
  refuse "it can't be built"
}
[ "$(version_of "$path")" = "${tag#v}" ] && [ -x "$path/bin/hausnetz" ] || refuse "what was built is not ${tag#v}"
exchange "$path"
