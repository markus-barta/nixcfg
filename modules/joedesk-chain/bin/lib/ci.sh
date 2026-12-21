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

# Query by the builder's SHA, then scope locally to this same-repository PR.
# Never fall back to an older passing run or silently ignore a second page.
pr_run() {
  local repo=$1 pr=$2 branch=$3 head=$4 workflow=$5
  jq -ers --arg repo "$repo" --arg pr "$pr" --arg branch "$branch" \
    --arg head "$head" --arg path ".github/workflows/$workflow" '
    def positive: type=="number" and .>0 and .==floor;
    select(length==1) | .[0] |
    select((.workflow_runs|type=="array") and .total_count==(.workflow_runs|length)) |
    [.workflow_runs[] | select(.path==$path and .event=="pull_request" and
      .head_branch==$branch and .head_sha==$head and .head_repository.full_name==$repo)] |
    if length==0 then "pending"
    else
      select(all(.[]; (.id|positive) and (.run_number|positive) and (.run_attempt|positive))) |
      max_by(.run_number,.id,.run_attempt) |
      select(any(.pull_requests[]; (.number|tostring)==$pr and .base.ref=="main")) |
      if .status!="completed" then "pending"
      elif .conclusion!="success" then "failed"
      else [.id,.run_attempt] | @tsv end
    end'
}

# Require explicit successes. The pin fast path deliberately skips other
# hosts and fleet jobs. No failed, neutral, duplicate or unfinished job passes.
pr_jobs() {
  local workflow=$1 head=$2 run=$3
  jq -ers --arg workflow "$workflow" --arg head "$head" --arg run "$run" '
    def required:
      if $workflow=="ci.yml" then ["package","docker","browser","release-set"]
      elif $workflow=="format-check.yml" then ["📄 Check code formatting with \"just format\""]
      elif $workflow=="check.yml" then [
        "Classify JoeDesk board pin", "JoeDesk board and Results contracts",
        "Farbspiel v3 VM gate", "Pharos fleet release compatibility",
        "🔎️ Eval flake (csb0)", "🔎️ Eval flake — all hosts"
      ] else error("unknown workflow") end;
    select(length==1) | .[0] |
    select((.jobs|type=="array") and .total_count==(.jobs|length)) |
    .jobs as $jobs | ($jobs|map(.name)) as $names |
    select(($names|unique|length)==($names|length) and
      all($jobs[]; (.run_id|tostring)==$run and .head_sha==$head and
        (.name|type=="string" and length>0))) |
    if all($jobs[]; .status=="completed" and
        (.conclusion=="success" or ($workflow=="check.yml" and .conclusion=="skipped"))) and
        (required - [$jobs[]|select(.conclusion=="success")|.name])==[]
    then "success" else "failed" end'
}
