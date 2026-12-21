# shellcheck shell=bash
# Loaded by the chain and builders. Run and attempt are also consumed by jd-pin.
# shellcheck disable=SC2034,SC2154
latest_main_run() {
  local sha=$1
  # Filter again locally. Never select an older success over a newer attempt,
  # even if the newest row has incomplete status or conclusion fields.
  jq -ces --arg sha "$sha" '
        select(length==1) | .[0] |
        def positive: type=="number" and .>0 and .==floor;
        select(.total_count==(.workflow_runs|length)) |
        [.workflow_runs[] | select(.path==".github/workflows/ci.yml" and .event=="push"
            and .head_branch=="main" and .head_sha==$sha)] |
        select(length>0 and all(.[]; (.id|positive) and (.run_number|positive) and (.run_attempt|positive))) |
        sort_by(.run_number,.id,.run_attempt) | last'
}

main_ci() {
  local rows row sha=$1
  [[ $sha =~ ^[a-f0-9]{40}$ ]] || stop "invalid main CI SHA"
  rows=$(json api "repos/$APP/actions/workflows/ci.yml/runs?branch=main&event=push&head_sha=$sha&per_page=100")
  row=$(latest_main_run "$sha" <<<"$rows") ||
    retry "no confirmed main ci.yml push run at $sha yet"
  [[ $(jq -r .status <<<"$row") == completed ]] || retry "main CI pending at $sha"
  case $(jq -r '.conclusion // empty' <<<"$row") in
  success) ;;
  '') retry "missing main CI conclusion at $sha" ;;
  *) stop "main CI failed at $sha" ;;
  esac
  run=$(jq -r .id <<<"$row")
  attempt=$(jq -r .run_attempt <<<"$row")
  log "green main CI run $run attempt $attempt"
}
