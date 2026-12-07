"""Reject recipient drift and classic rekey exposure without reading ciphertexts."""

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from secret_declarations import require_hybrid_declaration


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
        for name in ("../fixture.age", "/fixture.age", "sub/fixture.age", "fixture"):
            with self.subTest(name=name), self.assertRaises(AssertionError):
                require_hybrid_declaration(Path("."), name, "pq.hsb1", if_present=True)


if __name__ == "__main__":
    unittest.main()
