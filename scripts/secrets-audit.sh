#!/usr/bin/env bash
#
# secrets-audit.sh — Detect drift between the nixcfg-secrets *.age files and secrets.nix
#
# Usage:
#   ./scripts/secrets-audit.sh           # Print report; exit 1 on any drift
#   ./scripts/secrets-audit.sh --quiet   # Print only on drift; exit 1 on any drift
#   ./scripts/secrets-audit.sh --json    # Machine-readable output (requires jq)
#
# Drift categories:
#   declared-but-missing — declaration in secrets.nix has no file on disk
#                          (probably planned secret not yet `agenix -e`'d, OR
#                          stale declaration after a delete)
#   on-disk-but-undeclared — .age file in nixcfg-secrets has no entry in secrets.nix
#                            (orphan; unreachable by agenix --rekey, won't
#                            decrypt to any host)
#
# Exit codes:
#   0 — no drift
#   1 — drift detected
#   2 — usage / environment error
#
set -euo pipefail

# Colors (mirror runbook-secrets.sh palette)
RED=$'\033[0;31m'
GREEN=$'\033[0;32m'
YELLOW=$'\033[1;33m'
CYAN=$'\033[0;36m'
RESET=$'\033[0m'

# Args
MODE="report" # report | quiet | json
case "${1:-}" in
"") ;;
--quiet) MODE="quiet" ;;
--json) MODE="json" ;;
-h | --help)
  sed -n '2,/^$/p' "$0" | sed 's/^# \{0,1\}//'
  exit 0
  ;;
*)
  echo "${RED}error:${RESET} unknown arg '$1' (try --help)" >&2
  exit 2
  ;;
esac

# OPS-846: the agenix files and rules live in the private repo
# markus-barta/nixcfg-secrets (files and secrets.nix at its root). Resolve, in order:
#   1. $SECRETS_DIR when set (CI, tests, callers that already know the path)
#   2. the current git checkout when it is a nixcfg-secrets checkout
#      (secrets.nix at its top level)
#   3. the input locked by the nixcfg checkout this script lives in
#      (nix eval .#commonArgs.secretsDir; lets external callers like inspr-doctor
#      invoke the audit by absolute path from any cwd)
if [[ -z "${SECRETS_DIR:-}" ]]; then
  TOP="$(git rev-parse --show-toplevel 2>/dev/null || true)"
  if [[ -n "$TOP" && -f "$TOP/secrets.nix" && ! -f "$TOP/flake.nix" ]]; then
    SECRETS_DIR="$TOP"
  else
    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    SECRETS_DIR="$(nix eval --raw --no-update-lock-file "$SCRIPT_DIR/..#commonArgs.secretsDir" 2>/dev/null || true)"
  fi
fi
if [[ -z "$SECRETS_DIR" || ! -f "$SECRETS_DIR/secrets.nix" ]]; then
  echo "${RED}error:${RESET} cannot locate the nixcfg-secrets files (set SECRETS_DIR, run inside a nixcfg-secrets checkout, or from nixcfg with access to its private input)" >&2
  exit 2
fi
SECRETS_NIX="$SECRETS_DIR/secrets.nix"

# Build the two sets. Some declarations include a path prefix (for example,
# "agents/shared/FOO.age"), so retain each file's path below the secrets root.
disk_paths="$(find "$SECRETS_DIR" -name '*.age' -type f -printf '%P\n' 2>/dev/null ||
  find "$SECRETS_DIR" -name '*.age' -type f | sed "s|^$SECRETS_DIR/||")"
# OPS-846: runbook-secrets/<host>.age are the per-host operator runbooks (plain age to the
# operator's SSH key, scripts/runbook-secrets.sh), not agenix files: never declared in the rules.
# An empty result is valid (grep -v then exits 1, which set -e/pipefail would turn into a silent exit).
disk_paths="$(echo "$disk_paths" | { grep -v '^runbook-secrets/' || true; } | sort -u)"

# Declared: anything in quoted form `"...age"` in secrets.nix.
# Strip nix line-comments first (`# …` to end of line) so commented-out
# declarations (TODO/staged-but-disabled) don't show up as false drift.
# Block comments (/* … */) aren't used in this file — bail loudly if they
# appear so we know to extend this stripper.
declarations_source="$(sed 's|#.*||' "$SECRETS_NIX")"
if grep -qF '/*' <<<"$declarations_source"; then
  echo "${RED}error:${RESET} secrets.nix uses block comments — audit script only handles line comments. Extend before trusting output." >&2
  exit 2
fi
# OPS-841: hybrid-only (post-quantum) files are declared in secrets-pq.nix,
# kept apart so `agenix --rekey` never tries them; the audit reads both.
if [[ -f "$SECRETS_DIR/secrets-pq.nix" ]]; then
  pq_source="$(sed 's|#.*||' "$SECRETS_DIR/secrets-pq.nix")"
  if grep -qF '/*' <<<"$pq_source"; then
    echo "${RED}error:${RESET} secrets-pq.nix uses block comments — audit script only handles line comments. Extend before trusting output." >&2
    exit 2
  fi
  declarations_source+=$'\n'"$pq_source"
fi
declared="$({ grep -oE '"[^"]+\.age"' <<<"$declarations_source" || true; } | tr -d '"' | sort -u)"

# Compute deltas
declared_missing="$(comm -23 \
  <(echo "$declared") \
  <(echo "$disk_paths"))"
disk_undeclared="$(comm -13 \
  <(echo "$declared") \
  <(echo "$disk_paths"))"

n_disk=$(echo "$disk_paths" | grep -c . || true)
n_decl=$(echo "$declared" | grep -c . || true)
n_dm=$(echo "$declared_missing" | grep -c . || true)
n_du=$(echo "$disk_undeclared" | grep -c . || true)
total_drift=$((n_dm + n_du))

# Output
if [[ "$MODE" == "json" ]]; then
  if ! command -v jq >/dev/null; then
    echo "${RED}error:${RESET} --json mode requires jq" >&2
    exit 2
  fi
  jq -n \
    --argjson n_disk "$n_disk" \
    --argjson n_decl "$n_decl" \
    --arg dm "$declared_missing" \
    --arg du "$disk_undeclared" \
    '{
          counts: { disk: $n_disk, declared: $n_decl, drift: (($dm|split("\n")|map(select(length>0))|length) + ($du|split("\n")|map(select(length>0))|length)) },
          declared_but_missing: ($dm|split("\n")|map(select(length>0))),
          on_disk_but_undeclared: ($du|split("\n")|map(select(length>0)))
        }'
  [[ $total_drift -eq 0 ]] && exit 0 || exit 1
fi

if [[ $total_drift -eq 0 ]]; then
  if [[ "$MODE" != "quiet" ]]; then
    echo "${GREEN}✓ secrets-audit: no drift${RESET} (${n_disk} on disk, ${n_decl} declared)"
  fi
  exit 0
fi

echo "${YELLOW}⚠ secrets-audit: drift detected${RESET} (${n_disk} on disk, ${n_decl} declared, ${total_drift} mismatches)"
echo ""

if [[ $n_dm -gt 0 ]]; then
  echo "${CYAN}Declared but missing on disk${RESET} ($n_dm):"
  echo "  ${YELLOW}probably:${RESET} planned secret not yet \`agenix -e\`'d, OR stale declaration after delete"
  printf '  - %s\n' "${declared_missing//$'\n'/$'\n  - '}"
  echo ""
fi

if [[ $n_du -gt 0 ]]; then
  echo "${CYAN}On disk but undeclared in secrets.nix${RESET} ($n_du):"
  echo "  ${YELLOW}implication:${RESET} orphan — unreachable by \`agenix --rekey\`, won't decrypt to any host"
  printf '  - %s\n' "${disk_undeclared//$'\n'/$'\n  - '}"
  echo ""
fi

exit 1
