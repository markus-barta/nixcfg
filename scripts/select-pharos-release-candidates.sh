#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 3 ]]; then
  printf 'usage: %s RELEASE_SET_JSON NIXCFG_ROOT OUTPUT\n' "${0##*/}" >&2
  exit 2
fi

metadata=$1
nixcfg_root=$2
output=$3
script_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
python3 "$script_root/scripts/pharos-release-metadata.py" validate --kind auto "$metadata"
version=$(jq -er .version "$metadata")
title="PHAROS-90: roll fleet to Pharos ${version}"
branch="automation/pharos-release-${version}"

if [[ -z "${NIXCFG_REPOSITORY:-}" ]]; then
  printf 'pharos_release_existing=failed reason=missing_input name=NIXCFG_REPOSITORY\n' >&2
  exit 1
fi
nixcfg_paths=(
  pharos-release.json
  hosts/csb0/docker/compose-spec.nix
  hosts/csb1/docker/compose-spec.nix
  hosts/hsb0/docker/compose-spec.nix
  hosts/hsb1/docker/compose-spec.nix
  hosts/hsb8/docker/compose-spec.nix
  hosts/hsb9/docker/compose-spec.nix
  tests/T80-shared-flow-activation.sh
)

proposal_row() {
  local label=$1
  local repository=$2
  local proposals
  local count

  proposals=$(gh pr list \
    --repo "$repository" \
    --state open \
    --limit 100 \
    --json title,url,headRefName,headRefOid,baseRefName)
  count=$(jq --arg title "$title" '[.[] | select(.title == $title)] | length' <<<"$proposals")
  if [[ "$count" -gt 1 ]]; then
    printf 'pharos_release_existing=failed reason=duplicate_proposals repo=%s\n' "$label" >&2
    return 1
  fi
  if [[ "$count" -eq 1 ]]; then
    jq -r --arg title "$title" \
      '.[] | select(.title == $title) | [.url, .headRefName, .headRefOid, .baseRefName] | @tsv' \
      <<<"$proposals"
  fi
}

validate_main() {
  local label=$1
  local root=$2
  local head
  local main

  head=$(git -C "$root" rev-parse HEAD)
  main=$(git -C "$root" rev-parse --verify refs/remotes/origin/main)
  if [[ "$head" != "$main" ]] ||
    [[ -n "$(git -C "$root" status --porcelain --untracked-files=no)" ]]; then
    printf 'pharos_release_existing=failed reason=main_checkout_not_clean repo=%s\n' "$label" >&2
    exit 1
  fi
}

validate_proposal() {
  local label=$1
  local root=$2
  local row=$3
  shift 3
  local -a allowed=("$@")
  local url
  local head_branch
  local sha
  local base
  local fetched
  local path
  local changed=false

  IFS=$'\t' read -r url head_branch sha base <<<"$row"
  if [[ "$head_branch" != "$branch" || "$base" != main || ! "$sha" =~ ^[0-9a-f]{40}$ ]]; then
    printf 'pharos_release_existing=failed reason=proposal_identity_mismatch repo=%s\n' "$label" >&2
    exit 1
  fi
  git -C "$root" fetch --no-tags origin "refs/heads/$head_branch"
  fetched=$(git -C "$root" rev-parse FETCH_HEAD)
  if [[ "$fetched" != "$sha" ]]; then
    printf 'pharos_release_existing=failed reason=proposal_head_mismatch repo=%s\n' "$label" >&2
    exit 1
  fi
  while IFS= read -r path; do
    [[ -n "$path" ]] || continue
    changed=true
    if [[ ! " ${allowed[*]} " == *" $path "* ]]; then
      printf 'pharos_release_existing=failed reason=proposal_path_out_of_scope repo=%s path=%s\n' \
        "$label" "$path" >&2
      exit 1
    fi
  done < <(git -C "$root" diff --name-only "refs/remotes/origin/main...$sha")
  if [[ "$changed" != true ]] ||
    ! git -C "$root" diff --name-only "refs/remotes/origin/main...$sha" | grep -Fxq pharos-release.json; then
    printf 'pharos_release_existing=failed reason=proposal_missing_release_change repo=%s\n' "$label" >&2
    exit 1
  fi
  # Before the checkout, which may replace this script and its helper.
  python3 "$script_root/scripts/pharos-release-metadata.py" t80-pin \
    --root "$root" --base "$(git -C "$root" merge-base refs/remotes/origin/main "$sha")" \
    --candidate "$metadata" \
    <(git -C "$root" show "$sha:tests/T80-shared-flow-activation.sh")
  git -C "$root" checkout --detach "$sha"
  python3 "$script_root/scripts/pharos-release-metadata.py" validate \
    --kind local \
    "$root/pharos-release.json"
  if [[ -n "$(git -C "$root" status --porcelain --untracked-files=no)" ]] ||
    ! python3 "$script_root/scripts/pharos-release-metadata.py" matches \
      --active "$root/pharos-release.json" \
      --candidate "$metadata"; then
    printf 'pharos_release_existing=failed reason=proposal_reference_mismatch repo=%s\n' "$label" >&2
    exit 1
  fi

  printf '%s_changed=true\n%s_branch=%s\n%s_sha=%s\n%s_url=%s\n' \
    "$label" "$label" "$branch" "$label" "$sha" "$label" "$url" >>"$output"
}

validate_main nix "$nixcfg_root"
nix_row=$(proposal_row nix "$NIXCFG_REPOSITORY")

if [[ -z "$nix_row" ]]; then
  printf 'reused=false\n' >>"$output"
  printf 'pharos_release_existing=none version=%s\n' "$version"
  exit 0
fi

validate_proposal nix "$nixcfg_root" "$nix_row" "${nixcfg_paths[@]}"
printf 'reused=true\n' >>"$output"
printf 'pharos_release_existing=reused version=%s\n' "$version"
