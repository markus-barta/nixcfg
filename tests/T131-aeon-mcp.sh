#!/usr/bin/env bash
# OPS-794: pinned offline evaluation, real activation, fake client writers.
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PYTHONDONTWRITEBYTECODE=1
# Resolve the activation's bash to the interpreter running this test.
runner_bin="$(mktemp -d)"
trap 'unlink "${runner_bin}/bash"; rmdir "${runner_bin}"' EXIT
ln -s "${BASH}" "${runner_bin}/bash"
export PATH="${runner_bin}:${PATH}"
python3 "${repo}/tests/test_aeon_mcp.py"
