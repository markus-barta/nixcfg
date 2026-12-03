#!/usr/bin/env bash
# OPS-188: the agenix declaration and the ciphertext must agree.
#
# `secrets/secrets.nix` says who MAY decrypt each secret; the `.age` file records
# who actually CAN. Nothing kept them in sync: adding a host to a recipient list
# without `just rekey`, or producing a file for the wrong recipients, is invisible
# until that host fails to activate — on a remote host, after a switch. (2026-08-21,
# OPS-185: a secret was resealed by hand for markus + hsb1; the only proof it was
# right was hsb1 surviving its switch.)
#
# An age file names its recipients without revealing them: each `-> ssh-ed25519 <tag>`
# stanza carries base64(SHA256(ssh-wire-pubkey)[0:4]). That is computable from the
# PUBLIC key alone, so this test verifies the real recipient set of every secret
# without decrypting anything and without touching a private key.
#
# Checks:
#   1. every .age file is declared, and every declaration has a file;
#   2. declared recipients == the file's actual recipient stanzas (rekey drift);
#   3. every secret a host declares lists that host as a recipient (comment-aware).
#
# OPS-841: post-quantum hybrid-only files are declared in secrets/secrets-pq.nix
# (kept out of secrets.nix so `agenix --rekey` with classic identities never
# tries them). Their ML-KEM-768 + X25519 stanzas are anonymous, so check 2 for
# them compares the stanza type and count with the declared age1pq1 recipients.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
declarations="$(nix eval --json --file "${repo}/secrets/secrets.nix")"
pq_declarations='{}'
if [ -e "${repo}/secrets/secrets-pq.nix" ]; then
  pq_declarations="$(nix eval --json --file "${repo}/secrets/secrets-pq.nix")"
fi

PYTHONDONTWRITEBYTECODE=1 python3 - "${repo}" "${declarations}" "${pq_declarations}" <<'PY'
import base64, glob, hashlib, json, os, re, sys

repo, declarations, pq_declarations = sys.argv[1], json.loads(sys.argv[2]), json.loads(sys.argv[3])
failures = []
for name in sorted(set(declarations) & set(pq_declarations)):
    failures.append(f"{name}: declared in both secrets.nix and secrets-pq.nix")
classic_declarations = declarations
declarations = {**declarations, **pq_declarations}


def recipient_tag(public_key: str) -> str | None:
    """age's stanza tag for an SSH recipient: base64(sha256(wire key)[:4])."""
    parts = public_key.split()
    if len(parts) < 2:
        return None
    try:
        blob = base64.b64decode(parts[1])
    except Exception:  # noqa: BLE001 -- a malformed key is reported below, not raised
        return None
    return base64.b64encode(hashlib.sha256(blob).digest()[:4]).decode().rstrip("=")


secrets_dir = os.path.join(repo, "secrets")
files = sorted(
    os.path.relpath(p, secrets_dir)
    for p in glob.glob(os.path.join(secrets_dir, "**", "*.age"), recursive=True)
)

# 1. declaration <-> file
for name in files:
    if name not in declarations:
        failures.append(f"{name}: encrypted file has no entry in secrets.nix (it can never be rekeyed)")
for name in declarations:
    if not os.path.exists(os.path.join(secrets_dir, name)):
        failures.append(f"{name}: declared in secrets.nix but the file does not exist")

# 2. declared recipients vs the ciphertext's own stanzas
STANZA = re.compile(r"^-> (ssh-ed25519|ssh-rsa|X25519|scrypt) (\S+)", re.M)
ANY_STANZA = re.compile(r"^-> (\S+)", re.M)
PQ_TYPE = "mlkem768x25519"
# bech32 data characters; an ML-KEM-768 + X25519 recipient is 1959 characters long.
PQ_RECIPIENT = re.compile(r"age1pq1[02-9ac-hj-np-z]{1952}")
HEADER_MAX = 65536
MIN_PAYLOAD = 32  # 16-byte nonce + at least one 16-byte-tagged (possibly empty) chunk
BECH32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def bech32_ok(text: str) -> bool:
    """BIP-173 checksum (age uses bech32 without the 90-character limit)."""
    hrp, _, data = text.rpartition("1")
    if not hrp or len(data) < 6 or any(c not in BECH32 for c in data):
        return False
    values = [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp] + [BECH32.index(c) for c in data]
    chk = 1
    for v in values:
        top = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i, g in enumerate((0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)):
            chk ^= g if (top >> i) & 1 else 0
    return chk == 1


def parse_header(raw: bytes):
    """Return (stanza types, header length) of a complete age v1 header, or an error string.

    Each stanza is "-> type args" followed by base64 body lines of 64 characters,
    ended by a shorter line; the header ends with "--- " + 43 base64 characters.
    """
    if not raw.startswith(b"age-encryption.org/v1\n"):
        return "missing the age v1 magic line"
    pos, types = len(b"age-encryption.org/v1\n"), []
    while True:
        end = raw.find(b"\n", pos)
        if end < 0:
            return f"header incomplete or larger than {HEADER_MAX} bytes"
        line = raw[pos:end]
        if line.startswith(b"--- "):
            if not re.fullmatch(rb"--- [A-Za-z0-9+/]{43}", line):
                return "malformed MAC line"
            return types, end + 1
        if not line.startswith(b"-> ") or len(line.split()) < 2:
            return "malformed stanza line"
        types.append(line.split()[1].decode("ascii", "replace"))
        pos, body = end + 1, 0
        while True:  # body lines until one shorter than 64 characters
            end = raw.find(b"\n", pos)
            if end < 0:
                return "stanza body incomplete"
            chunk = raw[pos:end]
            if not re.fullmatch(rb"[A-Za-z0-9+/]*", chunk) or len(chunk) > 64:
                return "malformed stanza body"
            body += len(chunk)
            pos = end + 1
            if len(chunk) < 64:
                break
        if body == 0 and types[-1] == PQ_TYPE:
            return "hybrid stanza without a body"
for name in files:
    if name not in pq_declarations:
        continue
    keys = pq_declarations[name].get("publicKeys") or []
    if not keys:
        failures.append(f"{name}: declares an empty recipient list")
        continue
    if not all(isinstance(k, str) and PQ_RECIPIENT.fullmatch(k) and bech32_ok(k) for k in keys):
        failures.append(f"{name}: secrets-pq.nix entries may list only well-formed age1pq1 recipients (age refuses mixing)")
        continue
    if len(keys) != len(set(keys)):
        failures.append(f"{name}: duplicate hybrid recipient declared")
        continue
    with open(os.path.join(secrets_dir, name), "rb") as handle:
        raw = handle.read()
    parsed = parse_header(raw[:HEADER_MAX])
    if isinstance(parsed, str):
        failures.append(f"{name}: not a complete age v1 file ({parsed})")
        continue
    types, header_len = parsed
    if len(raw) - header_len < MIN_PAYLOAD:
        failures.append(f"{name}: payload shorter than {MIN_PAYLOAD} bytes (truncated file)")
        continue
    if not types:
        failures.append(f"{name}: no age recipient stanzas found (not an age file?)")
    elif set(types) != {PQ_TYPE}:
        failures.append(f"{name}: hybrid-only file carries other stanza types {sorted(set(types) - {PQ_TYPE})}")
    elif len(types) != len(keys):
        failures.append(
            f"{name}: {len(keys)} declared hybrid recipient(s) but {len(types)} {PQ_TYPE} stanza(s). Re-wrap it."
        )
for name in files:
    entry = classic_declarations.get(name)
    if not entry or name in pq_declarations:
        continue
    if any(isinstance(k, str) and k.startswith("age1pq1") for k in entry.get("publicKeys") or []):
        failures.append(f"{name}: age1pq1 recipients belong in secrets-pq.nix (rekey cannot open hybrid files)")
        continue
    keys = entry.get("publicKeys") or []
    if not keys:
        failures.append(f"{name}: declares an empty recipient list")
        continue
    declared = set()
    for key in keys:
        tag = recipient_tag(key)
        if tag is None:
            failures.append(f"{name}: unparseable recipient key {key.split()[0] if key.split() else key!r}")
            continue
        declared.add(tag)
    with open(os.path.join(secrets_dir, name), "rb") as handle:
        header = handle.read(16384).decode("utf-8", "replace")
    actual = {tag for _, tag in STANZA.findall(header)}
    if not actual:
        failures.append(f"{name}: no age recipient stanzas found (not an age file?)")
    elif declared != actual:
        missing = len(declared - actual)
        extra = len(actual - declared)
        failures.append(
            f"{name}: recipients drifted — {missing} declared key(s) cannot decrypt it, "
            f"{extra} key(s) can that are not declared. Run `just rekey`."
        )

# 3. a host must be able to read what it declares
DECL = re.compile(r"\.\./\.\./secrets/([A-Za-z0-9._/-]+\.age)")
IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
rules_text = open(os.path.join(secrets_dir, "secrets.nix")).read()
if os.path.exists(os.path.join(secrets_dir, "secrets-pq.nix")):
    rules_text += "\n" + open(os.path.join(secrets_dir, "secrets-pq.nix")).read()
expressions = dict(re.findall(r'"([^"]+\.age)"\.publicKeys\s*=\s*([^;]+);', rules_text))
for host_dir in sorted(glob.glob(os.path.join(repo, "hosts", "*", ""))):
    host = os.path.basename(host_dir.rstrip("/"))
    referenced: set[str] = set()
    for path in glob.glob(os.path.join(host_dir, "**", "*.nix"), recursive=True):
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                if line.lstrip().startswith("#"):
                    continue  # a commented-out declaration deploys nothing
                referenced |= set(DECL.findall(line))
    for name in sorted(referenced):
        if name not in expressions:
            failures.append(f"{host}: declares {name}, which secrets.nix does not list")
            continue
        if host not in set(IDENT.findall(expressions[name])):
            failures.append(
                f"{host}: declares {name} but is not among its recipients "
                f"({expressions[name].strip()}) — activation on {host} would fail to decrypt it"
            )

if failures:
    print(f"T47: {len(failures)} agenix integrity failure(s):", file=sys.stderr)
    for failure in failures:
        print(f"  - {failure}", file=sys.stderr)
    raise SystemExit(1)
print(f"T47: {len(files)} secrets — declarations, ciphertext recipients and host wiring agree")
PY
echo "T47 ok"
