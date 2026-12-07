"""Value-free recipient contracts for the locked private secrets input (OPS-903)."""

import os
from pathlib import Path
import re
import sys
import subprocess

_RULE_FILES = ("secrets.nix", "secrets-pq.nix")


def _rule_file(secrets_dir: Path, filename: str) -> Path:
    """One of the two fixed rule files of a secrets directory."""
    if filename not in _RULE_FILES:
        raise AssertionError(f"unexpected rule file {filename!r}")
    root = os.path.realpath(secrets_dir)
    candidate = os.path.realpath(os.path.join(root, filename))
    if not candidate.startswith(root + os.sep) or not os.path.isfile(candidate):
        raise AssertionError(f"{filename} is missing or resolves outside the secrets directory")
    return Path(candidate)


def _locked_secrets_dir() -> Path:
    """The pinned private input, resolved like every test does (tests/lib/secrets-dir.sh).

    CodeQL py/path-injection: the CLI never opens a caller-supplied path; it opens the
    directory this helper resolves itself and only compares the caller's argument.
    """
    repo = Path(__file__).resolve().parents[2]
    out = subprocess.run(
        ["bash", str(repo / "tests" / "lib" / "secrets-dir.sh"), str(repo)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if not out or not os.path.isabs(out):
        raise AssertionError("secrets-dir.sh returned no absolute directory")
    locked = Path(out)
    if not locked.is_dir() or not all((locked / name).is_file() for name in _RULE_FILES):
        raise AssertionError("pinned secrets input lacks its rule files")
    return locked


def _rules(path: Path) -> str:
    # Preserve strings while removing line/block comments, so a commented rule
    # cannot satisfy a declaration or disguise a classic rekey entry.
    return re.sub(
        r'"(?:\\.|[^"\\])*"|#[^\n]*|/\*.*?\*/',
        lambda match: match[0] if match[0].startswith('"') else " ",
        path.read_text(),
        flags=re.DOTALL,
    )


def require_hybrid_declaration(
    secrets_dir: Path, name: str, *recipients: str, if_present: bool = False,
) -> None:
    """Require one exact hybrid recipient list and no classic declaration."""
    if if_present:
        # Presence only: never open ciphertexts. Limit the optional lookup to a
        # single root filename; the CLI still verifies the locked input below.
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.age", name):
            raise AssertionError("optional secret must be a root .age filename")
        if not (secrets_dir / name).exists():
            return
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
        locked = _locked_secrets_dir()
        if os.path.realpath(sys.argv[1]) != os.path.realpath(locked):
            raise AssertionError("secrets dir argument differs from the pinned input")
        arguments = sys.argv[2:]
        if_present = arguments[0] == "--if-present"
        if if_present:
            arguments = arguments[1:]
        require_hybrid_declaration(locked, arguments[0], *arguments[1:], if_present=if_present)
    except AssertionError as error:
        sys.exit(str(error))
