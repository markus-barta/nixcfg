# shellcheck shell=bash
# Loaded by the detached chain. The caller supplies say() and stop_chain().

# A relative sleep may still have time left on resume. Check wall time in
# small slices, including the first wait after PR creation. Never busy-wait.
poll_wait() {
  local phase=$1 delay=$2 now last slice
  now=$(date +%s)
  # A pending read itself may have spanned a wake.
  if [[ -n ${3:-} ]] && ((now - $3 > delay + 5)); then
    say "POLL_GAP $phase read=$((now - $3))s"
    return
  fi
  while ((delay > 0)); do
    slice=$((delay < 5 ? delay : 5))
    last=$now
    sleep "$slice" || exit 1
    now=$(date +%s)
    if ((now - last > slice + 2)); then
      say "POLL_GAP $phase elapsed=$((now - last))s expected=${slice}s"
      return
    fi
    delay=$((delay - slice))
  done
}

ci_begin() {
  ci_phase=$1
  ci_start=$(date +%s)
  # Charge scheduled sleeps, never the time the machine was suspended.
  ci_budget=$((300 * 45))
  if [[ $ci_phase == pin ]]; then ci_budget=$((400 * 45)); fi
}

ci_wait() {
  local age delay=45
  age=$(($(date +%s) - ci_start))
  if ((age >= 20 * 60 && age < 40 * 60)); then delay=15; fi
  ci_budget=$((ci_budget - delay))
  poll_wait "$ci_phase" "$delay" "$1"
}

# The chain runs without common.sh's exit traps. Bound each call, including
# mutations, and discard output on error before parsing a response.
chain_gh() {
  timeout -k 10 90 "${JD_GH:?}" "$@"
}

# Strict mode is ineffective without a required check. Enforce it for all
# actors, including admins, and reject any PR bypass allowances.
classic_strict() {
  local data
  data=$(chain_gh api "repos/$1/branches/main/protection") || return 1
  jq -es '
    def named: type=="string" and test("\\S");
    def no_bypass: .==null or (type=="object" and all(.[]; .==[]));
    length==1 and (.[0] |
      .enforce_admins.enabled==true and
      (.required_pull_request_reviews.bypass_pull_request_allowances | no_bypass) and
      (.required_status_checks | .strict==true and
        ((.contexts|type=="array" and any(.[]; named)) or
         (.checks|type=="array" and any(.[]; .context|named)))))' <<<"$data" >/dev/null
}

# /rules/branches returns only active rules, including inherited rules, but
# omits bypass actors. Verify the actual ruleset that supplied the strict rule.
# A missing (redacted) bypass list is not proof of an empty list.
strict_ruleset() {
  local repo=$1 id=$2 data
  data=$(chain_gh api "repos/$repo/rulesets/$id") || return 1
  jq -es --arg id "$id" '
    length==1 and (.[0] | (.id|tostring)==$id and .target=="branch" and
      .enforcement=="active" and .bypass_actors==[] and (.rules|type=="array") and
      any(.rules[]; .type=="required_status_checks" and
        .parameters.strict_required_status_checks_policy==true and
        (.parameters.required_status_checks|type=="array" and
          any(.[]; .context|type=="string" and test("\\S")))))' \
    <<<"$data" >/dev/null
}

main_policy() {
  local repo=$1 data ids id
  # Require protection for everyone, regardless of the PAT owner's role.
  data=$(chain_gh api "repos/$repo/branches/main") &&
    jq -es 'length==1 and (.[0] | .name=="main" and .protected==true and
      .protection.enabled==true and .protection.required_status_checks.enforcement_level=="everyone")' \
      <<<"$data" >/dev/null || return 1

  # Never fall back to classic protection on a failed or partial rules read.
  # A merge queue on ANY page disqualifies even a strictly protected branch.
  data=$(chain_gh api "repos/$repo/rules/branches/main" --paginate --slurp) || return 1
  ids=$(jq -ers '
    select(length==1) | .[0] |
    select(type=="array" and length>0 and all(.[]; type=="array")) |
    select(all(.[][]; (.type|type=="string" and length>0) and .type!="merge_queue")) |
    [.[][] | select(.type=="required_status_checks" and
      .parameters.strict_required_status_checks_policy==true and
      (.parameters.required_status_checks|type=="array" and
        any(.[]; .context|type=="string" and test("\\S")))) |
      .ruleset_id | select(type=="number" and .>0 and .==floor)] | unique | join("\n")
  ' <<<"$data") || return 1
  while read -r id; do
    if [[ -n $id ]] && strict_ruleset "$repo" "$id"; then return 0; fi
  done <<<"$ids"
  classic_strict "$repo"
}

# A private repo can return 404 for an under-scoped token. Verify the
# authenticated user and Actions read access in BOTH repos before any write.
preflight() {
  local repo data
  data=$(chain_gh api user) &&
    jq -es 'length==1 and (.[0].login|type=="string" and length>0)' <<<"$data" >/dev/null || return 1
  for repo in "$@"; do
    main_policy "$repo" || {
      echo "Cannot verify strict, queue-free main protection for $repo" >&2
      return 1
    }
    # Classic protection can also enable a queue independently of rulesets.
    # Check before either PR exists, then use isMergeQueueEnabled on the PR.
    # shellcheck disable=SC2016 # GraphQL variables.
    data=$(chain_gh api graphql -f owner="${repo%/*}" -f name="${repo#*/}" -f query='
      query($owner:String!, $name:String!) {
        repository(owner:$owner, name:$name) {
          nameWithOwner mergeCommitAllowed mergeQueue(branch:"main") { id }
        }
      }') &&
      jq -es --arg repo "$repo" 'length==1 and (.[0] | .errors==null and (.data.repository |
        .nameWithOwner==$repo and .mergeCommitAllowed==true and
        has("mergeQueue") and .mergeQueue==null))' <<<"$data" >/dev/null || return 1
    data=$(chain_gh api "repos/$repo/actions/runs?per_page=1") &&
      jq -es 'length==1 and (.[0].workflow_runs|type=="array") and
        (.[0].total_count|type=="number" and .>=0)' <<<"$data" >/dev/null || return 1
  done
}

# One line from a successful builder. No extra output, abbreviated SHA,
# other repository or unverified fallback to the first head seen in polling.
publication() {
  local record=$1 repo=$2 url
  IFS=$'\t' read -r url verified_head verified_base <<<"$record"
  verified_pr=${url##*/}
  [[ $verified_pr =~ ^[1-9][0-9]*$ && $url == "https://github.com/$repo/pull/$verified_pr" &&
    $verified_head =~ ^[0-9a-f]{40}$ && $verified_base =~ ^[0-9a-f]{40}$ &&
    $record == "$url"$'\t'"$verified_head"$'\t'"$verified_base" ]]
}

# 1 means the transport failed. A successful response for another PR,
# head or base is a hard stop, even on the first poll.
pr_snapshot() {
  local repo=$1 pr=$2 branch=$3 head=$4 base=$5 data
  data=$(chain_gh pr view "$pr" -R "$repo" --json number,state,isDraft,isCrossRepository,baseRefName,baseRefOid,headRefName,headRefOid,mergeStateStatus) || return 1
  jq -ers --arg pr "$pr" --arg branch "$branch" --arg head "$head" --arg base "$base" '
    select(length==1) | .[0] |
    select((.number|tostring)==$pr and .state=="OPEN" and .isDraft==false and
      .isCrossRepository==false and .baseRefName=="main" and .headRefName==$branch and
      .headRefOid==$head and (.baseRefOid==$base or .mergeStateStatus=="BEHIND")) |
    .mergeStateStatus | select(type=="string" and length>0)' <<<"$data" || return 2
}

# 0 green, 1 still pending or transient read failure, 2 invalid or failed.
pr_ci() {
  local repo=$1 pr=$2 branch=$3 head=$4 rows workflow row run attempt jobs result pending=0
  local endpoint="repos/$repo/actions/runs?event=pull_request&head_sha=$head&per_page=100"
  local -A passed=()
  shift 4
  rows=$(chain_gh api "$endpoint") || return 1
  for workflow in "$@"; do
    row=$(pr_run "$repo" "$pr" "$branch" "$head" "$workflow" <<<"$rows") || return 2
    case $row in
    pending)
      pending=1
      continue
      ;;
    failed)
      say "$workflow failed head=$head"
      return 2
      ;;
    esac
    read -r run attempt <<<"$row"
    jobs=$(chain_gh api "repos/$repo/actions/runs/$run/attempts/$attempt/jobs?per_page=100") || return 1
    result=$(pr_jobs "$workflow" "$head" "$run" <<<"$jobs") || return 2
    [[ $result == success ]] || {
      say "$workflow failed jobs run=$run attempt=$attempt"
      return 2
    }
    passed[$workflow]=$row
  done
  ((pending == 0)) || return 1

  # A newer attempt may have started while we fetched the job lists.
  rows=$(chain_gh api "$endpoint") || return 1
  for workflow in "$@"; do
    row=$(pr_run "$repo" "$pr" "$branch" "$head" "$workflow" <<<"$rows") || return 2
    [[ $row == "${passed[$workflow]}" ]] || return 2
  done
}

wait_pr() {
  local phase=$1 code=$2 read_at state rc
  shift 2
  local -a workflows=(ci.yml)
  if [[ $phase == pin ]]; then workflows=(format-check.yml check.yml); fi
  ci_begin "$phase"
  while ((ci_budget > 0)); do
    read_at=$(date +%s)
    rc=0
    state=$(pr_snapshot "$@") || rc=$?
    if ((rc == 2)); then stop_chain "$code" "invalid_${phase}_pr"; fi
    if ((rc == 0)); then
      say "$phase $state head=$4"
      [[ $state != BEHIND ]] || stop_chain "$code" "${phase}_behind_rebuild_required"
      pr_ci "$1" "$2" "$3" "$4" "${workflows[@]}" || rc=$?
      if ((rc == 2)); then stop_chain "$code" "${phase}_ci_failed"; fi
      # Re-read identity after the potentially slow Actions calls. No
      # server-side branch update may replace the locally verified head.
      if ((rc == 0)) && [[ $state == CLEAN ]]; then
        state=$(pr_snapshot "$@") || stop_chain "$code" "invalid_${phase}_pr"
        [[ $state == CLEAN ]] || stop_chain "$code" "${phase}_no_longer_clean"
        return 0
      fi
    fi
    ci_wait "$read_at"
  done
  stop_chain "$code" "${phase}_timeout"
}

wait_release_pr() {
  wait_pr relpr 4 "$@"
}

# gh pr view does not expose the queue fields. Check them together with the
# current PR identity, including queues enabled through classic protection.
direct_merge_ready() {
  local repo=$1 pr=$2 base=$3 head=$4 data
  # shellcheck disable=SC2016 # GraphQL variables, passed separately below.
  data=$(chain_gh api graphql -f owner="${repo%/*}" -f name="${repo#*/}" -F number="$pr" -f query='
    query($owner:String!, $name:String!, $number:Int!) {
      repository(owner:$owner, name:$name) {
        pullRequest(number:$number) {
          number state isDraft isCrossRepository baseRefName baseRefOid headRefOid
          mergeStateStatus mergeable autoMergeRequest { enabledAt }
          isMergeQueueEnabled isInMergeQueue mergeQueueEntry { id }
        }
      }
    }') || return 1
  jq -es --arg pr "$pr" --arg base "$base" --arg head "$head" '
    length==1 and (.[0] | .errors==null and (.data.repository.pullRequest |
      (.number|tostring)==$pr and .state=="OPEN" and .isDraft==false and
      .isCrossRepository==false and .baseRefName=="main" and .baseRefOid==$base and
      .headRefOid==$head and .mergeStateStatus=="CLEAN" and .mergeable=="MERGEABLE" and
      .isMergeQueueEnabled==false and .isInMergeQueue==false and
      has("mergeQueueEntry") and .mergeQueueEntry==null and
      has("autoMergeRequest") and .autoMergeRequest==null))' <<<"$data" >/dev/null
}

# The synchronous PUT matches the verified head but cannot lock main. Check
# the live ref last and rely on strict status checks for the remaining race.
# Unlike gh pr merge this endpoint cannot enqueue or enable auto-merge.
merge_verified() {
  local repo=$1 clone=$2 pr=$3 base=$4 head=$5 data sha
  verify_origin "$clone" "$repo" || return 1
  main_policy "$repo" && direct_merge_ready "$repo" "$pr" "$base" "$head" || return 1
  data=$(chain_gh api "repos/$repo/git/ref/heads/main") &&
    jq -es --arg base "$base" 'length==1 and (.[0] | .ref=="refs/heads/main" and
      .object.type=="commit" and .object.sha==$base)' <<<"$data" >/dev/null || return 1
  # OPS can withdraw approval during any of the network reads above.
  if [[ $repo == markus-barta/nixcfg ]]; then ops_approved "${6:?}" || return 8; fi
  data=$(chain_gh api --method PUT "repos/$repo/pulls/$pr/merge" -f sha="$head" -f merge_method=merge) || return 1
  sha=$(jq -ers 'select(length==1) | .[0] | select(.merged==true) |
    .sha | select(type=="string" and length==40 and test("^[0-9a-f]{40}$"))' <<<"$data") || return 1
  data=$(chain_gh pr view "$pr" -R "$repo" --json number,state,mergeCommit) || return 1
  jq -es --arg pr "$pr" --arg sha "$sha" 'length==1 and (.[0] |
    (.number|tostring)==$pr and .state=="MERGED" and .mergeCommit.oid==$sha)' <<<"$data" >/dev/null || return 1
  fetch_commit "$clone" "$sha" >&2 || return 1
  verify_merge_tree "$clone" "$sha" "$base" "$head" || {
    echo "Unexpected merge parents or tree for $repo #$pr at $sha" >&2
    return 1
  }
  printf '%s\n' "$sha"
}

# Respect backoff even on a short clock jump. Reserve 20 s for the next
# transfer and stop promptly if the box slept through the retry window.
ops_backoff() {
  local delay=$1 deadline=$2 slice
  while ((delay > 0)); do
    (($(date +%s) + delay + 20 <= deadline)) || return 1
    slice=$((delay < 5 ? delay : 5))
    sleep "$slice" || return 1
    delay=$((delay - slice))
  done
  (($(date +%s) + 20 <= deadline))
}

# Keep the original payload across attempts. A lost reply can mean the
# mailbox accepted the request. Do not retry after any verified receipt.
# This URL is public unit configuration and visible in curl's argv. A future
# authenticated route needs a separate runtime LoadCredential read from file.
request_ops_switch() {
  local body=$1 attempt=0 delay deadline reply status id rc
  deadline=$(($(date +%s) + 360))
  for delay in 0 15 30 60 120; do
    if ! ops_backoff "$delay" "$deadline"; then
      say "OPS_RETRY_WINDOW_EXPIRED"
      return 1
    fi
    attempt=$((attempt + 1))
    rc=0
    reply=$(curl -q -sS -m 20 -w $'\n%{http_code}' -X POST --url "${JD_OPS_MAILBOX_URL:?}" \
      -H 'Content-Type: application/json' -d "$body" 2>/dev/null) || rc=$?
    status=${reply##*$'\n'}
    if [[ $reply != *$'\n'* || ! $status =~ ^[0-9]{3}$ ]]; then status=000; fi
    if ((rc == 0)) && [[ $status == 2?? ]] &&
      id=$(jq -ces 'select(length==1) | .[0] | objects | .id |
                select((type=="string" and test("\\S") and (test("[[:cntrl:]]")|not)) or
                       (type=="number" and .>0 and .==floor))' \
        <<<"${reply%$'\n'*}" 2>/dev/null); then
      say "OPS_ACK attempt=$attempt http=$status id=$id"
      say OPS_REQUESTED
      return 0
    fi
    say "OPS_ATTEMPT_FAILED attempt=$attempt curl=$rc http=$status"
  done
  return 1
}

# Check the exact main push both before cutting the release and after merging
# it. Stop on any failed conclusion, including a failed browser job.
wait_main() {
  local repo=$1 sha=$2 phase=$3 code=$4 read_at rows row current status result run_id=''
  ci_begin "$phase"
  while ((ci_budget > 0)); do
    read_at=$(date +%s)
    if rows=$(chain_gh api "repos/$repo/actions/workflows/ci.yml/runs?branch=main&event=push&head_sha=$sha&per_page=100") &&
      row=$(latest_main_run "$sha" <<<"$rows"); then
      read -r current status result <<<"$(jq -r '[.id,.status,(.conclusion // "-")] | @tsv' <<<"$row")"
      if [[ -z $run_id ]]; then
        run_id=$current
        say "$phase CI run=$run_id sha=$sha"
      fi
      [[ $current == "$run_id" ]] || stop_chain "$code" "${phase}_ci_run_changed"
      if [[ $status == completed ]]; then
        [[ $result == success ]] || stop_chain "$code" "${phase}_ci_failed result=$result run=$run_id"
        say "$phase CI success run=$run_id"
        return
      fi
    fi
    ci_wait "$read_at"
  done
  stop_chain "$code" "${phase}_ci_timeout"
}

ops_approved() {
  python3 -I "${bin:?}/lib/manifest.py" --approval "$1"
}

wait_pin_pr() {
  local instance=$6 remaining rc deadline limit=${JD_OPS_HOLD_TIMEOUT:-1800}
  [[ $limit =~ ^[1-9][0-9]*$ ]] || stop_chain 8 invalid_hold_timeout
  deadline=$((SECONDS + limit))
  say "HOLD_WAIT r$instance"
  while true; do
    remaining=$((deadline - SECONDS))
    ((remaining > 0)) || stop_chain 10 pin_hold_timeout
    if ops_approved "$instance"; then break; else rc=$?; fi
    ((rc == 75)) || stop_chain 8 invalid_pin_approval
    poll_wait hold "$((remaining < 15 ? remaining : 15))"
  done
  say "HOLD released r$instance"
  wait_pr pin 9 "${@:1:5}"
}
