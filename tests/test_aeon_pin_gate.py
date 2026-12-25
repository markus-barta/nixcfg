"""Real git-diff fixtures and fail-closed provenance checks for NIX-591."""

import contextlib
import hashlib
import http.client
import importlib.util
import io
import json
import os
import re
import sys
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("aeon_pin_gate", ROOT / "scripts/aeon-pin-gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
OLD = "260929232203.0.0"
NEW = "260930075300.0.0"
OLD_DIGEST = "sha256:" + "a" * 64
NEW_DIGEST = "sha256:" + "b" * 64
PIN = {"image": "aeon", "tag": NEW, "version": NEW, "digest": NEW_DIGEST}
CLI_PIN = {**PIN, "tag": NEW + "-cli"}
PRIVATE_PIN = {**CLI_PIN, "image": "aeon-server"}
TAG_SHA = "c" * 40
MAIN_SHA = "d" * 40
T125_MODES = [*(f"transactions-{n}" for n in range(1, 5)), "mutants", "coverage"]
T125_JOBS = {"pharos-hausnetz-cd-" + mode for mode in T125_MODES}


def compose(version=OLD, digest=OLD_DIGEST, service="aeon", image="aeon"):
    return (
        "{\n  # release header\n" + "  # context\n" * 8 + "  services = {\n"
        f"    {service} = {{\n"
        f'      image = "ghcr.io/inspr-at/{image}:{version}@{digest}"; # release\n'
        '      restart = "unless-stopped";\n'
        "    };\n  };\n"
        '  networks = {\n    aeon = {\n      driver = "bridge";\n    };\n  };\n}\n'
    )


HOST = """{ config, ... }:
let
  # image = "only a comment";
  hostdashPharos = import ../../lib/hostdash-pharos.nix {
    host = "csb1";
    baseSpec = import ./docker/compose-spec.nix;
    selected = [ "csb1" ];
  };
  pill = "${config.x."image name"} aeon"; /* aeon.image = "x"; */
in
{
  nixcfg.composeStack = {
    enable = true;
    spec =
      let
        spec = hostdashPharos.spec;
      in
      spec
      // {
        services = spec.services // {
          traefik = spec.services.traefik // {
            labels = [ "a=${builtins.hashString "sha256" (toString { a = ''b ''${c} image''; })}" ];
          };
          # Labels only.
          aeon = spec.services.aeon // {
            labels = map (l: l) spec.services.aeon.labels;
          };
        };
      };
  };
  networking.hosts = config.nixcfg.composeStack.spec.services.traefik.image;
}
"""


class DiffFixtures(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / "tests/.tmp"
        scratch.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="aeon-pin-", dir=scratch)
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        # Hosted runners have no git author configured. Reuse an existing
        # repository author for these disposable fixtures, without changing
        # machine config or putting an identity in the test source/logs.
        author = subprocess.check_output(
            ["git", "-C", str(ROOT), "log", "-1", "--format=%an%n%ae"]
        ).decode().splitlines()
        self.git_env = dict(os.environ)
        self.git_env.update(
            GIT_AUTHOR_NAME=author[0], GIT_COMMITTER_NAME=author[0],
            GIT_AUTHOR_EMAIL=author[1], GIT_COMMITTER_EMAIL=author[1],
        )
        self.git("init", "-q")
        self.path = self.repo / gate.PIN_PATH
        self.path.parent.mkdir(parents=True)
        self.path.write_text(compose())
        self.host = self.repo / gate.HOST_PATH
        self.host.write_text(HOST)
        self.base = self.commit()

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", str(self.repo), *args], stderr=subprocess.PIPE, env=self.git_env
        ).decode().strip()

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "pin fixture")
        return self.git("rev-parse", "HEAD")

    def classify(self):
        return gate.classify(self.repo, self.base, self.commit())

    def test_pin_only_with_release_comment(self):
        self.path.write_text(compose(NEW, NEW_DIGEST).replace("; # release\n", "; # next release\n"))
        self.assertEqual(self.classify(), PIN)

    def changed_pin(self):
        return gate.changed_pin(self.repo, self.base, self.commit())

    def test_cli_image_is_a_pin_in_every_direction(self):
        for before, after, pin in ((OLD + "-cli", NEW + "-cli", CLI_PIN), (OLD, NEW + "-cli", CLI_PIN),
                                   (OLD + "-cli", NEW, PIN), (NEW, NEW + "-cli", CLI_PIN)):
            with self.subTest(before=before, after=after):
                self.path.write_text(compose(before))
                self.base = self.commit()
                self.path.write_text(compose(after, NEW_DIGEST))
                head = self.commit()
                self.assertEqual(gate.classify(self.repo, self.base, head), pin)
                self.assertEqual(gate.changed_pin(self.repo, self.base, head), pin)

    def test_this_repositorys_own_pin_is_known(self):
        # NIX-614: the tag form changed with release 155, the made-up lines in
        # these tests did not, and the gate stopped checking without a word.
        for name in (gate.PIN_PATH, gate.HOST_PATH, gate.HOSTDASH_PATH):
            (self.repo / name).parent.mkdir(exist_ok=True)
            (self.repo / name).write_bytes((ROOT / name).read_bytes())
        self.assertIsNotNone(self.changed_pin())
        real = self.host.read_text()
        merge = "aeon = spec.services.aeon // {\n"
        self.assertEqual(real.count(merge), 1)
        self.host.write_text(real.replace(merge, merge + 'image = "elsewhere";\n'))
        with self.assertRaises(gate.GateError):
            self.changed_pin()

    def assert_refused(self, path, texts, reason="nix"):
        """Refused with a reason, with a new pin and with the pin left alone."""
        before = path.read_text() if path.exists() else None
        for name, text in texts.items():
            for pin in ((OLD, OLD_DIGEST), (NEW + "-cli", NEW_DIGEST)):
                with self.subTest(name, pin=pin[0]):
                    self.path.write_text(compose(*pin))
                    path.parent.mkdir(exist_ok=True)
                    path.write_text(text(compose(*pin)) if callable(text) else text)
                    argv = ["gate", "verify", "--repo", str(self.repo), "--base", self.base, "--head", self.commit()]
                    out = io.StringIO()
                    with patch.object(gate.sys, "argv", argv), contextlib.redirect_stdout(out), \
                            patch.object(gate, "verify_registry"), patch.object(gate, "verify_tag"), \
                            self.assertRaisesRegex(gate.GateError, reason):
                        gate.main()
                    self.assertEqual(out.getvalue(), "")
        if before is None:
            path.unlink()
        else:
            path.write_text(before)

    def test_a_second_source_of_the_image_in_the_spec_fails(self):
        image, end = "      image =", "    };\n  };\n  networks"
        self.assertEqual(compose().count(image), 1)
        self.assertEqual(compose().count(end), 1)

        def swap(old, new):
            return lambda text: text.replace(old, new, 1)

        self.assert_refused(self.path, {
            "merged after the braces": swap(end, "    } // { inherit image; };\n  };\n  networks"),
            "merged on the next line": swap(end, "    }\n    # why\n    // extra;\n  };\n  networks"),
            "merged before the braces": swap("    aeon = {", "    aeon = base // {"),
            "second assignment": swap(image, '      image = "other";\n' + image),
            "quoted name": swap(image, '      "image" = "other";\n' + image),
            "computed name": swap(image, '      ${"image"} = "other";\n' + image),
            "inherited": swap(image, "      inherit (other) image;\n" + image),
            "only inherited": swap(image, "      inherit image; old ="),
            "path into the service": swap("  networks", "  services.aeon.image = other;\n  networks"),
            "path next to the service": swap("    aeon = {", "    aeon.image = other;\n    aeon = {"),
            "service twice": swap("    aeon = {", '    "aeon" = other;\n    aeon = {'),
            "services merged": swap(end, "    };\n  } // extra;\n  networks"),
            "services computed": swap("  services = {", "  services = withDefaults {"),
            "whole file merged": lambda text: text + "// extra\n",
            "whole file computed": lambda text: "withDefaults " + text,
        })

    def test_a_second_source_of_the_image_in_the_host_fails(self):
        merge, end = "aeon = spec.services.aeon // {\n", "aeon.labels;\n          };\n        };\n      };\n"
        for text in (merge, end):
            self.assertEqual(HOST.count(text), 1)
        self.assert_refused(self.host, {
            "image": HOST.replace(merge, merge + 'image = "other";\n'),
            "image by path": HOST.replace("  networking", "  a.b.aeon.image = other;\n  networking"),
            "quoted image": HOST.replace(merge, merge + '"image" = "other";\n'),
            "inherited image": HOST.replace(merge, merge + "inherit (other) image;\n"),
            "image helper": HOST.replace("let\n", 'let\n  fix = s: s // { image = "other"; };\n', 1),
            "merged after the braces": HOST.replace(end, end.replace("};", "} // extra;", 1)),
            "merged from a name": HOST.replace(merge, "aeon = spec.services.aeon // extra;\n x = {"),
            "replaced": HOST.replace(merge, "aeon = extra // {\n"),
            "inherited service": HOST.replace(merge, "inherit (other) aeon;\n x = {"),
            "path into the service": HOST.replace(merge, "aeon.pull = extra;\n" + merge),
            "services merged": HOST.replace(end, end.replace("        };\n      };", "        } // extra;\n      };")),
            "spec merged": HOST.replace(end, end.removesuffix("};\n") + "} // extra;\n"),
            "spec built otherwise": HOST.replace("spec.services // {", "fix spec.services // {"),
            "merged in a second place": HOST.replace(
                "  networking", "  other = let x = 1; in spec // { services = spec.services // { }; };\n  networking"),
            "spec set twice": HOST.replace("  networking", "  nixcfg.composeStack.spec = extra;\n  networking"),
            "string without end": HOST + "\'\'",
            "brace without end": HOST + "{",
        })
        self.assert_refused(self.repo / gate.HOSTDASH_PATH, {
            "image": '{ baseSpec }: baseSpec // { x.image = "other"; }\n',
            "aeon": "{ baseSpec }: baseSpec // { services.aeon = other; }\n",
        })
        self.host.unlink()
        with self.assertRaisesRegex(gate.GateError, "is missing"):
            self.changed_pin()

    def test_host_merge_without_an_image_passes(self):
        for name, text in (("other labels", HOST.replace("map (l: l)", "map (l: l + l)")),
                           ("no Aeon merge", HOST.replace("aeon = spec.services.aeon //", "other = spec.services.other //"))):
            with self.subTest(name):
                self.assertNotEqual(text, HOST)
                self.host.write_text(text)
                self.path.write_text(compose())
                self.assertIsNone(self.changed_pin())
                self.path.write_text(compose(NEW + "-cli", NEW_DIGEST))
                self.assertEqual(self.changed_pin(), CLI_PIN)

    def test_pin_is_verified_when_the_image_was_unclear_before(self):
        self.host.write_text(HOST.replace("            labels = map", '            image = "other";\n            labels = map'))
        self.base = self.commit()
        self.host.write_text(HOST)
        self.assertEqual(self.changed_pin(), {**PIN, "tag": OLD, "version": OLD, "digest": OLD_DIGEST})

    def test_another_source_of_the_spec_fails(self):
        source, call = "spec = hostdashPharos.spec;", "hostdashPharos = import ../../lib/hostdash-pharos.nix {"
        base, end = "baseSpec = import ./docker/compose-spec.nix;", 'selected = [ "csb1" ];\n  };'
        for text in (source, call, base, end):
            self.assertEqual(HOST.count(text), 1)
        # Rewrites every string of the spec, so also the image, without naming it.
        mirror = ('lib.mapAttrsRecursive (_: v: if builtins.isString v then builtins.replaceStrings '
                  '[ "ghcr.io/inspr-at/" ] [ "mirror.example/" ] v else v) ')
        self.assert_refused(self.host, {
            "rewritten": HOST.replace(source, f"spec = {mirror}hostdashPharos.spec;"),
            "rewritten pin file": HOST.replace(source, f"spec = {mirror}(import ./docker/compose-spec.nix);"),
            "rewritten one step later": HOST.replace(source, source + f" spec' = {mirror}spec;"),
            "rewritten as a whole": HOST.replace("spec =\n      let", f"spec = {mirror}(let"),
            "rewritten before hostdash": HOST.replace(base, f"baseSpec = {mirror}(import ./docker/compose-spec.nix);"),
            "other pin file": HOST.replace(base, "baseSpec = import ./docker/other.nix;"),
            "pin file from outside": HOST.replace(base, "inherit baseSpec;"),
            "other hostdash": HOST.replace(call, "hostdashPharos = import ./hostdash.nix {"),
            "hostdash merged": HOST.replace(end, end.replace("};", "} // extra;")),
            "hostdash from outside": HOST.replace(call, "inherit (extra) hostdashPharos; old = {"),
            "hostdash bound again": HOST.replace(
                "composeStack = {", "composeStack = let inherit (extra) hostdashPharos; in {"),
        }, "the source of spec changed: check the image by hand and update this gate")

    def test_known_sources_of_the_spec(self):
        for name, old, new in (
            ("the pin file itself", "spec = hostdashPharos.spec;", "spec = import ./docker/compose-spec.nix;"),
            ("comments and lines", "spec = hostdashPharos.spec;", "spec = # why\n hostdashPharos\n.spec ;"),
            ("no canary sender", 'selected = [ "csb1" ];', "selected = [ ];"),
            ("another reader", "  networking", "  x = hostdashPharos.exporter;\n  networking"),
        ):
            with self.subTest(name):
                self.assertEqual(HOST.count(old), 1)
                self.host.write_text(HOST.replace(old, new))
                self.path.write_text(compose())
                self.assertIsNone(self.changed_pin())
                self.path.write_text(compose(NEW + "-cli", NEW_DIGEST))
                self.assertEqual(self.changed_pin(), CLI_PIN)

    def test_comments_and_whitespace_change_nothing(self):
        for name, old, new in (
            ("comment behind services", "  services = {\n", "  services = { # all of them; { }\n"),
            ("comment behind aeon", "    aeon = {\n      image", "    aeon = { # AEON-13 // { image = 1; }\n      image"),
            ("block comment", "  services = {\n", '  services = /* image = "x"; */ {\n'),
            ("brace on its own line", "  services = {\n", "  services =\n    # why\n    {\n"),
            ("closing braces", "    };\n  };\n  networks", "    } # aeon\n    ;\n\n  }; # services\n  networks"),
            ("indentation", "    aeon = {\n      image =", "\taeon={\n  image\n   ="),
            ("image inside a string", "      image =", '      note = "${x "}"} image = {";\n      more = \'\'\n image = "x"; \'\'\';\n\'\';\n      image ='),
        ):
            with self.subTest(name):
                self.assertEqual(compose().count(old), 1)
                self.path.write_text(compose().replace(old, new))
                self.assertIsNone(self.changed_pin())
                self.path.write_text(compose(NEW + "-cli", NEW_DIGEST).replace(old, new))
                self.assertEqual(self.changed_pin(), CLI_PIN)

    def test_pin_among_other_changes_is_still_verified(self):
        text = compose(NEW + "-cli", NEW_DIGEST)
        for name, content in (
            ("header", text.replace("# release header", "# updated release header")),
            ("same service", text.replace('restart = "unless-stopped"', 'restart = "always"')),
            ("added line", text + "# extra line\n"),
            ("line above the image", text.replace("    aeon = {\n", '    aeon = {\n      container_name = "aeon";\n')),
        ):
            with self.subTest(name):
                self.path.write_text(content)
                self.assertEqual(self.changed_pin(), CLI_PIN)
        (self.repo / "other.txt").write_text("a merge group with a second PR")
        self.assertEqual(self.changed_pin(), CLI_PIN)
        self.path.chmod(0o755)
        self.assertEqual(self.changed_pin(), CLI_PIN)

    def test_verify_mode_compares_a_pin_among_other_changes(self):
        self.path.write_text(compose(NEW + "-cli", NEW_DIGEST) + "# extra line\n")
        argv = ["gate", "verify", "--repo", str(self.repo), "--base", self.base, "--head", self.commit()]
        with patch.object(gate.sys, "argv", argv), \
                patch.object(gate, "verify_registry", side_effect=gate.GateError("wrong digest")) as registry:
            with self.assertRaisesRegex(gate.GateError, "wrong digest"):
                gate.main()
        registry.assert_called_once_with(CLI_PIN)

    def test_only_public_to_public_gets_the_fast_lane(self):
        # AEON-2640: the digest of the private package cannot be read here.
        for before, after, pin in (("aeon", "aeon", CLI_PIN), ("aeon", "aeon-server", PRIVATE_PIN),
                                   ("aeon-server", "aeon-server", PRIVATE_PIN), ("aeon-server", "aeon", CLI_PIN)):
            with self.subTest(before=before, after=after):
                self.path.write_text(compose(OLD + "-cli", image=before))
                self.base = self.commit()
                self.path.write_text(compose(NEW + "-cli", NEW_DIGEST, image=after))
                head = self.commit()
                note = io.StringIO()
                with contextlib.redirect_stderr(note):
                    fast = gate.classify(self.repo, self.base, head)
                self.assertEqual(fast, pin if before == after == "aeon" else None)
                self.assertEqual("private Aeon package" in note.getvalue(), fast is None)
                self.assertEqual(gate.changed_pin(self.repo, self.base, head), pin)

    def test_same_release_under_the_other_name_is_a_new_pin(self):
        self.path.write_text(compose(NEW + "-cli", NEW_DIGEST))
        base = self.commit()
        for after in ("aeon-server", "aeon"):
            with self.subTest(after=after):
                self.path.write_text(compose(NEW + "-cli", NEW_DIGEST, image=after))
                head = self.commit()
                self.assertIsNone(gate.classify(self.repo, base, head))
                self.assertEqual(gate.changed_pin(self.repo, base, head), {**CLI_PIN, "image": after})
                base = head

    def test_a_private_pin_that_stays_is_not_applicable(self):
        self.path.write_text(compose(NEW + "-cli", NEW_DIGEST, image="aeon-server"))
        self.base = self.commit()
        (self.repo / "other.txt").write_text("unrelated fixture")
        self.assertIsNone(self.changed_pin())

    def test_unknown_pin_form_fails(self):
        good = compose(NEW + "-cli", NEW_DIGEST)
        image = f'"ghcr.io/inspr-at/aeon:{NEW}-cli@{NEW_DIGEST}"'
        for text in (
            compose("latest", NEW_DIGEST), compose(NEW + "-arm64", NEW_DIGEST), compose(NEW + "-cli-cli", NEW_DIGEST),
            compose(NEW + "-cli", "sha256:" + "b" * 63), good.replace("@" + NEW_DIGEST, ""),
            good.replace("ghcr.io", "ghcr.example"), good.replace("inspr-at/aeon", "inspr-at/other"),
            good.replace("inspr-at/aeon", "inspr-at/aeon-server2"), good.replace("inspr-at/aeon", "inspr-at/aeon-server/x"),
            good.replace(image, "aeonImage"), good.replace(image, image + ' + "x"'),
            good.replace("      image =", "      # image ="), good.replace("    aeon = {", "    app = {"),
        ):
            with self.subTest(text=text):
                self.path.write_text(text)
                with self.assertRaises(gate.GateError):
                    self.changed_pin()
        self.path.unlink()
        with self.assertRaises(gate.GateError):
            self.changed_pin()

    def test_diff_without_an_aeon_pin_is_not_applicable(self):
        self.path.write_text(compose().replace("; # release\n", "; # comment\n"))
        self.assertIsNone(self.changed_pin())
        self.path.write_text(compose().replace('restart = "unless-stopped"', 'restart = "always"'))
        self.assertIsNone(self.changed_pin())
        self.assertIsNone(gate.changed_pin(self.repo, self.base, self.base))
        self.assertIsNone(gate.changed_pin(self.repo, "", self.base))
        (self.repo / "other.txt").write_text("unrelated fixture")
        self.path.write_text(compose())
        head = self.commit()
        with patch.object(gate, "command", wraps=gate.command) as calls:
            self.assertIsNone(gate.changed_pin(self.repo, self.base, head))
        read = {call.args[0][-1].partition(":")[2] for call in calls.call_args_list if "show" in call.args[0]}
        self.assertEqual(read, {gate.PIN_PATH, gate.HOST_PATH})

    def test_second_hunk_runs_full_suite(self):
        self.path.write_text(compose(NEW, NEW_DIGEST).replace("# release header", "# updated release header"))
        self.assertIsNone(self.classify())
        diff = self.git("diff", "--unified=3", self.base, "HEAD")
        self.assertEqual(sum(line.startswith("@@ ") for line in diff.splitlines()), 2)

    def test_adjacent_service_change_runs_full_suite(self):
        self.path.write_text(compose(NEW, NEW_DIGEST).replace('restart = "unless-stopped"', 'restart = "always"'))
        self.assertIsNone(self.classify())

    def test_other_services_image_in_same_shape_runs_full_suite(self):
        self.path.write_text(compose(service="pharos", image="pharos"))
        self.base = self.commit()
        self.path.write_text(compose(NEW, NEW_DIGEST, service="pharos", image="pharos"))
        self.assertIsNone(self.classify())

    def test_other_service_using_aeon_image_runs_full_suite(self):
        self.path.write_text(compose(service="another"))
        self.base = self.commit()
        self.path.write_text(compose(NEW, NEW_DIGEST, service="another"))
        self.assertIsNone(self.classify())

    def test_second_file_runs_full_suite_without_reading_its_content(self):
        self.path.write_text(compose(NEW, NEW_DIGEST))
        (self.repo / "other.txt").write_text("unrelated fixture")
        head = self.commit()
        with patch.object(gate, "command", wraps=gate.command) as calls:
            self.assertIsNone(gate.classify(self.repo, self.base, head))
        self.assertFalse(any("show" in call.args[0] for call in calls.call_args_list))

    def test_mode_change_runs_full_suite(self):
        self.path.write_text(compose(NEW, NEW_DIGEST))
        self.git("update-index", "--chmod=+x", gate.PIN_PATH)
        self.git("commit", "-qm", "mode fixture")
        self.assertIsNone(gate.classify(self.repo, self.base, self.git("rev-parse", "HEAD")))

    def test_missing_digest_wrong_version_and_comment_only_run_full_suite(self):
        for text in (compose(NEW, "sha256:" + "b" * 63), compose("latest", NEW_DIGEST), compose().replace("; # release\n", "; # comment\n")):
            with self.subTest(text=text):
                self.path.write_text(text)
                self.assertIsNone(self.classify())

    def test_deleted_or_inserted_line_runs_full_suite(self):
        self.path.write_text(compose(NEW, NEW_DIGEST) + "# extra line\n")
        self.assertIsNone(self.classify())

    def test_merge_group_checks_aggregate_not_last_commit(self):
        (self.repo / "other.txt").write_text("first queued PR")
        self.commit()
        self.path.write_text(compose(NEW, NEW_DIGEST))
        self.assertIsNone(self.classify())

    def test_pull_request_uses_merge_base(self):
        branch = self.git("symbolic-ref", "--short", "HEAD")
        self.git("checkout", "-qb", "pin")
        self.path.write_text(compose(NEW, NEW_DIGEST))
        head = self.commit()
        self.git("checkout", "-q", branch)
        (self.repo / "base-only.txt").write_text("base branch advanced")
        base = self.commit()
        self.assertEqual(gate.classify(self.repo, base, head), PIN)

    def test_empty_diff_manual_dispatch_initial_push_and_invalid_shas(self):
        self.assertIsNone(gate.classify(self.repo, self.base, self.base))
        self.assertIsNone(gate.classify(self.repo, "", self.base))
        self.assertIsNone(gate.classify(self.repo, "0" * 40, self.base))
        with self.assertRaises(gate.GateError):
            gate.classify(self.repo, "--bad", self.base)
        with self.assertRaises(gate.GateError):
            gate.classify(self.repo, "e" * 40, self.base)


class RegistryFixtures(unittest.TestCase):
    def setUp(self):
        self.payload = b'{"schemaVersion":2,"mediaType":"application/vnd.oci.image.index.v1+json"}'
        self.digest = "sha256:" + hashlib.sha256(self.payload).hexdigest()
        self.pin = {"tag": NEW, "version": NEW, "digest": self.digest}
        self.responses = [
            (b'{"token":"synthetic-fixture"}', {}),
            (self.payload, {"Docker-Content-Digest": self.digest}),
            (self.payload, {"Docker-Content-Digest": self.digest}),
        ]

    def test_tag_and_digest_manifest_bytes_are_verified(self):
        with patch.object(gate, "registry_get", side_effect=self.responses) as request:
            gate.verify_registry(self.pin)
        urls = [call.args[0] for call in request.call_args_list]
        self.assertTrue(urls[1].endswith("/" + NEW))
        self.assertTrue(urls[2].endswith("/" + self.digest))

    def test_tag_mismatch_missing_digest_and_forged_header_fail(self):
        failures = (
            [self.responses[0], (self.payload, {"Docker-Content-Digest": NEW_DIGEST})],
            [*self.responses[:2], gate.GateError("registry request failed")],
            [self.responses[0], (b'{"schemaVersion":2}', {"Docker-Content-Digest": self.digest})],
            [self.responses[0], (self.payload, {})],
        )
        for responses in failures:
            with self.subTest(responses=responses), patch.object(gate, "registry_get", side_effect=responses):
                with self.assertRaises(gate.GateError):
                    gate.verify_registry(self.pin)

    def test_registry_error_is_redacted(self):
        for error in (
            gate.urllib.error.URLError("untrusted server diagnostic"),
            gate.http.client.IncompleteRead(b"synthetic truncated response", 100),
        ):
            with self.subTest(error=type(error).__name__), patch.object(gate.urllib.request, "build_opener") as opener:
                opener.return_value.open.side_effect = error
                with self.assertRaisesRegex(gate.GateError, "^registry request failed$"):
                    gate.registry_get("https://ghcr.io/v2/inspr-at/aeon/manifests/missing")

    def test_redirects_are_rejected(self):
        with self.assertRaises(gate.GateError):
            gate.NoRedirect().redirect_request(None, None, 302, "redirect", {}, "https://elsewhere.invalid/")


class RealRegistryAnswer(unittest.TestCase):
    """The gate against what ghcr.io really sent for release 166 on 2026-12-22."""

    TAG, DIGEST = "261220052022.0.0", "sha256:591fef337bc3d9c809dc4e309f41e28cd878a9b2121f983d9d80233e9ac7a723"
    OCI = "application/vnd.oci.image."
    LAYERS = (
        ("e2de96513ba9eb53b431787ec8a65cdde380ac4772a3e4c4b714dcfde2a102b5", 3849738),
        ("9b1d0552a9aff877cdd7ae88881ed42d977f4f67a3fbe6f5e66ea87620022bbd", 369922252),
        ("b716f594f4197ad45ebffbff3d3c9ec391e09745e876b3172c84b7350f26af2e", 151),
        ("a0d7af1db36b3b9f901920830183f689f5902af61e80aa88c4dfb875a90f3516", 44392838),
        ("956a851cc8e5f712977636f9c42d959565b32cd9c0d937a9bf08852d29bc6aeb", 3115),
        ("98da275de1e483c85ba14fbc712355f255163c924cc152fc630cb874a891b748", 158132203),
    )

    def setUp(self):
        layers = [{"mediaType": self.OCI + "layer.v1.tar+gzip", "digest": "sha256:" + digest, "size": size}
                  for digest, size in self.LAYERS]
        layers[-1]["annotations"] = {"buildkit/rewritten-timestamp": "0"}
        cli = json.dumps({
            "schemaVersion": 2, "mediaType": self.OCI + "manifest.v1+json",
            "config": {"mediaType": self.OCI + "config.v1+json", "size": 3134,
                       "digest": "sha256:0487a60760b30dd587e08dfb55261a273f768ee555acd44639a1866f60a96be4"},
            "layers": layers}, indent=2).encode()
        # json.dumps keeps the key order above; ghcr sends digest before size.
        cli = re.sub(rb'"size": 3134,\n    ("digest": "[^"]+")', rb'\1,\n    "size": 3134', cli)
        self.assertEqual("sha256:" + hashlib.sha256(cli).hexdigest(), self.DIGEST, "not the real bytes")
        plain = b'{"schemaVersion":2,"mediaType":"the image without the CLI"}'
        self.manifests = {self.TAG + "-cli": cli, self.DIGEST: cli, self.TAG: plain}
        opener = patch.object(gate.urllib.request, "build_opener")
        opener.start().return_value.open.side_effect = self.answer
        self.addCleanup(opener.stop)

    def answer(self, request, timeout):
        url, bearer = request.full_url, request.get_header("Authorization")
        if url == "https://ghcr.io/token?service=ghcr.io&scope=repository%3Ainspr-at%2Faeon%3Apull":
            return self.response(b'{"token":"synthetic-fixture"}\n', "application/json")
        reference = url.removeprefix("https://ghcr.io/v2/inspr-at/aeon/manifests/")
        if bearer != "Bearer synthetic-fixture" or reference not in self.manifests:
            raise gate.urllib.error.HTTPError(url, 404, "Not Found", None, None)
        payload = self.manifests[reference]
        self.assertIn(self.OCI + "manifest.v1+json", request.get_header("Accept"))
        return self.response(payload, self.OCI + "manifest.v1+json",
                             "docker-content-digest: sha256:" + hashlib.sha256(payload).hexdigest())

    @staticmethod
    def response(payload, media_type, *headers):
        # Header names arrive in lower case, unlike in the dicts above.
        lines = [f"content-length: {len(payload)}", f"content-type: {media_type}", *headers]
        answer = contextlib.nullcontext(io.BytesIO(payload))
        answer.enter_result.status = 200
        answer.enter_result.headers = http.client.parse_headers(io.BytesIO("\r\n".join(lines + ["", ""]).encode()))
        return answer

    def test_right_digest_passes_for_the_tag_that_is_pinned(self):
        gate.verify_registry({"tag": self.TAG + "-cli", "version": self.TAG, "digest": self.DIGEST})

    def test_digest_of_the_other_image_or_an_unknown_one_fails(self):
        for tag, digest in ((self.TAG, self.DIGEST), (self.TAG + "-cli", NEW_DIGEST),
                            ("261217071020.0.0-cli", self.DIGEST)):
            with self.subTest(tag=tag, digest=digest), self.assertRaises(gate.GateError):
                gate.verify_registry({"tag": tag, "version": tag[:16], "digest": digest})


class GitTransportFixtures(unittest.TestCase):
    # Real local Git graph and upload-pack, with a synthetic SSH executable.
    # Production ls-remote/fetch/peeling/merge-base commands all run unchanged;
    # no request reaches the network and no real private key is used.
    git = DiffFixtures.git
    commit = DiffFixtures.commit

    def setUp(self):
        DiffFixtures.setUp(self)
        if self.git("symbolic-ref", "--short", "HEAD") != "main":
            self.git("branch", "-m", "main")
        self.scratch = self.repo / ".git" / "scratch"
        self.scratch.mkdir()
        fake_bin = self.repo / ".git" / "bin"
        fake_bin.mkdir()
        ssh = fake_bin / "ssh"
        ssh.write_text(f"#!{sys.executable}\n" + r'''
import json, os, pathlib, stat, sys
args = sys.argv[1:]
assert args[:2] == ['-F', '/dev/null']
assert all(x in args for x in ['IdentitiesOnly=yes', 'BatchMode=yes',
                              'ConnectTimeout=15', 'StrictHostKeyChecking=yes',
                              'GlobalKnownHostsFile=/dev/null'])
key = pathlib.Path(args[args.index('-i') + 1])
assert key.read_text() == os.environ['FIXTURE_KEY'] + '\n'
assert stat.S_IMODE(key.stat().st_mode) == 0o600
assert stat.S_IMODE(key.parent.stat().st_mode) == 0o700
known = next(x.split('=', 1)[1] for x in args if x.startswith('UserKnownHostsFile='))
assert pathlib.Path(known).read_text() == os.environ['FIXTURE_HOST_KEY'] + '\n'
assert 'PAIMOS_DEPLOY_KEY' not in os.environ
assert args[-2:] == ['git@github.com', "git-upload-pack '/inspr-at/paimos.git'"]
os.execvp('git', ['git', 'upload-pack', os.environ['FIXTURE_GIT_REMOTE']])
''')
        ssh.chmod(0o700)
        self.fixture_key = "OPS-480 synthetic SSH fixture"
        self.child_env = {
            'PATH': str(fake_bin) + os.pathsep + os.environ['PATH'],
            'RUNNER_TEMP': str(self.scratch), 'PAIMOS_DEPLOY_KEY': self.fixture_key,
            'FIXTURE_KEY': self.fixture_key, 'FIXTURE_HOST_KEY': gate.GITHUB_HOST_KEY,
            'FIXTURE_GIT_REMOTE': str(self.repo), 'GIT_SSH_VARIANT': 'ssh',
            'GIT_SSH_COMMAND': 'existing hausnetz override',
        }

    def verify(self):
        try:
            # tempfile caches its directory per process; pin it to this test's scratch.
            with patch.dict(os.environ, self.child_env), patch.object(tempfile, "tempdir", str(self.scratch)):
                return gate.verify_tag(PIN)
        finally:
            self.assertEqual(list(self.scratch.iterdir()), [])

    def advance(self):
        self.path.write_text(self.path.read_text() + "# advance fixture\n")
        return self.commit()

    def test_lightweight_tag_ancestor_of_main(self):
        self.git("tag", "v" + NEW)
        self.advance()
        self.assertEqual(self.verify(), self.base)

    def test_annotated_tag_identical_to_main(self):
        self.git("tag", "-a", "v" + NEW, "-m", "release fixture")
        self.assertEqual(self.verify(), self.base)

    def test_nested_annotated_tag(self):
        self.git("tag", "-a", "inner", "-m", "inner fixture")
        self.git("tag", "-a", "v" + NEW, "inner", "-m", "release fixture")
        self.advance()
        self.assertEqual(self.verify(), self.base)

    def test_off_main_tag_is_rejected(self):
        self.git("checkout", "-qb", "release")
        self.advance()
        self.git("tag", "v" + NEW)
        self.git("checkout", "-q", "main")
        with self.assertRaisesRegex(gate.GateError, "not on paimos main"):
            self.verify()

    def test_diverged_tag_is_rejected(self):
        self.git("checkout", "-qb", "release")
        self.advance()
        self.git("tag", "v" + NEW)
        self.git("checkout", "-q", "main")
        (self.repo / "main-only").write_text("main fixture")
        self.commit()
        with self.assertRaisesRegex(gate.GateError, "not on paimos main"):
            self.verify()

    def test_missing_tag_fails_and_removes_key(self):
        with self.assertRaisesRegex(gate.GateError, "tag or main is missing"):
            self.verify()

    def test_blob_tag_is_rejected(self):
        blob = self.git("hash-object", str(self.path))
        self.git("tag", "v" + NEW, blob)
        with self.assertRaises(gate.GateError):
            self.verify()

    def test_malformed_or_duplicate_advertisements_fail(self):
        for payload in (b"not a ref", b"\xff", (f"{TAG_SHA}\trefs/heads/main\n" * 2).encode(),
                        f"{TAG_SHA}\trefs/heads/unexpected\n".encode()):
            with self.subTest(payload=payload), self.assertRaises(gate.GateError):
                gate.advertised_refs(payload, {"refs/heads/main"})

    def test_ref_race_is_rejected(self):
        self.git("tag", "v" + NEW)
        original = gate.command

        def move_after_advertising(args, **kwargs):
            if "fetch" in args:
                self.advance()
                self.git("tag", "-f", "v" + NEW)
            return original(args, **kwargs)

        with patch.object(gate, "command", side_effect=move_after_advertising):
            with self.assertRaisesRegex(gate.GateError, "refs changed"):
                self.verify()

    def test_ssh_failure_redacts_output_and_cleans_key(self):
        with patch.object(gate.subprocess, "run", return_value=subprocess.CompletedProcess(
                [], 1, stdout=self.fixture_key.encode(), stderr=self.fixture_key.encode())):
            with self.assertRaises(gate.GateError) as caught:
                self.verify()
        self.assertIn("PAIMOS_DEPLOY_KEY", str(caught.exception))
        self.assertNotIn(self.fixture_key, str(caught.exception))

    def test_missing_key_uses_anonymous_git_while_public(self):
        self.git("tag", "v" + NEW)
        self.child_env['PAIMOS_DEPLOY_KEY'] = ''
        with patch.object(gate, "PUBLIC_REMOTE", str(self.repo)), patch.object(gate, "command", wraps=gate.command) as requests:
            self.assertEqual(self.verify(), self.base)
        for call in requests.call_args_list:
            self.assertEqual(call.kwargs['env']['GIT_SSH_COMMAND'], 'false')
            self.assertIn('credential.helper=', call.args[0])

    def test_git_commands_ignore_checkout_credentials_and_config(self):
        self.git("tag", "v" + NEW)
        with patch.object(gate, "command", wraps=gate.command) as calls:
            self.assertEqual(self.verify(), self.base)
        for call in calls.call_args_list:
            options = call.kwargs
            self.assertTrue(options['cwd'].is_relative_to(self.scratch))
            self.assertEqual(options['env']['GIT_CONFIG_GLOBAL'], '/dev/null')
            self.assertEqual(options['env']['GIT_CONFIG_NOSYSTEM'], '1')
            self.assertEqual(options['env']['GIT_CONFIG_COUNT'], '0')
            self.assertNotIn('PAIMOS_DEPLOY_KEY', options['env'])

    def test_private_repo_without_key_has_clear_failure(self):
        self.child_env['PAIMOS_DEPLOY_KEY'] = ''
        with patch.object(gate, "command", side_effect=gate.GateError("git request failed")):
            with self.assertRaisesRegex(gate.GateError, "PAIMOS_DEPLOY_KEY is required"):
                self.verify()


class JobFixtures(unittest.TestCase):
    def run_mode(self, mode, pin):
        output = io.StringIO()
        with patch.object(gate, "classify", return_value=pin), patch.object(gate, "changed_pin", return_value=pin), \
                patch.object(gate.sys, "argv", ["gate", mode]), contextlib.redirect_stdout(output):
            gate.main()
        return output.getvalue()

    def test_non_pin_gate_reports_without_network(self):
        with patch.object(gate, "registry_get", side_effect=AssertionError("network")), patch.object(gate, "verify_tag", side_effect=AssertionError("network")):
            self.assertIn("aeon_pin_gate=not_applicable", self.run_mode("verify", None))

    def test_successful_verification_preserves_exact_output(self):
        with patch.object(gate, "verify_registry"), patch.object(gate, "verify_tag", return_value=TAG_SHA):
            output = self.run_mode("verify", PIN)
        self.assertEqual(output, f"aeon_pin_gate=verified digest={NEW_DIGEST} tag_commit={TAG_SHA}\n"
                         "attestation_verification=deferred dependency=AEON-407\n")

    def test_private_pin_checks_the_release_tag_but_never_says_verified(self):
        with patch.object(gate, "registry_get", side_effect=AssertionError("network")), \
                patch.object(gate, "verify_tag", return_value=TAG_SHA) as tag:
            output = self.run_mode("verify", PRIVATE_PIN)
        tag.assert_called_once_with(PRIVATE_PIN)
        self.assertNotIn("verified", output)
        warning, result = output.splitlines()
        self.assertTrue(warning.startswith("::warning::"))
        self.assertEqual(result, "aeon_pin_gate=digest_not_checked reason=private_package "
                         f"image=ghcr.io/inspr-at/aeon-server digest={NEW_DIGEST} tag_commit={TAG_SHA}")

    def test_private_pin_with_a_wrong_release_tag_fails(self):
        with patch.object(gate, "verify_tag", side_effect=gate.GateError("not on paimos main")), \
                self.assertRaisesRegex(gate.GateError, "not on paimos main"):
            self.run_mode("verify", PRIVATE_PIN)

    def test_pin_classifier_logs_zero_tests(self):
        output = self.run_mode("classify", PIN)
        self.assertEqual(output.splitlines()[0], "pin_only=true")
        self.assertIn("pharos_fast_lane=pin_only tests_ran=0", output)

    def test_non_pin_classifier_requests_full_suite(self):
        output = self.run_mode("classify", None)
        self.assertEqual(output.splitlines()[0], "pin_only=false")
        self.assertIn("pharos_fast_lane=full_suite", output)


class WorkflowFixtures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The existing Actions pin gate uses Ruby/Psych too; no new dependency.
        cls.workflow = json.loads(subprocess.check_output([
            "ruby", "-rjson", "-rpsych", "-e",
            "puts JSON.generate(Psych.load_file(ARGV[0]))",
            str(ROOT / ".github/workflows/check.yml"),
        ]))
        cls.contracts = set(cls.workflow["jobs"]["pharos-rollout"]["needs"]) - {"changes"}

    def test_every_existing_pharos_step_runs_for_non_pin_diffs(self):
        for shard in self.contracts:
            steps = self.workflow["jobs"][shard]["steps"]
            self.assertEqual(steps[0]["with"]["fetch-depth"], 0)
            self.assertEqual(steps[1]["id"], "pin")
            self.assertIn(" classify", steps[1]["run"])
            # Only the validated pin_only line may reach the step outputs.
            self.assertIn("grep -E '^pin_only=(true|false)$'", steps[1]["run"])
            self.assertIn('>> "$GITHUB_OUTPUT"', steps[1]["run"])
            for step in steps[2:]:
                with self.subTest(shard=shard, step=step.get("name", step.get("uses"))):
                    # Cleanup also runs after T38 or T37 fails; exact pin-only
                    # diffs still skip every rollout step, including cleanup.
                    expected = "steps.pin.outputs.pin_only != 'true'"
                    if step.get("name") in ("Clean up private hsb0 input access (OPS-355)",
                                            "Clean up private hsb8 input access (OPS-506)"):
                        expected = "always() && " + expected
                    self.assertEqual(step["if"], expected)

    def test_required_check_fails_unless_all_shards_succeed(self):
        job = self.workflow["jobs"]["pharos-rollout"]
        self.assertEqual(job["name"], "Pharos fleet release compatibility")
        self.assertEqual(job["if"], "always()")
        shards = {name for name in self.workflow["jobs"] if name.startswith("pharos-contracts-")}
        self.assertEqual(len(shards), 4)
        required = shards | T125_JOBS
        self.assertEqual(set(job["needs"]), required | {"changes", "joedesk-contracts"})
        step, = job["steps"]
        self.assertEqual(step["env"]["CONTRACT_RESULTS"], "${{ join(needs.*.result, ' ') }}")
        # Exercise all 4^10 fleet tuples with the classifier and JoeDesk green.
        # Also vary each of those two mandatory jobs independently below.
        full = dict(CHANGES_RESULT="success", JOEDESK_RESULT="success", JOEDESK_ONLY="false")
        # Exercise every terminal tuple in one Bash process. Forking once per
        # tuple would turn 4^10 cases into a CI bottleneck. Wrap its one exit
        # as a function return; retain the actual comparison and branch body.
        import itertools
        self.assertEqual(step["run"].count("exit 1"), 1)
        script = "assert_jobs() {\n" + step["run"].replace("exit 1", "return 1") + "\n}\n" + r'''
checked=0
while IFS='|' read -r expected fleet; do
  CONTRACT_RESULTS="success success $fleet"
  if assert_jobs >/dev/null; then actual=0; else actual=1; fi
  if [ "$actual" != "$expected" ]; then
    printf 'wrong verdict %s for %s\n' "$actual" "$CONTRACT_RESULTS" >&2
    exit 1
  fi
  checked=$((checked + 1))
done
printf 'validated=%s\n' "$checked"
'''
        with tempfile.TemporaryFile(mode="w+") as inputs:
            for results in itertools.product(("success", "failure", "cancelled", "skipped"), repeat=len(required)):
                expected = 0 if all(value == "success" for value in results) else 1
                inputs.write(str(expected) + "|" + " ".join(results) + "\n")
            # Missing/extra needs must fail even when all supplied jobs pass.
            inputs.write("1|" + " ".join(["success"] * (len(required) - 1)) + "\n")
            inputs.write("1|" + " ".join(["success"] * (len(required) + 1)) + "\n")
            inputs.seek(0)
            result = subprocess.run(["bash", "-e", "-c", script], stdin=inputs, env=full,
                                    capture_output=True, text=True, timeout=420)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f"validated={4 ** len(required) + 2}")
        # Also execute the unmodified exit path for success and each distinct
        # one-job failure/cancellation/skip, without the function wrapper.
        for index in range(len(job["needs"])):
            for status in ("success", "failure", "cancelled", "skipped"):
                results = ["success"] * len(job["needs"])
                results[index] = status
                result = subprocess.run(["bash", "-e", "-c", step["run"]],
                                        env=dict(full, CONTRACT_RESULTS=" ".join(results)), capture_output=True)
                self.assertEqual(result.returncode == 0, status == "success", results)

    def test_hausnetz_cd_modes_have_unique_required_budgets(self):
        jobs = self.workflow["jobs"]
        owners = [(name, step["run"]) for name, config in jobs.items()
                  for step in config.get("steps", [])
                  if "tests/T125-hausnetz-cd.sh" in step.get("run", "")]
        self.assertEqual(len(owners), len(T125_MODES))
        for mode in T125_MODES:
            name = "pharos-hausnetz-cd-" + mode
            job = jobs[name]
            self.assertEqual(job["name"], "Pharos hausnetz CD contracts — " + mode)
            self.assertEqual(job["timeout-minutes"], 25)
            self.assertEqual(job["needs"], ["changes"], "T125 modes must run independently after classification")
            self.assertIn(name, jobs["pharos-rollout"]["needs"])
            expected_command = "bash tests/T125-hausnetz-cd.sh " + mode
            if mode != "coverage":
                expected_command = 'nix-shell -p bash git python3 just --run "' + expected_command + '"'
            self.assertEqual([owner for owner, command in owners if command == expected_command], [name])
            if mode == "coverage":
                self.assertEqual(len(job["steps"]), 3)
                self.assertEqual(job["steps"][2]["run"], "bash tests/T125-hausnetz-cd.sh coverage")
                self.assertFalse(any("uses" in step for step in job["steps"][2:]))
            else:
                self.assertEqual(job["steps"][2]["uses"], "./.github/actions/pharos-nix")
            self.assertNotIn("secrets.", str(job))
            self.assertNotIn("hausnetz-input", str(job))
            self.assertNotIn("continue-on-error", str(job))

    def test_shards_keep_job_local_prerequisites(self):
        shards = [self.workflow["jobs"][name]["steps"] for name in self.contracts]
        # OPS-506: T37 evaluates the merged hsb8 configuration in a shard of its own.
        self.assertEqual(sum(step.get("id") == "hausnetz-input" for steps in shards for step in steps), 2)
        for test, cleanup in (("tests/T37-", "Clean up private hsb8 input access (OPS-506)"),
                              ("tests/T38-", "Clean up private hsb0 input access (OPS-355)")):
            (private, evidence), = [(steps, i) for steps in shards for i, step in enumerate(steps)
                                    if test in step.get("run", "")]
            self.assertEqual(private[evidence - 1]["id"], "hausnetz-input")
            self.assertEqual(private[evidence + 1]["name"], cleanup)
        for test in ("T64-fleet-nix-maintenance.sh", "T54-doctrine-private-fleet-boundary.sh",
                     "T68-ncps-warmer-fleet.sh", "T99-hausnetz-hsb0.sh", "T143-hausnetz-hsb8.sh"):
            consumer, = [i for i, step in enumerate(private) if test in step.get("run", "")]
            self.assertGreater(consumer, evidence + 1)
        routing, = [steps for steps in shards if any("git submodule update" in step.get("run", "") for step in steps)]
        checkout, = [i for i, step in enumerate(routing) if "git submodule update" in step.get("run", "")]
        for test in ("T88-model-role-lint.sh", "T80-shared-flow-activation.sh", "T103-traefik-api-auth.py"):
            consumer, = [i for i, step in enumerate(routing) if test in step.get("run", "")]
            self.assertGreater(consumer, checkout)

    def test_gate_only_skips_joedesk_and_both_jobs_use_the_aggregate_diff(self):
        gate_job = self.workflow["jobs"]["aeon-pin-gate"]
        self.assertEqual(gate_job["needs"], ["changes"])
        self.assertEqual(gate_job["if"], "${{ !cancelled() && needs.changes.outputs.joedesk_only != 'true' }}")
        self.assertEqual(gate_job["name"], "aeon-pin-gate")
        self.assertEqual(gate_job["permissions"], {"contents": "read"})
        self.assertEqual(gate_job["steps"][0]["with"]["fetch-depth"], 0)
        verify = gate_job["steps"][-1]
        self.assertEqual(verify["env"]["PAIMOS_DEPLOY_KEY"], "${{ secrets.PAIMOS_DEPLOY_KEY }}")
        self.assertNotIn("GH_TOKEN", verify["env"])
        classifiers = [self.workflow["jobs"][shard]["steps"][1] for shard in self.contracts]
        for step in (*classifiers, verify):
            self.assertEqual(step["env"]["HEAD_SHA"], "${{ github.sha }}")
            self.assertEqual(step["env"]["BASE_SHA"], "${{ github.event.pull_request.base.sha || github.event.merge_group.base_sha || github.event.before }}")
        triggers = self.workflow.get("on", self.workflow.get("true"))
        self.assertEqual(triggers["merge_group"], {"types": ["checks_requested"]})
        self.assertNotIn("pull_request_target", triggers)


if __name__ == "__main__":
    unittest.main()
