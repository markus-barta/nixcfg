"""OPS-796: offline package contract, phase execution and host/guard isolation."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
SHA256 = "d53b6e543e482716236748914331db50145c696ac7af91f1ebdedcf5654cfecb"
SHA512 = "sha512-/7FLmHU1VX+sdBGBAqDZbOqqu+3iithK9Kky3/IJBaqvxgnaeUbGFCz8f5uG6OkkoKyBZuKbwgId2iI6/e/Prw=="
OUTPUT_HASH = "sha256-c8bkKvmoxdvVzJyok1GD2BAP2WvdW+ToXe2jkHLytc4="
DEST = "libexec/grok-native-agentd/node_modules/@xai-official/grok/bin/grok-native"


def evaluate(root=REPO):
    lock = json.loads((REPO / "flake.lock").read_text())
    cached = subprocess.check_output([
        "nix-store", "--print-fixed-path", "--recursive", "sha256",
        lock["nodes"]["nixpkgs"]["locked"]["narHash"], "source",
    ], text=True).strip()
    assert Path(cached).is_dir(), "locked nixpkgs not cached; prefetch outside this offline test"
    args = {"nixpkgs": cached, "root": str(root),
            "homes": sorted(str(p.relative_to(root)) for p in (root / "hosts").rglob("home*.nix"))}
    expression = "import ./tests/grok-native-eval.nix (builtins.fromJSON " + json.dumps(json.dumps(args)) + ")"
    result = subprocess.run(["nix-instantiate", "--store", "dummy://", "--eval", "--strict", "--json", "--expr", expression],
                            cwd=REPO, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def contract(cfg, root=REPO):
    assert cfg["pname"] == "grok-native-agentd"
    assert cfg["name"] == "grok-native-agentd-1.0.30"
    assert cfg["version"] == "1.0.30"
    assert cfg["outputHashMode"] == "recursive"
    assert cfg["outputHash"] == OUTPUT_HASH, "fixed output hash missing or changed"
    assert cfg["packageDrv"] != cfg["changedStdenvDrv"]
    assert cfg["outputPath"] == cfg["changedStdenvOutputPath"]
    assert cfg["url"] == "https://registry.npmjs.org/@xai-official/grok-darwin-arm64/-/grok-darwin-arm64-1.0.30.tgz"
    assert cfg["hash"] == SHA512
    assert cfg["doCheck"] and SHA256 in cfg["checkPhase"]
    assert cfg["sourceRoot"] == "package"
    assert cfg["nativeBuildInputs"] == ["brotli"]
    assert "brotli -d bin/grok.br -o bin/grok-native" in cfg["buildPhase"]
    assert all(cfg[key] for key in ("dontFixup", "dontStrip", "dontPatchShebangs"))
    assert cfg["meta"] == {"platforms": ["aarch64-darwin"], "mainProgram": "grok-native", "license": "Apache-2.0"}
    assert cfg["homeCount"] == 1
    assert {source: count for source, count in cfg["homeCounts"].items() if count} == {
        "hosts/mbp2607/home.nix": 1,
    }
    assert cfg["packageDrv"] not in cfg["guardReferences"]
    assert "grok-native" not in cfg["guardText"]
    assert cfg["shadowUnchanged"]
    assert any(p.endswith("-inspr-agent-guard-shadow-bin.drv") for p in cfg["shadowReferences"])
    # Exhaustive source boundary: shared modules and every other host must not
    # install or mention the new package, including hosts without home.nix.
    for base in (root / "hosts", root / "modules"):
        for path in base.rglob("*.nix"):
            if path != root / "hosts/mbp2607/home.nix":
                assert "grok-native-agentd" not in path.read_text(), str(path.relative_to(root))
    flake = (root / "flake.nix").read_text()
    assert "grok-native-agentd = final.callPackage ./pkgs/grok-native-agentd { };" in flake
    darwin_packages = flake.split("packages.aarch64-darwin =", 1)[1]
    assert "grok-native-agentd = pkgsDarwin.callPackage ./pkgs/grok-native-agentd { };" in darwin_packages


class GrokNativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = evaluate()

    def phase(self, text, work, out):
        return subprocess.run(["bash", "-euc", "runHook() { :; }\n" + text], cwd=work,
                              env={**os.environ, "out": str(out)},
                              capture_output=True, text=True)

    def test_contract(self):
        contract(self.cfg)

    def test_mutant_missing_output_hash(self):
        with tempfile.TemporaryDirectory(prefix="ops796-fixed-output-mutant-") as tmp:
            root = Path(tmp)
            package = root / "pkgs/grok-native-agentd/default.nix"
            package.parent.mkdir(parents=True)
            original = (REPO / "pkgs/grok-native-agentd/default.nix").read_text()
            line = f'  outputHash = "{OUTPUT_HASH}";\n'
            self.assertIn(line, original)
            package.write_text(original.replace(line, "", 1))
            for name in ("hosts", "modules", "lib", "tests", "flake.nix"):
                (root / name).symlink_to(REPO / name)
            # callPackage also evaluates the existing Cursor package.
            (root / "pkgs/cursor-agent").symlink_to(REPO / "pkgs/cursor-agent")
            mutant = evaluate(root)
            with self.assertRaisesRegex(AssertionError, "fixed output hash missing or changed"):
                contract(mutant, root)

    def assert_digest_check(self, phase):
        with tempfile.TemporaryDirectory(prefix="ops796-check-") as tmp:
            work = Path(tmp)
            (work / "bin").mkdir()
            payload = b"offline harmless binary fixture\n"
            (work / "bin/grok-native").write_bytes(payload)
            assert self.phase(phase, work, work / "out").returncode != 0, "wrong hash accepted"
            fixture_phase = phase.replace(SHA256, hashlib.sha256(payload).hexdigest())
            result = self.phase(fixture_phase, work, work / "out")
            self.assertEqual(result.returncode, 0, result.stderr)
            (work / "bin/grok-native").write_bytes(payload + b"corruption")
            self.assertNotEqual(self.phase(fixture_phase, work, work / "out").returncode, 0)

    def test_check_rejects_wrong_binary_and_checks_fixture_digest(self):
        self.assert_digest_check(self.cfg["checkPhase"])

    def assert_layout(self, phase):
        with tempfile.TemporaryDirectory(prefix="ops796-install-") as tmp:
            work = Path(tmp)
            (work / "bin").mkdir()
            payload = b"offline harmless binary fixture\n"
            (work / "bin/grok-native").write_bytes(payload)
            out = work / "out"
            result = self.phase(phase, work, out)
            assert result.returncode == 0, result.stderr
            target = out / DEST
            assert not (out / "node_modules").exists(), "top-level node_modules leaks into profile"
            assert target.is_file(), "agentd physical discovery path missing"
            assert target.read_bytes() == payload
            assert stat.S_IMODE(target.stat().st_mode) == 0o555
            link = out / "bin/grok-native"
            assert link.is_symlink() and not os.path.isabs(os.readlink(link))
            assert os.readlink(link) == "../" + DEST
            assert link.resolve() == target.resolve()
            assert [p.name for p in (out / "bin").iterdir()] == ["grok-native"]

    def test_install_phase(self):
        self.assert_layout(self.cfg["installPhase"])

    def test_mutant_wrong_hash_accepted(self):
        # Retaining the expected hash as inert output must not fool the probe.
        with self.assertRaisesRegex(AssertionError, "wrong hash accepted"):
            self.assert_digest_check("echo " + SHA256)

    def test_mutant_wrong_install_path(self):
        with self.assertRaisesRegex(AssertionError, "^top-level node_modules leaks into profile$"):
            self.assert_layout(self.cfg["installPhase"].replace("libexec/grok-native-agentd/node_modules", "node_modules"))

    def test_mutant_other_host(self):
        # Run the same exhaustive host boundary against an isolated mutant.
        with tempfile.TemporaryDirectory(prefix="ops796-mutant-") as tmp:
            root = Path(tmp)
            source = root / "hosts/mbp2606/home.nix"
            source.parent.mkdir(parents=True)
            text = (REPO / "hosts/mbp2606/home.nix").read_text()
            assert "home.packages =" in text
            source.write_text(text.replace("home.packages =", "home.packages = [ pkgs.grok-native-agentd ] ++", 1))
            with self.assertRaisesRegex(AssertionError, "hosts/mbp2606/home.nix"):
                contract(self.cfg, root)


if __name__ == "__main__":
    unittest.main(verbosity=2)
