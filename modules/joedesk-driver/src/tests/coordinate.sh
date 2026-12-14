#!/usr/bin/env bash
# Synthetic next releases on the historical r59 tree. No remote, host or branch writes.
set -euo pipefail
# shellcheck source=../lib/common.sh
source "$(dirname "$0")/../lib/common.sh"
tempdir
seed=$(git -C "$JOE" rev-parse --verify 'c239d26f^{commit}')
worktree "$JOE" "$seed"
check npm ci --prefix test --ignore-scripts --no-audit --no-fund --prefer-offline
# Exercise repeated generation, a midnight rollover, and quoted PR titles.
for i in 1 2; do
  jq -nc --arg version "$(jq -r .version release.json)" --arg at "2026-12-1$((i + 3))T23:59:58Z" \
    '{version:$version,at:$at}' >"$scratch/evidence"
  jq -nc --arg sha "$seed" --arg title "Fixture $i with \"quotes\", a user's draft, \$& and [brackets]" \
    '{number:999,title:$title,headRefOid:$sha}' >"$scratch/changes"
  node "$BIN/lib/coordinate.mjs" "$scratch" "$seed" 999 "2026-12-1$((i + 4))T00:00:00Z" "$scratch/evidence"
  reseal
  check npm run check
  check node --check scripts/browser-p6.mjs
  check env TZ=UTC node --test '--test-name-pattern=^release [0-9]+|^preview sections:' test/release.mjs test/preview-capture.mjs
  git diff --check
done
echo 'Two synthetic coordinate generations passed.'
