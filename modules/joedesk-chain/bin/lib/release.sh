# shellcheck shell=bash
# Loaded by jd-release after base_for and tempdir.
# shellcheck disable=SC2154
# Both endpoints return pages of REST pull requests. A closed PR can have
# a test merge SHA even if it was never merged. Require merged_at as well.
merged_pulls() {
  local pages
  pages=$(json api "$1" --paginate --slurp)
  jq -ce --arg repo "$repo" --rawfile commits "$scratch/range" '
        def sha: type=="string" and test("^[0-9a-f]{40}$");
        def valid: (.number|type=="number" and .>0 and .==floor)
            and (.title|type=="string" and length>0)
            and (.head.ref|type=="string" and length>0)
            and (.head.sha|sha)
            and (.merged_at|type=="string" and length>0);
        INDEX($commits|split("\n")[]; .) as $range |
        select(type=="array" and length>0 and all(.[]; type=="array")) |
        select(all(.[][]; (.state=="open" or .state=="closed") and has("merged_at")
            and .base.ref and .base.repo.full_name and (.head|has("repo")))) |
        [.[][] | select(.state=="closed" and .merged_at!=null and .base.ref=="main"
            and .base.repo.full_name==$repo and .head.repo.full_name==$repo)] |
        select(all(.[]; .merge_commit_sha|sha)) |
        map(select($range[.merge_commit_sha])) | select(all(.[]; valid)) |
        map({number,title,headRefOid:.head.sha,branch:.head.ref,merge:.merge_commit_sha}) |
        unique_by(.number)' <<<"$pages" || retry "incomplete GitHub PR metadata for $1"
}

release_changes() {
  local sha last=$previous
  local -a main_commits
  # Match the actual Git range, independent of PR creation/merge timestamps.
  # The per-commit endpoint alone can return only the outer integration PR.
  echo "$previous" >"$scratch/range"
  git -C "$JOE" rev-list "$previous..$base" >>"$scratch/range"
  merged_pulls "repos/$repo/pulls?state=closed&base=main&per_page=100" >"$scratch/pulls"
  prior_pr=$(jq -er --arg sha "$previous" --arg branch "work/joed-r$prior_seq-release" '
        map(select(.merge==$sha and .branch==$branch)) | select(length==1) | .[0].number
        ' "$scratch/pulls") || stop "cannot verify previous release PR at $previous"
  log "verified previous release $previous via #$prior_pr"
  git -C "$JOE" rev-list --first-parent --reverse "$previous..$base" >"$scratch/main"
  mapfile -t main_commits <"$scratch/main"
  : >"$scratch/verified"
  for sha in "${main_commits[@]}"; do
    # Always verify the main commit itself, even when it contains worker PRs.
    jq -c --arg sha "$sha" '.[] | select(.merge==$sha)' "$scratch/pulls" >"$scratch/outer"
    if [[ ! -s $scratch/outer ]]; then
      # Rebase merges may place several commits on main. GitHub only
      # records the final SHA as merge_commit_sha. Require association
      # with this commit and a merge at or after it on this main line.
      merged_pulls "repos/$repo/commits/$sha/pulls?per_page=100" >"$scratch/associated"
      jq -c --rawfile main "$scratch/main" --arg sha "$sha" '
                ($main|split("\n")) as $range | .[] |
                select(.merge as $m | ($range|index($m)) >= ($range|index($sha)))
                ' "$scratch/associated" >"$scratch/outer"
    fi
    [[ -s $scratch/outer ]] || stop "no merged $repo PR to main for first-parent commit $sha"
    log "verified $sha via $(jq -rs 'map("#"+(.number|tostring))|join(", ")' "$scratch/outer")"

    # Prefer the individual changes introduced by this merge, in Git
    # order. A squash or an integration without nested PRs stands alone.
    git -C "$JOE" rev-list --topo-order --reverse "$last..$sha" >"$scratch/slice"
    jq -c --rawfile slice "$scratch/slice" --arg sha "$sha" '
            ($slice|split("\n")) as $order |
            map(select(.merge!=$sha and (.merge as $m | $order|index($m)!=null))) |
            sort_by((.merge as $m | $order|index($m)), .number)[]' "$scratch/pulls" >"$scratch/inner"
    if [[ -s $scratch/inner ]]; then
      cat "$scratch/inner" >>"$scratch/verified"
    else
      cat "$scratch/outer" >>"$scratch/verified"
    fi
    last=$sha
  done
  jq -cs 'reduce .[] as $pr ({}; .[$pr.number|tostring]=$pr) |
        .[] | {number,title,headRefOid}' "$scratch/verified" >"$scratch/changes"
}
