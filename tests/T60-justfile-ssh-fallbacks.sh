#!/usr/bin/env bash
# T60-justfile-ssh-fallbacks.sh
# Verifies that justfile remote routing cannot fall back to dead MagicDNS or
# a retired former-employer host, and that the retired OpenClaw tooling stays
# gone (OPS-860: OpenClaw/Merlin/Nimue retired 2026-12-05).
# Related PPM issues: NIX-342, OPS-860

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
JUSTFILE="$REPO_ROOT/justfile"
WORKSPACE="$REPO_ROOT/nixcfg+agents.code-workspace"

python3 - "$JUSTFILE" "$WORKSPACE" <<'PY'
import pathlib
import re
import sys

justfile = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
workspace = pathlib.Path(sys.argv[2]).read_text(encoding="utf-8")

dead_magicdns = sorted(set(re.findall(r"[A-Za-z0-9.-]+\.ts\.barta\.cm", justfile)))
if dead_magicdns:
    raise SystemExit(
        "justfile still contains dead MagicDNS routes: " + ", ".join(dead_magicdns)
    )

retired_markers = [
    marker
    for marker in ("msbp", "miniserver-bp", "10.17.1.40", "openclaw-percaival", "percy-")
    if marker in justfile.lower()
]
if retired_markers:
    raise SystemExit(
        "justfile still exposes retired miniserver-bp routing: " + ", ".join(retired_markers)
    )

# OPS-860: the OpenClaw recipes (oc-*, _oc-*, merlin/nimue-pull-workspace, group openclaw) are gone.
openclaw_recipes = re.findall(
    r"(?m)^(_?oc-[a-z-]+|merlin-[a-z-]+|nimue-[a-z-]+)\b[^\n]*:\s*$|^\[group\('openclaw'\)\]",
    justfile,
)
if openclaw_recipes or "openclaw" in justfile.lower():
    raise SystemExit("justfile still carries retired OpenClaw recipes (OPS-860)")

for marker in ("percy-workspace", "oc-workspace-"):
    if marker in workspace:
        raise SystemExit("the editor workspace still opens a retired agent repository: " + marker)

print("justfile_ssh_fallbacks=passed dead_magicdns=absent retired_msbp_route=absent openclaw_recipes=absent")
PY
