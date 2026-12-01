#!/usr/bin/env bash
# OPS-778: offline wrapper, builder fixture and must-fail mutants.
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PYTHONDONTWRITEBYTECODE=1
runner_bin="$(mktemp -d)"
trap 'unlink "${runner_bin}/bash"; rmdir "${runner_bin}"' EXIT
ln -s "${BASH}" "${runner_bin}/bash"
export PATH="${runner_bin}:${PATH}"
python3 "${repo}/tests/test_agentd_codex.py"
