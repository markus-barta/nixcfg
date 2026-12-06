"""Value-free recipient contracts for the locked private secrets input (OPS-903)."""

import os
from pathlib import Path
import re
import sys

_RULE_FILES = ("secrets.nix", "secrets-pq.nix")


def _rule_file(secrets_dir: Path, filename: str) -> Path:
    """Resolve one of the two fixed rule files strictly inside the secrets dir."""
    if filename not in _RULE_FILES:
        raise AssertionError(f"unexpected rule file {filename!r}")
    root = os.path.realpath(secrets_dir)
    candidate = os.path.realpath(os.path.join(root, filename))
    if not os.path.isdir(root) or not candidate.startswith(root + os.sep):
        raise AssertionError("rule file outside the secrets directory")
    return Path(candidate)


def _rules(path: Path) -> str:
    # Preserve strings while removing line/block comments, so a commented rule
    # cannot satisfy a declaration or disguise a classic rekey entry.
    return re.sub(
        r'"(?:\\.|[^"\\])*"|#[^\n]*|/\*.*?\*/',
        lambda match: match[0] if match[0].startswith('"') else " ",
        path.read_text(),
        flags=re.DOTALL,
    )


def require_hybrid_declaration(secrets_dir: Path, name: str, *recipients: str) -> None:
    """Require one exact hybrid recipient list and no classic declaration."""
    classic = _rules(_rule_file(secrets_dir, "secrets.nix"))
    hybrid = _rules(_rule_file(secrets_dir, "secrets-pq.nix"))
    if f'"{name}"' in classic:
        raise AssertionError(f"{name}: hybrid-only secret remains in secrets.nix")
    declarations = re.findall(
        rf'^\s*"{re.escape(name)}"\.publicKeys\s*=\s*([^;]+);',
        hybrid,
        flags=re.MULTILINE,
    )
    expected = ["[", *recipients, "]"]
    if len(declarations) != 1 or declarations[0].split() != expected:
        raise AssertionError(f"{name}: missing exact hybrid declaration in secrets-pq.nix")


if __name__ == "__main__":
    try:
        require_hybrid_declaration(Path(sys.argv[1]), sys.argv[2], *sys.argv[3:])
    except AssertionError as error:
        sys.exit(str(error))
