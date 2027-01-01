# shellcheck shell=bash disable=SC2154,SC2016 # settings comes from before.nix, $n in jq
set -euo pipefail

usage() {
  echo "usage: sudo container-before list | back NAME | release NAME" >&2
  exit 2
}

[[ $(id -u) == 0 ]] || usage
umask 077
option() { jq -er "$1" "$settings"; }
state=$(option .state)
record=$state/before.json
active=$(option .active)
override=$(option .override)
project=$(option .project)
restic=$(option .restic)
stack=$(option .stack)
limit=$(option .timeout)

mode=${1:-}
case "$mode $# " in
"list 1 " | "recover 1 " | "back 2 " | "release 2 " | "compose "* | "update "*) ;;
*) usage ;;
esac
shift
compose=()
if [[ $mode == update ]]; then
  # The transaction already holds fd 9 and has checked the generation after pull.
  mapfile -t compose < <(option '.compose[0]')
  while [[ ${1:-} == -p || ${1:-} == -f || ${1:-} == --project-directory ]]; do
    compose+=("$1" "$2")
    shift 2
  done
  [[ ${1:-} == up ]] || exec "${compose[@]}" "$@"
else
  exec 9>"$(option .lock)"
  flock -w 570 9
  mapfile -t compose < <(option '.compose[]')
fi

mkdir -p "$state"
read_record() {
  if [[ -e $record ]]; then
    jq "$@" "$record"
  else
    jq "$@" <<<'{"services":{},"pending":null}'
  fi
}

edit() {
  read_record "$@" >"$record.next" &&
    sync "$record.next" &&
    mv -T -- "$record.next" "$record" &&
    sync "$state"
}

prepare_compose() {
  local -a versions
  if [[ $mode != update ]]; then
    mapfile -t versions < <(jq -r '.versions[]' "$settings")
    if ((${#versions[@]})); then
      "${versions[@]}" true
    fi
  fi
}

render_holds() {
  read_record --slurpfile cfg "$settings" '
    {services: (.services | with_entries(.key as $n |
      select(.value.hold and ($cfg[0].eligible | index($n)) and ($cfg[0].managed | index($n) | not)) |
      .value = {image: .value.hold.ref, pull_policy: "never"}))}
  ' >"$override.next" && mv -T -- "$override.next" "$override"
}

converge() {
  render_holds && "${compose[@]}" -f "$override" "$@"
}

say() { echo "container-before: $*" >&2; }

inspect_containers() {
  local ids
  ids=$(docker ps -q --no-trunc "$@") || return
  [[ -n $ids ]] || return 0
  local -a inspect_ids
  mapfile -t inspect_ids <<<"$ids"
  docker inspect --type container --format \
    '{"id":{{json .Id}},"image":{{json .Image}},"name":{{json .Config.Image}},"project":{{json (index .Config.Labels "com.docker.compose.project")}},"service":{{json (index .Config.Labels "com.docker.compose.service")}},"oneoff":{{json (index .Config.Labels "com.docker.compose.oneoff")}},"mounts":{{json .Mounts}}}' \
    "${inspect_ids[@]}"
}

restic_exec() {
  local container
  container=$(docker ps -q --filter "label=com.docker.compose.project=$project" \
    --filter "label=com.docker.compose.service=$restic") || return
  [[ -n $container ]] || {
    say "restic container is unavailable"
    return 1
  }
  timeout --foreground "$(($1 + $2 + 10))" docker exec -i \
    -e "COMPOSE_BEFORE_WAIT=$1" -e "COMPOSE_BEFORE_TIMEOUT=$2" \
    -e "COMPOSE_BEFORE_TOKEN=${token:-}" "$container" "${@:3}"
}

restic_command=/usr/local/bin/compose-before-restic

# Pin the image by digest where Docker still knows that name. The tag also
# protects it from the weekly dangling-image prune after the old container goes.
image_id() { docker image inspect --format '{{.Id}}' "$1"; }
pin() {
  local ids image name digests digest ref tag
  ids=$(jq -ce 'map(.id)' <<<"$1") || return
  image=$(jq -er 'map(.image) | unique | if length == 1 then .[0] else error("different replica images") end' <<<"$1") || return
  name=$(jq -er '.[0].name' <<<"$1") || return
  digests=$(docker image inspect --format '{{json .RepoDigests}}' "$image") || return
  digest=$(jq -r '. // [] | first // ""' <<<"$digests") || return
  tag=compose-before/$stack:$service-${image#sha256:}
  docker image tag "$image" "$tag" || return
  ref=$tag
  if [[ -n $digest && $(image_id "$digest" 2>/dev/null) == "$image" ]]; then ref=$digest; fi
  jq -nc --arg service "$service" --arg image "$name" --arg id "$image" --arg digest "$digest" \
    --arg ref "$ref" --arg tag "$tag" --arg time "$(date -u +%FT%TZ)" --argjson ids "$ids" \
    '{service:$service,image:$image,id:$id,digest:$digest,ref:$ref,tag:$tag,time:$time,ids:$ids}'
}

release_tag() {
  local tag=$1
  [[ -n $tag ]] || return 0
  if ! read_record -e --arg tag "$tag" 'any(.services[]; .previous.tag == $tag or .hold.tag == $tag)' >/dev/null; then
    docker image rm "$tag" >/dev/null || true
  fi
}

stop_set() {
  local -a ids
  mapfile -t ids < <(jq -r '.ids[]' <<<"$1")
  docker stop "${ids[@]}" >/dev/null
}

recover() {
  local pending phase service old source aside entry
  local -a ids
  pending=$(read_record .pending) || return
  [[ $pending != null ]] || return 0
  service=$(jq -er .service <<<"$pending") || return
  phase=$(jq -er .phase <<<"$pending") || return
  say "recovering $service ($phase)"
  case "$phase" in
  backup)
    token=$(jq -er .token <<<"$pending") || return
    restic_exec 0 10 "$restic_command" cancel "$token" </dev/null >/dev/null 2>&1 || true
    edit --argjson p "$pending" '.services[$p.service].hold = ($p.old + {kind:"retry"})' || return
    mapfile -t ids < <(jq -r '.old.ids[]' <<<"$pending")
    docker start "${ids[@]}" >/dev/null || converge up -d --no-deps --pull never "$service" || return
    ;;
  up)
    converge up -d --no-deps --pull never "$service" || return
    ;;
  back)
    # A failed rollback gives the just-displaced data and image back to the service.
    old=$(jq -ce .old <<<"$pending") || return
    "${compose[@]}" stop "$service" || return
    while IFS= read -r entry; do
      source=$(jq -er .source <<<"$entry") || return
      aside=$(jq -er .aside <<<"$entry") || return
      if [[ -d $aside ]]; then
        if [[ -e $source ]]; then mv -T -- "$source" "$aside.failed" || return; fi
        mv -T -- "$aside" "$source" && sync "$(dirname -- "$source")" || return
      fi
    done < <(jq -c '.mounts[]' <<<"$pending")
    edit --arg s "$service" --argjson old "$old" \
      '.services[$s].hold = ($old + {kind:(.pending.priorKind // "retry")})' || return
    converge up -d --no-deps --pull never "$service" || return
    ;;
  esac
  edit '.pending = null'
}

if [[ $mode == back || ($mode != update && $(read_record .pending) != null) ]]; then
  prepare_compose
  recover
fi
case "$mode" in
recover) exit 0 ;;
compose)
  render_holds
  exec "$@"
  ;;
esac

if [[ $mode == update ]]; then
  recover
  base=${compose[4]}
  current() { [[ $(readlink -e -- "$active") == "$base" ]]; }

  model=$("${compose[@]}" config --format json --no-env-resolution | jq -c --arg restic "$restic" '{
    images: (.services | map_values(.image // "")),
    roots: [.services[$restic].volumes[] | select(.type == "bind" and .read_only and (.target | startswith("/backup/")))],
    volumes: [.volumes[]?.name]
  }')
  live=$(inspect_containers | jq -cs .)
  services=$(jq -r --arg project "$project" --slurpfile cfg "$settings" '
    [.[] | select(.project == $project and (.oneoff | ascii_downcase) != "true") | .service] | unique[] |
    . as $n | select(($cfg[0].eligible | index($n)) and ($cfg[0].managed | index($n) | not))
  ' <<<"$live")
  failed=0
  changed=0
  restic_ready=unknown
  for service in $services; do
    current || exit "$failed"
    [[ $(read_record --arg s "$service" '.services[$s].hold.kind') != '"back"' ]] || continue
    wanted=$(jq -r --arg s "$service" '.images[$s] // ""' <<<"$model")
    [[ -n $wanted ]] || continue
    containers=$(jq -c --arg p "$project" --arg s "$service" \
      '[.[] | select(.project == $p and .service == $s and (.oneoff | ascii_downcase) != "true")]' <<<"$live")
    if wanted_id=$(image_id "$wanted" 2>/dev/null) &&
      jq -e --arg id "$wanted_id" 'all(.[]; .image == $id)' <<<"$containers" >/dev/null; then
      continue
    fi
    changed=1

    mounts=$(jq -c --argjson selected "$containers" --argjson model "$model" '
      def under($root): . == $root or startswith($root + "/");
      ($selected | map(.id)) as $ids |
      [.[] | select(.id as $id | $ids | index($id) | not) | .mounts[]? | select(.RW) | .Source] as $other |
      [$selected[].mounts[]? | select(.RW and (
        .Type == "bind" or (.Type == "volume" and (.Name as $n | $model.volumes | index($n)))
      )) | .Source |
        select(test("^/(run|nix/store)(/|$)|^/var/lib/(ncps|ncps-db|videos|ib-gateway-session)(/|$)") | not)
      ] | unique | sort_by(length) |
      reduce .[] as $src ([]; if any(.[]; .source as $p | $src | under($p)) then . else
        ([$model.roots[] | .source as $r | select($src | under($r))] | max_by(.source | length)) as $root |
        if $root == null or any($other[]; . as $p | ($src | under($p)) or under($src)) then .
        else . + [{source:$src, path:($root.target + ($src | ltrimstr($root.source)))}] end end)
    ' <<<"$live")
    owned=()
    while IFS= read -r mount; do
      source=$(jq -r .source <<<"$mount")
      if [[ -d $source && ! -L $source ]]; then
        physical=$(readlink -e -- "$source")
        [[ $physical == /run/* || $physical == /nix/store/* ]] || owned+=("$mount")
      fi
    done < <(jq -c '.[]' <<<"$mounts")
    mounts=$(printf '%s\n' "${owned[@]}" | jq -cs .)
    previous=$(read_record -r --arg s "$service" '.services[$s].previous.tag // ""')
    held=$(read_record -r --arg s "$service" '.services[$s].hold.tag // ""')
    old=$(pin "$containers")
    token=$(date +%s%N)-$$
    pending=$(jq -nc --arg s "$service" --argjson old "$old" --arg token "$token" \
      '{service:$s,old:$old,phase:"backup",token:$token}')
    snapshot=
    if [[ -z $wanted_id ]]; then
      say "$service: desired image unavailable"
      failed=1
    elif ((${#owned[@]})); then
      if [[ $restic_ready != no ]]; then
        restic_ready=no
        if restic_exec 120 1 "$restic_command" idle; then restic_ready=yes; fi
      fi
      if [[ $restic_ready == yes ]]; then
        edit --argjson pending "$pending" '.pending = $pending'
        if stop_set "$old" &&
          output=$(jq -j '.[] | .path, "\u0000"' <<<"$mounts" |
            restic_exec 0 "$limit" sh /usr/local/bin/run_backup.sh "$service") &&
          snapshot=$(jq -ser 'map(select(.message_type == "summary")) | last.snapshot_id | select(test("^[0-9a-f]{8,64}$"))' <<<"$output"); then
          :
        else
          say "$service: backup failed; starting the old image"
          recover
          failed=1
          continue
        fi
      else
        say "$service: restic is unavailable or busy"
        failed=1
      fi
    fi
    if [[ -z $wanted_id || ("${#owned[@]}" -gt 0 && -z $snapshot) ]]; then
      edit --arg s "$service" --argjson old "$old" '.services[$s].hold = ($old + {kind:"retry"})'
      continue
    fi
    if ! current; then
      recover
      exit "$failed"
    fi

    edit --arg s "$service" --argjson old "$old" --arg snapshot "$snapshot" --argjson mounts "$mounts" '
      .pending = {service:$s,phase:"up"} |
      .services[$s] = {previous: ($old + {snapshot:$snapshot,mounts:$mounts})}'
    converge up -d --no-deps --pull never "$service"
    edit '.pending = null'
    release_tag "$previous"
    release_tag "$held"
  done
  current || exit "$failed"
  if ((changed == 0)) && [[ $(read_record 'any(.services[]; .hold)') == false ]]; then
    exec "${compose[@]}" "$@"
  fi
  if [[ " $* " != *" --pull "* ]]; then set -- "$@" --pull never; fi
  converge "$@"
  exit "$failed"
fi

case "$mode" in
list)
  snapshots=null
  if read_record -e 'any(.services[]; (.previous.snapshot // "") != "")' >/dev/null; then
    snapshots=$(restic_exec 0 30 "$restic_command" snapshots --json --tag before-update) || snapshots=null
  fi
  printf 'SERVICE\tTIME (UTC)\tIMAGE\tDIGEST\tLOCAL ID\tSNAPSHOT\tROLLBACK\tHOLD\n'
  while IFS= read -r entry; do
    status=available
    image=$(jq -r .previous.ref <<<"$entry")
    snapshot=$(jq -r .previous.snapshot <<<"$entry")
    if [[ $(image_id "$image" 2>/dev/null) != "$(jq -r .previous.id <<<"$entry")" ]] &&
      [[ $(image_id "$(jq -r .previous.tag <<<"$entry")" 2>/dev/null) != "$(jq -r .previous.id <<<"$entry")" ]]; then
      status="missing image"
    elif [[ -n $snapshot ]]; then
      if [[ $snapshots == null ]]; then
        status="repository unavailable"
      elif ! jq -e --arg id "$snapshot" 'any(.[]; .id | startswith($id))' <<<"$snapshots" >/dev/null; then status="missing snapshot"; fi
    fi
    jq -r --arg status "$status" '[.previous | .service,.time,.image,.digest,.id,.snapshot] + [$status, (.hold.kind // "")] | @tsv' <<<"$entry"
  done < <(read_record -c '.services[] | select(.previous)')
  exit 0
  ;;
esac

service=$1
[[ $service =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ ]] || usage
jq -e --arg s "$service" '(.eligible | index($s)) and (.managed | index($s) | not)' "$settings" >/dev/null || usage
if [[ $mode == release ]]; then
  edit --arg s "$service" 'if .services[$s].hold.kind == "back" then .services[$s].hold.kind = "retry" else . end'
  exit 0
fi

checkpoint=$(read_record -ce --arg s "$service" '.services[$s].previous') || {
  say "$service: no checkpoint"
  exit 1
}
prior_kind=$(read_record --arg s "$service" '.services[$s].hold.kind')
[[ $prior_kind != '"back"' ]] || {
  say "$service: already rolled back"
  exit 1
}
ref=$(jq -er .ref <<<"$checkpoint")
id=$(jq -er .id <<<"$checkpoint")
if [[ $(image_id "$ref" 2>/dev/null) != "$id" ]]; then ref=$(jq -er .tag <<<"$checkpoint"); fi
[[ $(image_id "$ref") == "$id" ]]
containers=$(inspect_containers -a --filter "label=com.docker.compose.project=$project" --filter "label=com.docker.compose.service=$service" |
  jq -cs '[.[] | select((.oneoff | ascii_downcase) != "true")]')
old=$(pin "$containers")
mounts='[]'
if snapshot=$(jq -er '.snapshot | select(length > 0)' <<<"$checkpoint"); then
  staging=$(mktemp -d "$state/restore/back.XXXXXXXX")
  restic_exec 120 "$limit" "$restic_command" restore "$snapshot" --target "/compose-before-restore/${staging##*/}"
  # Keep staging on the source filesystem before stopping anything.
  while IFS= read -r mount; do
    source=$(jq -er .source <<<"$mount")
    path=$(jq -er .path <<<"$mount")
    [[ -d $staging$path ]] || continue
    [[ -d $source && ! -L $source ]]
    jq -e --arg source "$source" 'any(.[].mounts[]; .RW and .Source == $source)' <<<"$containers" >/dev/null
    aside=$source.container-before-${staging##*/}
    cp -a --reflink=auto -- "$staging$path" "$aside.new"
    sync -f "$aside.new"
    mounts=$(jq -c --arg source "$source" --arg aside "$aside" '. + [{source:$source,aside:$aside}]' <<<"$mounts")
  done < <(jq -c '.mounts[]' <<<"$checkpoint")
  rm -r -- "$staging"
fi
edit --arg s "$service" --argjson old "$old" --argjson mounts "$mounts" --argjson kind "$prior_kind" \
  '.pending = {service:$s,phase:"back",old:$old,mounts:$mounts,priorKind:$kind}'

trap 'status=$?; if ((status)); then recover || say "recovery still pending"; fi' EXIT
trap 'exit 1' TERM INT
stop_set "$old"
while IFS= read -r entry; do
  source=$(jq -er .source <<<"$entry")
  aside=$(jq -er .aside <<<"$entry")
  mv -T -- "$source" "$aside"
  mv -T -- "$aside.new" "$source"
  sync "$(dirname -- "$source")"
done < <(jq -c '.[]' <<<"$mounts")
edit --arg s "$service" --arg ref "$ref" '.services[$s].hold = (.services[$s].previous + {kind:"back",ref:$ref})'
converge up -d --no-deps --pull never --wait --wait-timeout 120 "$service"
edit '.pending = null'
release_tag "$(jq -r .tag <<<"$old")"
