#!/usr/bin/env bash
# OPS-1137: the Grok review wrapper sends the brief and a clean export, or nothing.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
python3 -B tests/test_grok_gate.py
