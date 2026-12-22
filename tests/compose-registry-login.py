#!/usr/bin/env python3
"""OPS-789: run the updater's generated login step for two registries with a stub docker.

Called by T37 with the evaluated csb1 contract on stdin.
"""

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

UNREACHABLE = 'Error response from daemon: Get "https://first.example/v2/": context deadline exceeded'
DENIED = 'Error response from daemon: Get "https://first.example/v2/": denied: denied'

attempt = Path(__file__).resolve().parents[1] / "modules/shared/compose-stack/registry-attempt.sh"
script = json.load(sys.stdin)["twoLogins"]

# first login: (error, status), second login: (error, status), expected status, expected marker
CASES = {
    "both work": ((None, 0), (None, 0), 0, False),
    "first denied, second works": ((DENIED, 7), (None, 0), 7, False),
    "first works, second denied": ((None, 0), (DENIED, 7), 7, False),
    "first unreachable, second works": ((UNREACHABLE, 1), (None, 0), 0, True),
    "first unreachable, second denied": ((UNREACHABLE, 1), (DENIED, 7), 7, True),
    "first denied with status 75": ((DENIED, 75), (None, 0), 1, False),
}
for name, (first, second, status, marker) in CASES.items():
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        (work / "password").write_text("fixture\n")
        for registry, (error, code) in (("first.example", first), ("second.example", second)):
            (work / registry).write_text(f"{error or 'Login Succeeded'}\n{code}\n")
        (work / "docker").write_text(
            f'read -r password; [ "$password" = fixture ] || exit 99\n'
            f'{{ read -r text; read -r code; }} <"{work}/$2"; echo "$text" >&2; exit "$code"\n')
        text = script
        for pattern, replacement in (
            (r"/nix/store/\S+/bin/registry-attempt", f"bash {attempt}"),
            (r"/nix/store/\S+/bin/docker", f"bash {work}/docker"),
            (r"/run/compose-csb1-update-docker-auth", str(work)),
            (r"/ops789-password", str(work / "password")),
        ):
            text, count = re.subn(pattern, replacement, text)
            assert count >= 2, f"generated login step changed: {pattern}"
        result = subprocess.run(["bash", "-c", "set -e\n" + text], capture_output=True, text=True)
        assert (result.returncode, (work / "registry-unreachable").exists()) == (status, marker), (
            f"{name}: status {result.returncode}, wanted {status}\n{result.stderr}")
print("OPS-789 generated registry login step OK")
