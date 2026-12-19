# shellcheck shell=bash
# Loaded by common.sh. Run and attempt are also consumed by the builders.
# shellcheck disable=SC2034,SC2154
main_ci() {
  local rows row sha=$1
  [[ $sha =~ ^[a-f0-9]{40}$ ]] || stop "invalid main CI SHA"
  rows=$(json api "repos/$APP/actions/workflows/ci.yml/runs?branch=main&event=push&head_sha=$sha&per_page=100")
  # Filter again locally. Never select an older success over a newer attempt,
  # even if the newest row has incomplete status or conclusion fields.
  row=$(jq -ce --arg sha "$sha" '
        def positive: type=="number" and .>0 and .==floor;
        select(.total_count==(.workflow_runs|length)) |
        [.workflow_runs[] | select(.path==".github/workflows/ci.yml" and .event=="push"
            and .head_branch=="main" and .head_sha==$sha)] |
        select(length>0 and all(.[]; (.id|positive) and (.run_number|positive) and (.run_attempt|positive))) |
        sort_by(.run_number,.id,.run_attempt) | last' <<<"$rows") ||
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

# Pin PRs can gain jobs as the flake evolves. Require the previous merged
# pin's actual names (including Unicode and matrix suffixes), not just a count.
previous_pin_checks() {
  local base=$1 record revision number info
  object "$NIX" "$base"
  record=$(git -C "$NIX" log --first-parent -1 --format='%H %s' --extended-regexp \
    --grep='^Merge pull request #[0-9]+ from .*/work/joed-r[0-9]+-pin$' "$base")
  [[ $record =~ ^([0-9a-f]{40})\ Merge\ pull\ request\ #([0-9]+)\  ]] ||
    stop "cannot identify previous merged pin on nixcfg main"
  revision=${BASH_REMATCH[1]} number=${BASH_REMATCH[2]}
  info=$(pr "$CFG" "$number")
  jq -ce --arg sha "$revision" --arg head "$(git -C "$NIX" rev-parse "$revision^2")" '
        select(.state=="MERGED" and .mergeCommit.oid==$sha and .headRefOid==$head) |
        .statusCheckRollup | select(type=="array" and length>=29 and
            all(.[]; .status=="COMPLETED" and (.name|type=="string" and length>0))) |
        map(.name) | select(length==(unique|length))' <<<"$info" ||
    retry "incomplete previous pin check inventory on #$number"
}

# Configuration uses JSON arrays so a name is always matched literally.
validate_names() {
  jq -es --arg mode "$2" 'length==1 and (.[0] | type=="array" and
        ($mode=="skips" or length>0) and all(.[]; type=="string" and length>0)
        and length==(unique|length))' <<<"$1" >/dev/null 2>&1 ||
    stop "invalid $2 check list, expected a JSON array of unique names"
}
app_required=${JD_JOEDESK_REQUIRED_CHECKS-'["package","browser","docker","release-set"]'}
app_skips=${JD_JOEDESK_ALLOWED_SKIPS-'[]'}
pin_skips=${JD_NIXCFG_ALLOWED_SKIPS-'[]'}
validate_names "$app_required" required
validate_names "$app_skips" skips
validate_names "$pin_skips" skips
if [[ -v JD_NIXCFG_REQUIRED_CHECKS ]]; then validate_names "$JD_NIXCFG_REQUIRED_CHECKS" required; fi

checks() {
  local required=$app_required skips=$app_skips minimum=1
  if [[ $1 == "$CFG" ]]; then
    [[ -n ${pin_required:-} ]] || stop "missing nixcfg check policy"
    required=${JD_NIXCFG_REQUIRED_CHECKS:-$pin_required}
    minimum=$(jq -er length <<<"$pin_required")
    skips=$pin_skips
  fi
  jq -r --argjson required "$required" --argjson skips "$skips" --argjson minimum "$minimum" '
      .statusCheckRollup as $c |
      if ($c|type)!="array" or ($c|length)==0 then "pending"
      elif any($c[]; (.name|type)!="string" or .name=="" or .status!="COMPLETED" or
            (.conclusion|type)!="string" or .conclusion=="") then "pending"
      elif ($c|length)!=([$c[].name]|unique|length) then "pending"
      elif any($c[]; .name as $n | .conclusion!="SUCCESS" and
            (.conclusion!="SKIPPED" or ($skips|index($n))==null)) then "failed"
      elif ($c|length)<$minimum or ($required - [$c[].name])!=[] then "pending"
      else "green" end' <<<"$2"
}

# Cross-check the rollup with the check runs on the immutable SHA. Compare
# identities as well as names, so stale results or a different app cannot pass.
verify_head_checks() {
  local repo=$1 info=$2 sha runs
  sha=$(jq -er .headRefOid <<<"$info")
  runs=$(json api "repos/$repo/commits/$sha/check-runs?filter=latest&per_page=100")
  jq -e --arg sha "$sha" --arg repo "$repo" --arg cfg "$CFG" --argjson pr "$info" '
        (.check_runs|type=="array" and length>0) and .total_count==(.check_runs|length) and
        all(.check_runs[]; .head_sha==$sha and .status=="completed" and
          (.details_url|type=="string" and length>0) and
          .app.slug==(if $repo==$cfg and .name=="CodeQL" then "github-advanced-security" else "github-actions" end)) and
        ([.check_runs[] | [.name,.details_url,(.conclusion|ascii_upcase)]]|sort)==
        ([$pr.statusCheckRollup[] | [.name,.detailsUrl,.conclusion]]|sort)' <<<"$runs" >/dev/null ||
    retry "check providers or results unconfirmed at $sha"
}
