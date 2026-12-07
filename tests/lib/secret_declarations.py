"""Value-free recipient contracts for the locked private secrets input (OPS-903)."""

import os
from pathlib import Path
import re
import string
import sys
import subprocess

_RULE_FILES = ("secrets.nix", "secrets-pq.nix")
_NAME_CHARACTERS = frozenset(string.ascii_letters + string.digits + "_.-")
_DECLARATION = re.compile(r'secretPath\s+"([A-Za-z0-9._/-]+\.age)"')
# Only this null-attribute idiom is optional: the guard and attribute must name
# the one file declaration in the same flat block. A guard elsewhere, or a
# second unguarded reference to the same file, never exempts that reference.
_OPTIONAL_DECLARATION = re.compile(
    r'\bage\.secrets\.\$\{\s*if builtins\.pathExists '
    r'"\$\{secretsDir\}/(?P<name>[A-Za-z0-9_.-]+\.age)" then\s*'
    r'"(?P<attribute>[A-Za-z0-9_.-]+)"\s*else\s*null\s*\}\s*=\s*'
    r'\{(?P<body>[^{}]*)\};'
)


def host_secret_references(source: str, present_names: set[str]) -> set[str]:
    """T47 host references, omitting only absent, precisely guarded declarations."""
    # Keep T47's conservative line scan: inline/block comments and Nix strings
    # must never hide references. Only full-line # comments are skipped.
    references = {}
    offset = 0
    for line in source.splitlines(keepends=True):
        if not line.lstrip().startswith("#"):
            for match in _DECLARATION.finditer(line):
                references[(offset + match.start(), offset + match.end())] = match[1]
        offset += len(line)
    # This length-preserving comment view is only for finding optional guards.
    # Keep offsets aligned so only the matched guard's reference is exempted.
    guard_source = re.sub(
        r'"(?:\\.|[^"\\])*"|#[^\n]*|/\*.*?\*/',
        lambda match: match[0] if match[0].startswith('"') else " " * len(match[0]),
        source,
        flags=re.DOTALL,
    )
    optional_spans = set()
    for guard in _OPTIONAL_DECLARATION.finditer(guard_source):
        name, body = guard["name"], guard["body"]
        body_references = list(_DECLARATION.finditer(body))
        if (name not in present_names and guard["attribute"] + ".age" == name
                and len(body_references) == 1 and body_references[0][1] == name
                and re.search(r'\bfile\s*=\s*secretPath\s+"' + re.escape(name) + r'"\s*;', body)):
            reference = body_references[0]
            start = guard.start("body")
            optional_spans.add((start + reference.start(), start + reference.end()))
    return {name for span, name in references.items() if span not in optional_spans}


def host_recipient_failures(host: str, references: set[str], expressions: dict[str, str]) -> list[str]:
    """T47 rule and consumer checks, including references to present optional files."""
    failures = []
    for name in sorted(references):
        if name not in expressions:
            failures.append(f"{host}: declares {name}, which secrets.nix does not list")
        elif host not in set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", expressions[name])):
            failures.append(
                f"{host}: declares {name} but is not among its recipients "
                f"({expressions[name].strip()}) — activation on {host} would fail to decrypt it"
            )
    return failures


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
        if (not name.endswith(".age") or not name[:-4]
                or name[0] not in string.ascii_letters + string.digits
                or any(character not in _NAME_CHARACTERS for character in name)):
            raise AssertionError("optional secret must be a root .age filename")
        if name not in os.listdir(secrets_dir):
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


def main(arguments: list[str]) -> None:
    usage = "usage: secret_declarations.py SECRETS_DIR [--if-present] NAME RECIPIENT..."
    if len(arguments) < 3:
        raise AssertionError(usage)
    directory, *arguments = arguments
    if_present = arguments[0] == "--if-present"
    if if_present:
        arguments = arguments[1:]
    if len(arguments) < 2 or arguments[0].startswith("--"):
        raise AssertionError(usage)
    locked = _locked_secrets_dir()
    if os.path.realpath(directory) != os.path.realpath(locked):
        raise AssertionError("secrets dir argument differs from the pinned input")
    require_hybrid_declaration(locked, arguments[0], *arguments[1:], if_present=if_present)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except AssertionError as error:
        sys.exit(str(error))
