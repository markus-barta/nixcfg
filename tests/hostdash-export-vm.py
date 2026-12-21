# Test script of tests/hostdash-export-vm.nix (NIX-613).
import json

DIRECTORY = "/var/lib/hostdash-pharos"
# As lib/hostdash-pharos.nix mounts it for the beacon, which runs as 1000:1000.
BEACON = (
    "docker run --rm --network none --read-only --user 1000:1000 -v /nix/store:/nix/store:ro "
    f"-v /run/current-system/sw/bin:/bin:ro -v {DIRECTORY}:/hostdash:ro empty /bin/cat /hostdash/services.json"
)


def switch(name=""):
    path = f"specialisation/{name}/" if name else ""
    return machine.execute(f"/run/booted-system/{path}bin/switch-to-configuration test >&2", timeout=300)[0]


def never_activated():
    """Back to a host without exporter and without the directory a former case left."""
    machine.succeed("systemctl reset-failed")  # a unit that failed earlier fails every later switch
    assert switch() == 0
    machine.execute(f"mv {DIRECTORY} $(mktemp -d /root/case.XXXX)")
    machine.succeed(f"test ! -e {DIRECTORY}")


def failures():
    return machine.execute("journalctl -q -o cat -u hostdash-export.service | grep -c 'status=226/NAMESPACE'")[1].strip()


def refresh():
    machine.succeed("systemctl start hostdash-status.service", "systemctl start hostdash-export.service")


def stat(path=DIRECTORY):
    return machine.succeed(f"stat -c '%U:%G %a %i' {path}").strip()


def exports():
    owner, mode, _ = stat().split()
    assert (owner, mode) == ("hostdash-export:hostdash-export", "755"), stat()
    services = json.loads(machine.succeed(BEACON))
    assert (services["schema"], services["host"]) == ("inspr.hostdash.services.v1", "lab"), services
    assert failures() == before_fix, failures()


machine.wait_for_unit("multi-user.target")
machine.wait_for_unit("docker.service")
machine.succeed("tar c --files-from /dev/null | docker import - empty")

with subtest("a host without exporter has no unit, user or directory"):
    machine.succeed("systemctl start hostdash-status.service", "test -s /var/lib/hostdash-status/status.json")
    machine.fail("systemctl cat hostdash-export.service")
    machine.fail("id hostdash-export")
    machine.fail(f"test -e {DIRECTORY}")

with subtest("unit types and job results from the real systemctl (OPS-772)"):
    machine.succeed("systemctl start systemd-tmpfiles-clean.service", "systemctl start hostdash-status.service")
    status = json.loads(machine.succeed("cat /var/lib/hostdash-status/status.json"))
    assert status["units"]["docker.service"]["type"] == "notify", status
    finished = status["units"]["systemd-tmpfiles-clean.service"]
    assert (finished["type"], finished["active"]) == ("oneshot", "inactive"), status
    job = status["jobs"].pop("systemd-tmpfiles-clean.service")
    assert job["ok"] is True and 0 <= status["generated"] - job["last"] < 300, status
    assert status["jobs"] == {}, status

with subtest("without the fix a start before tmpfiles fails as on 2026-12-16"):
    switch("early-before-fix")  # reports the failed unit
    assert machine.succeed("cat /run/first-start").split() == ["absent", "226"]
    before_fix = failures()  # none may be added from here on
    assert before_fix != "0"

with subtest("the first start before tmpfiles succeeds"):
    never_activated()
    assert switch("early") == 0
    assert machine.succeed("cat /run/first-start").split() == ["absent", "0"]
    exports()

with subtest("tmpfiles first, then the first start"):
    never_activated()
    assert switch("enabled") == 0
    before = stat()
    machine.fail(f"test -e {DIRECTORY}/services.json")
    refresh()
    exports()
    assert stat() == before, (before, stat())

with subtest("another activation and more runs leave a live directory alone"):
    machine.succeed(f"install -m 600 /dev/null {DIRECTORY}/foreign")
    foreign = stat(f"{DIRECTORY}/foreign")
    assert foreign.startswith("root:root 600 "), foreign
    assert switch("enabled") == 0
    refresh()
    exports()
    assert (stat(), stat(f"{DIRECTORY}/foreign")) == (before, foreign)
