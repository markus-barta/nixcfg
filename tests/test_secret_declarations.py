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


if __name__ == "__main__":
    unittest.main()
