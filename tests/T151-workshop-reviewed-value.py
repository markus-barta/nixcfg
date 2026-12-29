#!/usr/bin/env python3
"""NIX-615: the workshop's two services in the csb1 spec are exactly the reviewed ones.

This compares one value and nothing else: every field of `workshop` and `workshop-auth` as the spec evaluates them (the label
ops.auth-config-sha256 brings docker/workshop/auth.yaml in). Free is only the tag of the app's own image. After a change:
review it, then pin the value that this test prints. It says nothing about the routes of other services; those are compared
in the running Traefik before and after a switch. Offline; no secret is read.
"""

import copy
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

SPEC = Path(__file__).resolve().parents[1] / "hosts/csb1/docker/compose-spec.nix"
REVIEWED = "5847a1c36c2dd4189416a522fb952536f77e6e2442d67185ac5b004457acc0f6"


def load() -> list[dict]:
    expression = f"let s = (import (builtins.toPath {json.dumps(str(SPEC))})).services; in [ s.workshop s.workshop-auth ]"
    command = ["nix-instantiate", "--eval", "--strict", "--json", "--expr", expression]
    return json.loads(subprocess.run(command, capture_output=True, text=True, check=True, timeout=60).stdout)


def value(services: list[dict]) -> str:
    app, auth = dict(services[0]), services[1]
    image = app.pop("image")
    if not re.fullmatch(r"workshop:[0-9]{4}-[0-9]{2}-[0-9]{2}\.[0-9]+", image):
        return f"no value, the image is {image!r}"
    return hashlib.sha256(json.dumps([app, auth], sort_keys=True).encode()).hexdigest()


def main() -> int:
    services = load()
    found = value(services)
    if found != REVIEWED:
        print(f"T151: FAIL the workshop or its proxy changed: review it, then pin {found}", file=sys.stderr)
        return 1
    # The test itself: another tag passes; a changed, a missing and an added field in either service do not.
    newer = copy.deepcopy(services)
    newer[0]["image"] = "workshop:2099-01-01.1"
    assert value(newer) == REVIEWED
    tried = 0
    for place, service in enumerate(services):
        for field in [*service, "ports"]:
            for change in ("other", None):
                candidate = copy.deepcopy(services)
                if change is None:
                    candidate[place].pop(field, None)
                else:
                    candidate[place][field] = change
                if candidate != services and (field, place, change) != ("image", 0, None):
                    tried += 1
                    assert value(candidate) != REVIEWED, (place, field)
    print(f"T151: PASS, {tried} changed values refused")
    return 0


if __name__ == "__main__":
    sys.exit(main())
