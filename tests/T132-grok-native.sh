#!/usr/bin/env bash
# OPS-796: pinned offline evaluation, install/check phases and must-fail mutants.
set -euo pipefail
# Phase fixtures execute GNU install -D and sha256sum, just like stdenv.
if ! install --version 2>/dev/null | grep 'GNU coreutils' >/dev/null; then
  echo 'T132 requires GNU coreutils first in PATH; run nix-shell -p bash python3 coreutils --run "bash tests/T132-grok-native.sh" (prefetch outside the offline test).' >&2
  exit 1
fi
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PYTHONDONTWRITEBYTECODE=1
# The Python test invokes constant "bash"; resolve it to this runner's interpreter.
runner_bin="$(mktemp -d)"
trap 'unlink "${runner_bin}/bash"; rmdir "${runner_bin}"' EXIT
ln -s "${BASH}" "${runner_bin}/bash"
export PATH="${runner_bin}:${PATH}"
python3 "${repo}/tests/test_grok_native.py"
