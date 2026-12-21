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
  # Preserve the old 300 x 45 s wait allowance. Charge scheduled sleeps,
  # never the time the machine was suspended.
  ci_budget=$((300 * 45))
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

# Return 1 on transport errors and 2 on invalid or out-of-scope PRs.
release_pr_read() {
  local repo=$1 pr=$2 branch=$3 data
  data=$(chain_gh pr view "$pr" -R "$repo" --json number,state,isDraft,isCrossRepository,baseRefName,headRefName,headRefOid,statusCheckRollup) || return 1
  jq -ces --arg pr "$pr" --arg branch "$branch" '
        select(length==1) | .[0] |
        select((.number|tostring)==$pr and .state=="OPEN" and .isDraft==false and
            .isCrossRepository==false and .baseRefName=="main" and .headRefName==$branch and
            (.headRefOid|test("^[0-9a-f]{40}$")) and (.statusCheckRollup|type=="array")) |
        {head:.headRefOid, checks:([.statusCheckRollup[] |
            {name,status,conclusion}])}' <<<"$data" || return 2
}

wait_release_pr() {
  local repo=$1 pr=$2 branch=$3 read_at info summary head pending failed total complete
  release_head=''
  ci_begin relpr
  poll_wait relpr 60
  while ((ci_budget > 0)); do
    read_at=$(date +%s)
    info=$(release_pr_read "$repo" "$pr" "$branch") || {
      if (($? != 1)); then stop_chain 4 relpr_ci_failed; fi
      ci_wait "$read_at"
      continue
    }
    summary=$(jq -er '
            .checks as $c | ($c|map(.name)) as $names |
            [.head, ([$c[]|select(.status!="COMPLETED")]|length),
             ([$c[]|select(.status=="COMPLETED" and .conclusion!="SUCCESS")]|length),
             ($c|length),
             (($names|length)==($names|unique|length) and
              all($names[]; type=="string" and length>0) and
              (["package","docker","browser","release-set"] - $names)==[])] | @tsv' <<<"$info") ||
      stop_chain 4 relpr_ci_failed
    read -r head pending failed total complete <<<"$summary"
    say "relpr OPEN $head $pending $failed $total"
    if [[ -z $release_head ]]; then release_head=$head; fi
    [[ $release_head == "$head" ]] || stop_chain 4 "relpr_ci_failed head=$head"
    if ((failed > 0)); then
      if jq -e 'any(.checks[]; .name=="browser" and .status=="COMPLETED" and .conclusion!="SUCCESS")' <<<"$info" >/dev/null; then
        stop_chain 4 "relpr_ci_failed browser head=$head"
      fi
      stop_chain 4 "relpr_ci_failed head=$head"
    fi
    if [[ $pending == 0 && $complete == true ]]; then return 0; fi
    ci_wait "$read_at"
  done
  stop_chain 4 relpr_timeout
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

pin_snapshot() {
  local repo=$1 pr=$2 branch=$3 data
  data=$(chain_gh pr view "$pr" -R "$repo" --json number,state,isDraft,isCrossRepository,baseRefName,headRefName,headRefOid,mergeStateStatus,statusCheckRollup) || return 1
  jq -ers --arg pr "$pr" --arg branch "$branch" '
    select(length==1) | .[0] |
    select((.number|tostring)==$pr and .state=="OPEN" and .isDraft==false and
      .isCrossRepository==false and .baseRefName=="main" and .headRefName==$branch and
      (.headRefOid|test("^[0-9a-f]{40}$")) and (.statusCheckRollup|type=="array")) |
    [.headRefOid,.mergeStateStatus,
      ([.statusCheckRollup[]|select(.status!="COMPLETED")]|length),
      ([.statusCheckRollup[]|select(.status=="COMPLETED" and .conclusion!="SUCCESS" and .conclusion!="SKIPPED" and .conclusion!="NEUTRAL")]|length),
      (.statusCheckRollup|length)] | @tsv' <<<"$data" || return 2
}

wait_pin_pr() {
  local i snapshot confirm head merge_state pending failed total
  poll_wait pin 90
  if [[ ! -f nixcfg-main-free.flag ]]; then
    say "HOLD_WAIT nixcfg main held by OPS"
    while [[ ! -f nixcfg-main-free.flag ]]; do sleep 120; done
  fi
  say "HOLD released"
  for ((i = 0; i < 400; i++)); do
    snapshot=$(pin_snapshot "$@") || {
      if (($? != 1)); then stop_chain 8 invalid_pin_pr; fi
      poll_wait pin 45
      continue
    }
    say "pin $snapshot"
    read -r head merge_state pending failed total <<<"$snapshot"
    [[ $failed == 0 ]] || stop_chain 9 "pin_ci_failed head=$head"
    if [[ $merge_state == BEHIND ]]; then
      chain_gh pr update-branch "$2" -R "$1" || stop_chain 9 pin_update_failed
      poll_wait pin 60
      continue
    fi
    if [[ $merge_state == CLEAN && $pending == 0 && $total -ge 1 ]]; then
      poll_wait pin 20
      if confirm=$(pin_snapshot "$@") && [[ $confirm == "$snapshot" ]]; then
        # shellcheck disable=SC2034 # consumed by the runner's --match-head-commit
        pin_head=$head
        return
      fi
    fi
    poll_wait pin 45
  done
  stop_chain 10 pin_gate_timeout
}
