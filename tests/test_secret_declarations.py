"""Reject recipient drift and classic rekey exposure without reading ciphertexts."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from secret_declarations import host_recipient_failures, host_secret_references, main, require_hybrid_declaration


class HybridDeclarations(unittest.TestCase):
    def check_rules(self, classic, hybrid, recipients=("pq.hsb0", "pq.csb1")):
        with tempfile.TemporaryDirectory(prefix="ops903-rules-") as temporary:
            root = Path(temporary)
            (root / "secrets.nix").write_text(classic)
            (root / "secrets-pq.nix").write_text(hybrid)
            require_hybrid_declaration(root, "fixture.age", *recipients)

    def test_exact_consumer_and_recovery(self):
        self.check_rules("{ }", '{\n "fixture.age".publicKeys = [ pq.hsb0 pq.csb1 ];\n}')

    def test_recovery_host_is_not_duplicated_for_its_own_secret(self):
        self.check_rules("{ }", '{\n "fixture.age".publicKeys = [ pq.csb1 ];\n}', ("pq.csb1",))

    def test_wrong_missing_extra_and_duplicate_recipients(self):
        for expression in (
            "[ pq.hsb0 ]", "[ pq.csb1 ]", "[ pq.hsb8 pq.csb1 ]",
            "[ pq.hsb0 pq.csb1 pq.hsb8 ]", "[ pq.hsb0 pq.csb1 pq.csb1 ]",
            "[ pq.hsb0 pq.csb1 ] ++ person", "[ person pq.hsb0 pq.csb1 ]",
        ):
            with self.subTest(expression=expression), self.assertRaises(AssertionError):
                self.check_rules("{ }", f'{{\n "fixture.age".publicKeys = {expression};\n}}')

    def test_neighboring_rule_cannot_supply_recovery_recipient(self):
        with self.assertRaises(AssertionError):
            self.check_rules("{ }", '{\n "fixture.age".publicKeys = [ pq.hsb0 ];\n'
                             ' "neighbor.age".publicKeys = [ pq.csb1 ];\n}')

    def test_classic_entry_is_forbidden_even_with_correct_hybrid_entry(self):
        with self.assertRaises(AssertionError):
            self.check_rules('{ "fixture.age".publicKeys = person ++ hsb0; }',
                             '{\n "fixture.age".publicKeys = [ pq.hsb0 pq.csb1 ];\n}')

    def test_comments_and_missing_or_duplicate_declarations_cannot_pass(self):
        declaration = ' "fixture.age".publicKeys = [ pq.hsb0 pq.csb1 ];'
        for rules in ("", "#" + declaration, "/*\n" + declaration + "\n*/",
                      declaration + "\n" + declaration):
            with self.subTest(rules=rules), self.assertRaises(AssertionError):
                self.check_rules("{ }", rules)

    def test_optional_sky_requires_exact_hybrid_rules_only_when_present(self):
        with tempfile.TemporaryDirectory(prefix="ops967-rules-") as temporary:
            root = Path(temporary)
            name = "hsb1-lightycon-lametric-sky-key.age"
            (root / "secrets.nix").write_text("{ }")
            (root / "secrets-pq.nix").write_text("{ }")
            require_hybrid_declaration(root, name, "pq.hsb1", "pq.csb1", if_present=True)
            # Empty synthetic presence marker, never encrypted or opened.
            (root / name).touch()
            with self.assertRaises(AssertionError):
                require_hybrid_declaration(root, name, "pq.hsb1", "pq.csb1", if_present=True)
            for recipients in ("pq.hsb1", "pq.csb1", "pq.hsb1 pq.csb1 pq.hsb8",
                               "pq.hsb1 pq.csb1 pq.csb1", "pq.hsb1 pq.csb1"):
                (root / "secrets-pq.nix").write_text(
                    '{\n "' + name + '".publicKeys = [ ' + recipients + ' ];\n}')
                if recipients == "pq.hsb1 pq.csb1":
                    require_hybrid_declaration(root, name, "pq.hsb1", "pq.csb1", if_present=True)
                else:
                    with self.assertRaises(AssertionError):
                        require_hybrid_declaration(root, name, "pq.hsb1", "pq.csb1", if_present=True)
            (root / "secrets.nix").write_text('{ "' + name + '".publicKeys = person; }')
            with self.assertRaises(AssertionError):
                require_hybrid_declaration(root, name, "pq.hsb1", "pq.csb1", if_present=True)

    def test_optional_lookup_rejects_non_root_names(self):
        for name in ("../fixture.age", "/fixture.age", "sub/fixture.age", "fixture",
                     ".age", "fixture\nage", "é.age", "a" * 100000 + "!"):
            with self.subTest(name=name), self.assertRaises(AssertionError):
                require_hybrid_declaration(Path("."), name, "pq.hsb1", if_present=True)


class HostReferences(unittest.TestCase):
    name = "hsb1-fixture.age"
    declaration = '''
  age.secrets.${
    if builtins.pathExists "${secretsDir}/hsb1-fixture.age" then
      "hsb1-fixture"
    else
      null
  } = {
    file = secretPath "hsb1-fixture.age";
    path = "/run/credstore/hsb1-fixture";
    symlink = true;
    mode = "0400";
    owner = "root";
  };
'''

    def failures(self, source, present=False, rules=None):
        references = host_secret_references(source, {self.name} if present else set())
        return host_recipient_failures("hsb1", references, rules or {})

    def test_absent_guarded_declaration_needs_no_placeholder_rule(self):
        self.assertEqual(self.failures(self.declaration), [])

    def test_unguarded_missing_reference_still_fails(self):
        self.assertEqual(len(self.failures('file = secretPath "hsb1-fixture.age";')), 1)

    def test_present_guarded_reference_still_requires_rule_and_host_recipient(self):
        self.assertEqual(len(self.failures(self.declaration, present=True)), 1)
        self.assertEqual(len(self.failures(self.declaration, present=True,
                                         rules={self.name: "[ pq.csb1 ]"})), 1)
        self.assertEqual(self.failures(self.declaration, present=True,
                                       rules={self.name: "[ pq.hsb1 pq.csb1 ]"}), [])

    def test_unrelated_or_mismatched_guards_do_not_exempt_a_reference(self):
        for source in (
            self.declaration.replace("secretsDir", "otherDir"),
            self.declaration.replace('/hsb1-fixture.age"', '/other.age"'),
            self.declaration.replace('"hsb1-fixture"\n', '"other"\n'),
            self.declaration.replace("else\n      null", 'else\n      "hsb1-fixture"'),
            self.declaration.replace("file =", "other ="),
            self.declaration + 'file = secretPath "hsb1-fixture.age";',
            self.declaration.replace('    path =', '    extra = secretPath "hsb1-fixture.age";\n    path ='),
        ):
            with self.subTest(source=source):
                self.assertEqual(len(self.failures(source)), 1)

    def test_block_comments_cannot_supply_a_guard_but_references_stay_enforced(self):
        self.assertEqual(len(self.failures("/*" + self.declaration + "*/")), 1)
        self.assertEqual(len(self.failures("/*" + self.declaration + "*/\n"
                                         'file = secretPath "hsb1-fixture.age";')), 1)

    def test_full_line_comments_do_not_supply_a_guard_or_reference(self):
        commented = "\n".join("  # " + line for line in self.declaration.splitlines())
        self.assertEqual(self.failures(commented), [])
        self.assertEqual(len(self.failures(commented + '\nfile = secretPath "hsb1-fixture.age";')), 1)
        self.assertEqual(self.failures('# file = secretPath "hsb1-fixture.age";'), [])

    def test_indented_script_globs_cannot_hide_a_missing_rule(self):
        source = """
script = '' rm -f /var/tmp/a/* '';
age.secrets.foo.file = secretPath "foo-missing.age";
script = '' for d in /nix/store/*/bin; do :; done '';
"""
        self.assertEqual(self.failures(source), [
            "hsb1: declares foo-missing.age, which secrets.nix does not list",
        ])

    def test_nested_interpolation_quotes_cannot_hide_a_missing_rule(self):
        source = 'x = "a${"#"}b"; age.secrets.bar.file = secretPath "bar-missing.age";'
        self.assertEqual(self.failures(source), [
            "hsb1: declares bar-missing.age, which secrets.nix does not list",
        ])

    def test_indented_script_double_quote_cannot_hide_a_missing_rule(self):
        source = """
script = '' printf '"' '';
t = "#"; age.secrets.baz.file = secretPath "baz-missing.age";
"""
        self.assertEqual(self.failures(source), [
            "hsb1: declares baz-missing.age, which secrets.nix does not list",
        ])


class CommandLine(unittest.TestCase):
    def test_missing_arguments_report_usage_before_resolving_input(self):
        for arguments in ([], ["/unused"], ["/unused", "--if-present"],
                          ["/unused", "--if-present", "fixture.age"],
                          ["/unused", "fixture.age"]):
            with self.subTest(arguments=arguments), patch("secret_declarations._locked_secrets_dir") as resolve:
                with self.assertRaisesRegex(AssertionError, "^usage:"):
                    main(arguments)
                resolve.assert_not_called()


if __name__ == "__main__":
    unittest.main()
