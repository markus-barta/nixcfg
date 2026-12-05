#!/usr/bin/env bash
# T60-justfile-ssh-fallbacks.sh
# Verifies that justfile remote routing cannot fall back to dead MagicDNS or
# a retired former-employer host, and that the retired OpenClaw tooling stays
# gone (OPS-860: OpenClaw/Merlin/Nimue retired 2026-12-05).
# Related PPM issues: NIX-342, OPS-860

set -euo pipefail

command -v just >/dev/null || {
  echo "T60 needs just in PATH (CI: nix-shell -p bash python3 just)" >&2
  exit 2
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
JUSTFILE="$REPO_ROOT/justfile"
WORKSPACE="$REPO_ROOT/nixcfg+agents.code-workspace"

python3 - "$JUSTFILE" "$WORKSPACE" <<'PY'
import pathlib
import re
import sys
from pathlib import Path

justfile_path = pathlib.Path(sys.argv[1])
justfile = justfile_path.read_text(encoding="utf-8")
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

# OPS-860: the OpenClaw recipes (oc-*, _oc-*, merlin/nimue-*, group openclaw) are gone.
# The recipe list comes from `just --dump` itself, so every header form just accepts (quiet @,
# dependencies, parameters, private _, any identifier) is covered without a hand-written parser.
import json
import subprocess
import tempfile

RETIRED = re.compile(r"(?i)^_?(oc|merlin|nimue)[-_]")


def openclaw_recipes(path):
    out = subprocess.run(
        ["just", "--justfile", str(path), "--dump", "--dump-format", "json"],
        capture_output=True, text=True, check=True,
    ).stdout
    recipes = json.loads(out)["recipes"]
    return sorted(
        name for name, recipe in recipes.items()
        if RETIRED.match(name) or "openclaw" in json.dumps(recipe).lower()
    )


with tempfile.TemporaryDirectory() as scratch:
    for body, expected in (
        ("@oc-rebuild:\n    echo retired\n", True),
        ("oc-rebuild_helper: dep\n    echo x\ndep:\n    echo y\n", True),
        ("oc_rebuild host='':\n    echo x\n", True),
        ("[group('openclaw')]\nquiet:\n    echo x\n", True),
        ("Nimue-Pull:\n    echo x\n", True),
        ("ocr-scan:\n    echo x\noccupancy-report:\n    echo y\n", False),
        ("other-recipe:\n    echo oc-free\n", False),
    ):
        fixture = Path(scratch) / "justfile"
        fixture.write_text(body, encoding="utf-8")
        if bool(openclaw_recipes(fixture)) != expected:
            raise SystemExit("T60 self-check failed for fixture " + repr(body))

found = openclaw_recipes(justfile_path)
if found or "openclaw" in justfile.lower():
    raise SystemExit("justfile still carries retired OpenClaw recipes (OPS-860): " + ", ".join(found))

for marker in ("percy-workspace", "oc-workspace-"):
    if marker in workspace:
        raise SystemExit("the editor workspace still opens a retired agent repository: " + marker)

print("justfile_ssh_fallbacks=passed dead_magicdns=absent retired_msbp_route=absent openclaw_recipes=absent")
PY
