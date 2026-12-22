"""OPS-905: the evaluated Mac activations, run with real age keys in a scratch home."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
# T145-mac-pq-identity.sh puts bash >= 5 and age >= 1.3 first on PATH; commands are named, not configured.


def locked(name):
    """The exact source of a flake input, already in the store (CI prefetches it)."""
    lock = json.loads((REPO / "flake.lock").read_text())
    node = lock["nodes"][lock["nodes"][lock["root"]]["inputs"][name]]["locked"]  # our own input, not one of the same name further down
    path = subprocess.check_output(["nix-store", "--print-fixed-path", "--recursive", "sha256", node["narHash"], "source"], text=True).strip()
    assert Path(path).is_dir(), f"locked {name} not cached; prefetch outside this offline test"
    return path


NIXPKGS = locked("nixpkgs")
# A checkout of inspr-modules with nativeIdentityFiles can be tried before it is pinned.
PUBLIC = os.environ.get("T145_INSPR_MODULES") or locked("inspr-modules")


class MacIdentity(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="t145-"))
        self.addCleanup(self.clean)
        self.home, self.secrets, tools = self.root / "home", self.root / "secrets", self.root / "tools/bin"
        for path in (self.home / ".ssh", self.secrets / "agents/shared", self.secrets / "agents/host/mac", self.secrets / "aeon", tools):
            path.mkdir(parents=True)
        for name in ("age", "age-keygen"):
            (tools / name).symlink_to(shutil.which(name))
        for name in ("mkdir", "chmod", "ln", "mktemp", "mv", "rm", "rmdir", "grep", "find", "wc", "tr"):
            (tools / name).symlink_to(shutil.which(name))
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.home / ".ssh/id_ed25519")], check=True)
        self.ssh = (self.home / ".ssh/id_ed25519.pub").read_text().strip()
        self.identity = self.home / ".inspr/age/pq-identity.txt"
        self.recipient = self.home / ".inspr/age/pq-recipient.txt"
        self.rules(classic=["agents/shared/SHARED", "agents/host/mac/OWN", "agents/host/other/NOT_HERE", "aeon/worker"])
        for name in ("agents/shared/SHARED", "agents/host/mac/OWN", "aeon/worker"):
            self.seal(name, self.ssh, "classic")

    def clean(self):
        for path in [self.root, *self.root.rglob("*")]:
            if path.is_dir() and not path.is_symlink():
                path.chmod(0o700)
        shutil.rmtree(self.root)

    def rules(self, classic=(), hybrid=()):
        for file, names in (("secrets.nix", classic), ("secrets-pq.nix", hybrid)):
            (self.secrets / file).write_text("{\n" + "".join(f'  "{n}.age".publicKeys = [ ];\n' for n in names) + "}\n")

    def seal(self, name, recipient, value):
        subprocess.run(["age", "-r", recipient, "-o", str(self.secrets / f"{name}.age")], input=f"{name.split('/')[-1]}={value}\n".encode(), check=True)

    def evaluate(self, **more):
        args = {"nixpkgs": NIXPKGS, "publicSource": PUBLIC, "secretsDir": str(self.secrets), "home": str(self.home), "tools": str(self.root / "tools"), **more}
        expression = "import ./tests/mac-pq-identity-eval.nix (builtins.fromJSON " + json.dumps(json.dumps(args)) + ")"
        p = subprocess.run(["nix-instantiate", "--eval", "--strict", "--json", "--expr", expression], cwd=REPO, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr[-3000:])
        return json.loads(p.stdout)

    def run_steps(self, evaluated, *names, environment=None, tmutil=0):
        """Like Home Manager: one bash with errexit, the steps one after the other."""
        script = "\n".join(evaluated["activation"][n]["data"] for n in names)
        # A stand-in per call: two activations may run at once, and a file open for writing cannot be executed.
        fd, stand_in = tempfile.mkstemp(prefix="tmutil-", dir=self.root)
        with os.fdopen(fd, "w") as file:
            file.write(f'#!/bin/sh\necho "$@" >> {self.root}/tmutil.log\nexit {tmutil}\n')
        os.chmod(stand_in, 0o700)
        return subprocess.run(["bash", "-c", "set -eu -o pipefail\n" + script.replace("/usr/bin/tmutil", stand_in) + "\necho REACHED-THE-END"], capture_output=True, text=True,
                              env={"PATH": os.environ["PATH"], "HOME": str(self.home), **(environment or {})})

    def make_identity(self, evaluated):
        p = self.run_steps(evaluated, "homePqAgeIdentity")
        self.assertIn("REACHED-THE-END", p.stdout, p.stderr)
        return p

    def mode(self, path):
        return stat.S_IMODE(path.stat().st_mode)

    def test_order_and_required_files(self):
        self.rules(classic=["agents/shared/SHARED", "aeon/worker"], hybrid=["agents/host/mac/OWN", "agents/host/other/NOT_HERE", "server.age"])
        e = self.evaluate()
        step = e["activation"]["homePqAgeIdentity"]
        self.assertEqual(step["after"], ["writeBoundary"])
        self.assertEqual(sorted(step["before"]), ["materializeAeonConsumerKeys", "materializeAgentSecrets"])
        self.assertEqual(sorted(e["requireFiles"]), ["OWN", "SHARED"])
        self.assertEqual(e["consumerIdentities"], [str(self.identity)])
        self.assertEqual((e["supported"], e["failed"], e["agentIdentities"]), (True, [], [str(self.identity)]))

    def test_older_inspr_modules_fails_at_evaluation(self):
        """Without nativeIdentityFiles a hybrid agent file could not be opened at the switch."""
        old = self.root / "older"
        shutil.copytree(Path(PUBLIC) / "modules", old / "modules")
        module = old / "modules/home-manager/agent-secrets.nix"
        text = module.read_text()
        self.assertIn("nativeIdentityFiles", text)
        module.chmod(0o600)
        module.write_text(text.replace("nativeIdentityFiles", "notThereYet"))
        self.assertEqual(self.evaluate(publicSource=str(old))["failed"], [])
        self.rules(classic=["agents/shared/SHARED", "aeon/worker"], hybrid=["agents/host/mac/OWN", "agents/host/other/NOT_HERE"])
        e = self.evaluate(publicSource=str(old))
        self.assertEqual((e["supported"], len(e["failed"])), (False, 1))
        self.assertIn("agents/host/mac/OWN.age", e["failed"][0])
        self.assertNotIn("NOT_HERE", e["failed"][0])

    def test_identity_is_made_once(self):
        e = self.evaluate()
        self.assertIn("made a hybrid identity", self.make_identity(e).stdout)
        self.assertEqual((self.mode(self.identity), self.mode(self.recipient), self.mode(self.identity.parent)), (0o400, 0o444, 0o700))
        self.assertTrue(self.recipient.read_text().startswith("age1pq1"))
        first = self.identity.read_bytes()
        self.assertNotIn("made a hybrid", self.make_identity(e).stdout)
        self.assertEqual(self.identity.read_bytes(), first)
        self.assertIn(f"addexclusion {self.identity.parent}", (self.root / "tmutil.log").read_text())
        self.assertNotIn("tmutil", self.evaluate(darwin=False)["activation"]["homePqAgeIdentity"]["data"])

    def test_nothing_private_is_printed(self):
        p = self.make_identity(self.evaluate())
        self.assertNotIn("AGE-SECRET-KEY", p.stdout + p.stderr)

    def test_dry_run_makes_nothing(self):
        p = self.run_steps(self.evaluate(), "homePqAgeIdentity", environment={"DRY_RUN": "1"})
        self.assertIn("nothing is made", p.stdout)
        self.assertFalse(self.identity.parent.exists())

    def files(self):
        return sorted(p.name for p in self.identity.parent.iterdir())

    def test_broken_identity_is_left_as_it_is(self):
        """Its files are lost either way; what to do is the operator's decision (docs/SECRETS.md)."""
        e = self.evaluate()
        self.make_identity(e)
        public = self.recipient.read_bytes()
        for bad in (b"", b"not an identity\n"):
            self.identity.chmod(0o600)
            self.identity.write_bytes(bad)
            self.assertIn("it was left as it is", self.make_identity(e).stderr)
            self.assertEqual((self.identity.read_bytes(), self.recipient.read_bytes()), (bad, public))
            self.assertEqual(self.files(), ["pq-identity.txt", "pq-recipient.txt"])

    def test_lost_read_permission_is_repaired(self):
        e = self.evaluate()
        self.make_identity(e)
        first = self.identity.read_bytes()
        for mode in (0o000, 0o644):
            self.identity.chmod(mode)
            self.assertNotIn("WARNING", self.make_identity(e).stderr)
            self.assertEqual((self.mode(self.identity), self.identity.read_bytes()), (0o400, first))

    def test_two_first_activations_at_once(self):
        """Whoever publishes first wins; the other one uses that key and leaves nothing behind."""
        e = self.evaluate()
        keygen, real = self.root / "tools/bin/age-keygen", shutil.which("age-keygen")
        keygen.unlink()
        # Each -pq waits until the other activation has got that far too, so both find no identity.
        keygen.write_text(f'#!/bin/sh\nif [ "$1" = -pq ]; then echo x >> {self.root}/both; n=0\n'
                          f'while [ "$(wc -l < {self.root}/both)" -lt 2 ] && [ $n -lt 100 ]; do sleep 0.1; n=$((n+1)); done; fi\nexec {real} "$@"\n')
        keygen.chmod(0o755)
        with ThreadPoolExecutor(2) as pool:
            runs = list(pool.map(lambda _: self.make_identity(e), range(2)))
        self.assertEqual((self.root / "both").read_text(), "x\n" * 2)
        self.assertEqual(sum("made a hybrid identity" in p.stdout for p in runs), 1)
        self.assertEqual(sum("WARNING" in p.stderr for p in runs), 0)
        self.assertEqual(self.files(), ["pq-identity.txt", "pq-recipient.txt"])
        self.assertEqual(self.recipient.read_text(), subprocess.check_output([real, "-y", str(self.identity)], text=True))

    def keygen_failing(self, condition):
        """age-keygen that fails when the shell condition holds; $N counts the calls with -y."""
        keygen = self.root / "tools/bin/age-keygen"
        keygen.unlink()
        keygen.write_text(f'#!/bin/sh\nN=0\nif [ "$1" = -y ]; then echo x >> {self.root}/calls; N=$(wc -l < {self.root}/calls); fi\n'
                          f'if {condition}; then exit 1; fi\nexec {shutil.which("age-keygen")} "$@"\n')
        keygen.chmod(0o755)

    def test_failing_tool_never_moves_a_valid_identity(self):
        """age-keygen fails, on one call or on all; the key is fine."""
        e = self.evaluate()
        self.make_identity(e)
        first = self.identity.read_bytes()
        for condition in ('[ "$N" -eq 1 ]', '[ "$N" -eq 2 ]', '[ "$N" -eq 3 ]', '[ "$1" = -y ]', "true"):
            with self.subTest(condition):
                (self.root / "calls").write_text("")
                (self.root / "calls").unlink()
                self.keygen_failing(condition)
                self.make_identity(e)
                self.assertEqual(self.identity.read_bytes(), first)
                self.assertEqual(self.files(), ["pq-identity.txt", "pq-recipient.txt"])

    def test_no_new_key_without_the_time_machine_exclusion(self):
        """Pre-review 2.2: a new key would go into the next backup."""
        e = self.evaluate()
        p = self.run_steps(e, "homePqAgeIdentity", tmutil=1)
        self.assertIn("REACHED-THE-END", p.stdout, p.stderr)
        self.assertIn("could not leave", p.stderr)
        self.assertFalse(self.identity.exists())
        self.make_identity(e)
        first = self.identity.read_bytes()
        p = self.run_steps(e, "homePqAgeIdentity", tmutil=1)  # an existing key stays in use
        self.assertIn("could not leave", p.stderr)
        self.assertEqual(self.identity.read_bytes(), first)

    def test_failure_only_warns(self):
        e = self.evaluate()
        keygen = self.root / "tools/bin/age-keygen"
        keygen.unlink()
        keygen.write_text("#!/bin/sh\nexit 1\n")
        keygen.chmod(0o755)
        p = self.run_steps(e, "homePqAgeIdentity", "materializeAeonConsumerKeys", "materializeAgentSecrets")
        self.assertIn("REACHED-THE-END", p.stdout, p.stderr)
        self.assertIn("hybrid identity step failed", p.stderr)
        self.assertFalse(self.identity.exists())
        self.assertEqual((self.home / ".inspr/secrets/aeon/worker.key").read_text(), "worker=classic\n")
        self.assertEqual((self.home / ".inspr/secrets/agents/OWN.env").read_text(), "OWN=classic\n")

    def test_unusable_new_identity_is_not_published(self):
        """age-keygen that writes rubbish, or half a file before it fails (disk full)."""
        e = self.evaluate()
        keygen = self.root / "tools/bin/age-keygen"
        keygen.unlink()
        for status in (0, 1):
            keygen.write_text(f'#!/bin/sh\n[ "$1" = -pq ] && {{ echo rubbish > "$3"; exit {status}; }}\nexec {shutil.which("age-keygen")} "$@"\n')
            keygen.chmod(0o755)
            p = self.run_steps(e, "homePqAgeIdentity")
            self.assertIn("hybrid identity step failed", p.stderr)
            self.assertEqual(self.files(), [])

    def test_consumers_skip_a_malformed_identity(self):
        e = self.evaluate()
        self.identity.parent.mkdir(parents=True)
        self.identity.write_text("not an identity\n")
        p = self.run_steps(e, "materializeAeonConsumerKeys", "materializeAgentSecrets")
        self.assertIn("REACHED-THE-END", p.stdout, p.stderr)
        self.assertIn("aeon-consumer-keys: WARNING — not a usable age identity", p.stderr)
        self.assertEqual((self.home / ".inspr/secrets/aeon/worker.key").read_text(), "worker=classic\n")
        self.assertEqual((self.home / ".inspr/secrets/agents/OWN.env").read_text(), "OWN=classic\n")

    def test_both_identities_side_by_side(self):
        e = self.evaluate()
        steps = ("homePqAgeIdentity", "materializeAeonConsumerKeys", "materializeAgentSecrets")
        self.assertIn("REACHED-THE-END", self.run_steps(e, *steps).stdout)
        self.seal("aeon/worker", self.recipient.read_text().strip(), "hybrid")
        self.seal("agents/host/mac/OWN", self.recipient.read_text().strip(), "hybrid")
        p = self.run_steps(e, *steps)
        self.assertIn("REACHED-THE-END", p.stdout, p.stderr)
        self.assertEqual((self.home / ".inspr/secrets/aeon/worker.key").read_text(), "worker=hybrid\n")
        self.assertEqual((self.home / ".inspr/secrets/agents/SHARED.env").read_text(), "SHARED=classic\n")
        self.assertEqual((self.home / ".inspr/secrets/agents/OWN.env").read_text(), "OWN=hybrid\n")

    def test_unreadable_consumer_key_keeps_the_old_one(self):
        e = self.evaluate()
        self.run_steps(e, "homePqAgeIdentity", "materializeAeonConsumerKeys")
        foreign = subprocess.run(["age-keygen", "-pq"], capture_output=True, text=True, check=True).stdout
        other = subprocess.run(["age-keygen", "-y"], input=foreign, capture_output=True, text=True, check=True).stdout.strip()
        self.seal("aeon/worker", other, "foreign")
        p = self.run_steps(e, "materializeAeonConsumerKeys")
        self.assertNotIn("REACHED-THE-END", p.stdout)
        self.assertIn("cannot decrypt worker", p.stderr)
        self.assertEqual((self.home / ".inspr/secrets/aeon/worker.key").read_text(), "worker=classic\n")


if __name__ == "__main__":
    unittest.main()
