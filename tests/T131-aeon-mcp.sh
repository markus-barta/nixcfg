#!/usr/bin/env bash
# OPS-794: pinned offline evaluation, real activation, fake client writers.
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PYTHONDONTWRITEBYTECODE=1
python3 "${repo}/tests/test_aeon_mcp.py"
