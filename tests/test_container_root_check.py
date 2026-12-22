"""OPS-430: the check that tells which containers still trust a withdrawn certificate."""
import base64
import contextlib
import errno
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import re
import shutil
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/container-root-check.py"
spec = importlib.util.spec_from_file_location("container_root_check", SCRIPT)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def pem(der, width=64, end="\n"):
    text = base64.b64encode(der).decode()
    return end.join(["-----BEGIN CERTIFICATE-----", *re.findall(f".{{1,{width}}}", text), "-----END CERTIFICATE-----", ""]).encode()


BAD = pem(check.DER)
GOOD = pem(bytes(range(256)) * 2)
SITE = "/usr/lib/python3.12/site-packages"


class ContainerRootCheck(unittest.TestCase):
    def setUp(self):
        self.top = tempfile.mkdtemp(prefix="t146-")
        self.addCleanup(self.clean)

    def clean(self):
        for folder, folders, _ in os.walk(self.top):
            for name in folders:
                if not os.path.islink(os.path.join(folder, name)):
                    os.chmod(os.path.join(folder, name), 0o700)
        shutil.rmtree(self.top)

    def put(self, path, data):
        real = Path(self.top + path)
        real.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, str):
            real.symlink_to(data)
        else:
            real.write_bytes(data)
        return real

    def line(self, mounts=(), named=(), running=()):
        """The verdict on the folder, with check() itself; only docker, /proc and chroot are replaced."""
        def inside(_, paths):
            scan = check.Scan(self.top, mounts)
            scan.walk()
            for path in paths:
                scan.named(path)
            return scan.result()

        found = [("1", [], {"SSL_CERT_FILE": path}) for path in named] + [("1", *entry) for entry in running] or [("1", [], {})]
        with patch.object(check, "processes", return_value=found), patch.object(check, "inside", inside), patch.object(
            check, "programs", side_effect=lambda entries: self.compiled([(self.program, a, v) for _, a, v in entries])
        ):
            return check.check("c")

    program = "/nonexistent"
    compiled = staticmethod(check.programs)

    def test_it_looks_for_the_named_certificate(self):
        self.assertIn(f"# {hashlib.sha256(check.DER).hexdigest()}\n", SCRIPT.read_text())
        self.assertEqual((len(check.KEY), check.KEY[0]), (97, 4))

    def test_every_way_it_is_written(self):
        ways = {
            "bundle": GOOD + BAD + GOOD, "wide": pem(check.DER, 76), "windows": pem(check.DER, 64, "\r\n"), "spaces": pem(check.DER, 64, "  \n"),
            "one line": pem(check.DER, 9999), "key store": b"\0key store" + check.DER + b"more", "name and key only": b"rust" + check.KEY + b"\0",
        }
        for name, data in ways.items():
            with self.subTest(name):
                self.assertTrue(check.holds(data))
        for data in (b"", GOOD, check.DER[:200], b"emSign ECC Root CA - G3"):
            self.assertFalse(check.holds(data))

    def test_places_that_programs_read(self):
        for path in (
            "/etc/ssl/certs/ca-certificates.crt", "/etc/ssl/certs/14bc7599.0", "/etc/ssl/certs/no-usual-name", "/etc/ssl/cert.pem", "/etc/ssl1.1/cert.pem",
            "/etc/pki/tls/certs/ca-bundle.crt", "/etc/pki/tls/certs/old-root", "/usr/lib/ssl/cert.pem", f"{SITE}/certifi/cacert.pem",
            f"{SITE}/grpc/_cython/_credentials/roots.pem", "/opt/java/lib/security/cacerts", "/app/my-ca-bundle.txt",
        ):
            with self.subTest(path):
                self.put("/etc/ssl/certs/good.pem", GOOD)
                self.assertEqual(self.line(), (0, "c ok"))
                self.put(path, BAD)
                self.assertEqual(self.line(), (1, f"c TRUSTS: {path}"))
                self.clean()
                os.mkdir(self.top)

    def test_a_bundle_source_counts_only_through_a_link(self):
        source = "/usr/share/ca-certificates/mozilla/emSign_ECC_Root_CA_-_G3.crt"
        self.put(source, BAD)
        self.put("/etc/ssl/certs/good.pem", GOOD)
        self.assertEqual(self.line(), (0, "c ok (only among the sources of its bundles)"))
        self.put("/etc/ssl/certs/bad.pem", "../../.." + source)
        self.assertEqual(self.line(), (1, "c TRUSTS: /etc/ssl/certs/bad.pem"))

    def test_nothing_there(self):
        self.put("/etc/hostname", b"c\n")
        self.put("/etc/ssl/cert.pem", "nowhere")
        self.assertEqual(self.line(), (0, "c ok (no root certificates found)"))

    @unittest.skipIf(os.geteuid() == 0, "root can read everything")
    def test_what_cannot_be_read_is_never_ok(self):
        self.put("/etc/ssl/certs/good.pem", GOOD)
        self.put("/etc/ssl/certs/closed.pem", BAD).chmod(0)
        self.assertEqual(self.line(), (2, "c UNKNOWN (could not read /etc/ssl/certs/closed.pem (Permission denied))"))
        self.put("/etc/ssl/cert.pem", BAD)  # a find wins over what could not be read, which is named all the same
        self.assertEqual(self.line(), (1, "c TRUSTS: /etc/ssl/cert.pem (could not read /etc/ssl/certs/closed.pem (Permission denied))"))

    @unittest.skipIf(os.geteuid() == 0, "root can read everything")
    def test_a_closed_folder_is_never_ok(self):
        self.put(f"{SITE}/certifi/cacert.pem", BAD).parent.chmod(0)
        self.assertEqual(self.line()[0], 2)

    def test_too_large_is_never_ok(self):
        self.put("/etc/ssl/certs/huge.pem", GOOD)
        with patch.object(check, "LARGEST", 10):
            self.assertEqual(self.line()[0], 2)

    def test_pip_alone_has_its_own_word(self):
        pip = f"{SITE}/pip/_vendor/certifi/cacert.pem"
        self.put(pip, BAD)
        self.assertEqual(self.line(), (1, f"c PIP: {pip}"))
        self.put(f"{SITE}/certifi/cacert.pem", BAD)
        self.assertEqual(self.line(), (1, f"c TRUSTS: {SITE}/certifi/cacert.pem, {pip}"))

    def test_mounted_folders(self):
        self.put("/etc/ssl/certs/good.pem", GOOD)
        self.put("/config/deps/certifi/cacert.pem", BAD)
        for name in "abcdef":
            self.put(f"/backup/{name}/ca-bundle.crt", BAD)
        self.put("/backup/a/deeper/ca-bundle.crt", BAD)
        self.put("/other/root/etc/ssl/certs/bad.pem", BAD)
        mounts = [("/", "overlay"), ("/config", "ext4"), ("/backup", "zfs"), ("/backup/a/deeper", "zfs"), ("/other/root", "overlay"), ("/proc", "proc")]
        with patch.object(check, "MOST_ENTRIES", 5):
            self.assertEqual(self.line(mounts), (1, "c TRUSTS: /config/deps/certifi/cacert.pem (not searched: /backup, /other/root)"))
            # The certificate folder itself is searched, however large it is.
            self.assertEqual(self.line([*mounts[:1], ("/backup", "zfs"), ("/other/root", "overlay"), ("/config", "ext4")])[0], 1)
            for number in range(9):
                self.put(f"/etc/ssl/certs/{number}.pem", GOOD)
            self.put("/etc/ssl/certs/bad.pem", BAD)
            self.assertIn("/etc/ssl/certs/bad.pem", self.line([*mounts, ("/etc/ssl/certs", "ext4")])[1])

    def test_a_file_that_a_variable_names(self):
        self.put("/etc/ssl/certs/good.pem", GOOD)
        self.put("/srv/extra", BAD)
        self.put("/srv/folder/also-extra", BAD)
        self.assertEqual(self.line(), (0, "c ok"))
        self.assertEqual(self.line(named=["/srv/extra"]), (1, "c TRUSTS: /srv/extra"))
        self.assertEqual(self.line(named=["/srv/folder"]), (1, "c TRUSTS: /srv/folder/also-extra"))
        self.assertEqual(self.line(named=["/srv/missing"]), (0, "c ok"))

    def test_lists_compiled_into_programs(self):
        self.put("/etc/ssl/certs/good.pem", GOOD)
        self.program = str(self.put("/usr/bin/node", b"\x7fELF" + BAD + b"\0"))
        trusts = (1, "c TRUSTS: the program node")
        self.assertEqual(self.line(), trusts)
        self.assertEqual(self.line(running=[([], {"NODE_OPTIONS": "--use-openssl-ca"})]), (0, "c ok"))
        self.assertEqual(self.line(running=[(["node", "--use-openssl-ca"], {})]), (0, "c ok"))
        # An extra file is read next to the folder.
        self.put("/srv/extra", BAD)
        self.assertEqual(self.line(running=[([], {"NODE_OPTIONS": "--use-openssl-ca", "NODE_EXTRA_CA_CERTS": "/srv/extra"})]), (1, "c TRUSTS: /srv/extra"))
        self.program = str(self.put("/usr/bin/caddy", b"\x7fELF" + check.GO + check.DER))
        self.assertEqual(self.line(), (0, "c ok"))
        self.assertEqual(self.line(running=[([], {"GODEBUG": "x509usefallbackroots=1"})])[0], 1)
        shutil.rmtree(self.top + "/etc")  # without a bundle Go takes its own list
        self.assertEqual(self.line(), (1, "c TRUSTS: the program caddy"))

    def test_docker_or_the_scan_fails(self):
        with patch.object(check, "processes", side_effect=check.subprocess.CalledProcessError(1, "docker")):
            self.assertEqual(check.check("c")[0], 2)
        with patch.object(check, "processes", return_value=[]):
            self.assertEqual(check.check("c")[0], 2)
        with patch.object(check, "processes", return_value=[("1", [], {})]), patch.object(check, "inside", side_effect=OSError(errno.EIO, "failed")):
            self.assertEqual(check.check("c")[0], 2)
        # The child itself: no such root, so it must not come back as "nothing found".
        with patch.object(check, "mounts", return_value=[]), patch("os.chroot", side_effect=PermissionError(1, "no")), patch("os.write"):
            with self.assertRaises(OSError):
                check.inside("1", [])

    def test_exit_status(self):
        for codes, status in (((0, 0), 0), ((0, 2), 2), ((2, 1, 0), 1)):
            with patch("os.geteuid", return_value=0), patch("os.nice"), patch.object(check, "check", side_effect=[(c, "line") for c in codes]):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(check.main([str(n) for n in range(len(codes))]), status)


if __name__ == "__main__":
    unittest.main()
