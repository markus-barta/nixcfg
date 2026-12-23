#!/usr/bin/env bash
# OPS-188: the agenix declaration and the ciphertext must agree.
#
# `secrets.nix` (private nixcfg-secrets input, OPS-846) says who MAY decrypt each secret; the `.age` file records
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
# OPS-841: post-quantum hybrid-only files are declared in secrets-pq.nix (same input)
# (kept out of secrets.nix so `agenix --rekey` with classic identities never
# tries them). Their ML-KEM-768 + X25519 stanzas are anonymous, so check 2 for
# them compares the stanza type and count with the declared age1pq1 recipients,
# validated by age itself (age-inspect --json, age -r).
# Known limit (accepted on the Desk 2026-12-03, b448b3d7): age-inspect checks the
# framing, not each hybrid stanza's argument count or decoded sizes. A real
# decrypt on the consumer host and on the recovery host csb1 (hash compare,
# nothing printed) is therefore required before a new hybrid file of a server is
# committed. The Macs' hybrid files (agents/, aeon/) don't name csb1:
# scripts/mac-pq-rewrap.py in the ops repository proves them on the Macs (OPS-905).
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# OPS-846: the ciphertexts and both rule files live in the private nixcfg-secrets input.
secrets_dir="$(bash "${repo}/tests/lib/secrets-dir.sh" "${repo}")"
declarations="$(nix eval --json --file "${secrets_dir}/secrets.nix")"
pq_declarations='{}'
age_dir=""
if [ -e "${secrets_dir}/secrets-pq.nix" ]; then
  pq_declarations="$(nix eval --json --file "${secrets_dir}/secrets-pq.nix")"
  # Hybrid files are validated by age 1.3 itself (age-inspect, age -r). On Linux
  # (CI) use hsb1's own age; elsewhere pass T47_AGE_BIN_DIR (an age >= 1.3 bin dir).
  if [ -n "${T47_AGE_BIN_DIR:-}" ]; then
    age_dir="$T47_AGE_BIN_DIR"
  else
    age_dir="$(nix build --no-link --print-out-paths "${repo}#nixosConfigurations.hsb1.pkgs.age")/bin"
  fi
fi

# The declarations travel as file descriptors, not argv: hybrid recipients are ~2 KB each, and
# the JSON exceeds Linux's 128 KiB per-argument limit (OPS-903 pin: "Argument list too long").
PYTHONDONTWRITEBYTECODE=1 python3 - "${repo}" <(printf '%s' "${declarations}") <(printf '%s' "${pq_declarations}") "${age_dir}" "${secrets_dir}" <<'PY'
import base64, glob, hashlib, json, os, re, subprocess, sys

repo, age_dir = sys.argv[1], sys.argv[4]
with open(sys.argv[2], encoding="utf-8") as handle:
    declarations = json.load(handle)
with open(sys.argv[3], encoding="utf-8") as handle:
    pq_declarations = json.load(handle)
secrets_dir = sys.argv[5]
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


# OPS-846: runbook-secrets/<host>.age are the per-host operator runbooks (plain age to the
# operator's SSH key, scripts/runbook-secrets.sh), not agenix files: never declared in secrets.nix.
files = sorted(
    rel
    for rel in (
        os.path.relpath(p, secrets_dir)
        for p in glob.glob(os.path.join(secrets_dir, "**", "*.age"), recursive=True)
    )
    if not rel.startswith("runbook-secrets/")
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
PQ_RECIPIENT = re.compile(r"age1pq1[02-9ac-hj-np-z]+")


def age_accepts_recipient(key: str) -> bool:
    """age itself parses the recipient (bech32 checksum, padding, key length)."""
    run = subprocess.run([os.path.join(age_dir, "age"), "-r", key, "-o", os.devnull], input=b"", capture_output=True)
    return run.returncode == 0


def age_inspect(path: str):
    """age-inspect parses the whole header and payload framing; None if age rejects the file."""
    run = subprocess.run([os.path.join(age_dir, "age-inspect"), "--json", path], capture_output=True, text=True)
    if run.returncode != 0:
        return None
    try:
        return json.loads(run.stdout)
    except ValueError:
        return None


for name in files:
    if name not in pq_declarations:
        continue
    keys = pq_declarations[name].get("publicKeys") or []
    if not keys:
        failures.append(f"{name}: declares an empty recipient list")
        continue
    if not all(isinstance(k, str) and PQ_RECIPIENT.fullmatch(k) and age_accepts_recipient(k) for k in keys):
        failures.append(f"{name}: secrets-pq.nix entries may list only age1pq1 recipients that age accepts (no mixing)")
        continue
    if len(keys) != len(set(keys)):
        failures.append(f"{name}: duplicate hybrid recipient declared")
        continue
    info = age_inspect(os.path.join(secrets_dir, name))
    if info is None or info.get("version") != "age-encryption.org/v1" or info.get("armor"):
        failures.append(f"{name}: age-inspect rejects it (malformed header, stanza or truncated payload)")
        continue
    types = info.get("stanza_types") or []
    if info.get("postquantum") != "yes":
        failures.append(f"{name}: age-inspect says the file is not post-quantum")
    elif not types:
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
    # Read only the age header, stopping at its MAC line; never ingest payload
    # bytes into Python just to compare classic recipient tags (OPS-903).
    header = subprocess.run(
        ["grep", "-a", "-m", "1", "-B", "16384", "^--- ", os.path.join(secrets_dir, name)],
        capture_output=True, text=True, errors="replace", check=True,
    ).stdout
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
# OPS-967: only the exact null-attribute presence guard around one declaration
# may omit an absent file. Present files and unguarded references stay enforced.
sys.path.insert(0, os.path.join(repo, "tests", "lib"))
from secret_declarations import host_recipient_failures, host_secret_references

present_names = set(os.listdir(secrets_dir))
rules_text = open(os.path.join(secrets_dir, "secrets.nix")).read()
if os.path.exists(os.path.join(secrets_dir, "secrets-pq.nix")):
    rules_text += "\n" + open(os.path.join(secrets_dir, "secrets-pq.nix")).read()
expressions = dict(re.findall(r'"([^"]+\.age)"\.publicKeys\s*=\s*([^;]+);', rules_text))
# Guard against an empty or partial scan (the old ../../secrets pattern matched nothing
# after OPS-846 #1463): every server must yield at least the declarations it had on
# 2026-12-17. Lower a number only in the change that retires those declarations.
# hsb1 has 25; its LaMetric Sky key is optional (OPS-967), so 24 must do.
WIRED_HOSTS = {"csb0": 15, "csb1": 26, "hsb0": 22, "hsb1": 24, "hsb8": 6, "hsb9": 4}
unseen = set(WIRED_HOSTS)
total_referenced = 0
for host_dir in sorted(glob.glob(os.path.join(repo, "hosts", "*", ""))):
    host = os.path.basename(host_dir.rstrip("/"))
    referenced: set[str] = set()
    for path in glob.glob(os.path.join(host_dir, "**", "*.nix"), recursive=True):
        with open(path, encoding="utf-8") as handle:
            referenced |= host_secret_references(handle.read(), present_names)
    unseen.discard(host)
    expected = WIRED_HOSTS.get(host, 0)
    if len(referenced) < expected:
        failures.append(f"{host}: {len(referenced)} secretPath declarations found, expected at least {expected}; "
                        "a declaration was retired without lowering this number, or the scan pattern drifted")
    total_referenced += len(referenced)
    failures.extend(host_recipient_failures(host, referenced, expressions))
failures.extend(f"{host}: host directory was not scanned" for host in sorted(unseen))

if failures:
    print(f"T47: {len(failures)} agenix integrity failure(s):", file=sys.stderr)
    for failure in failures:
        print(f"  - {failure}", file=sys.stderr)
    raise SystemExit(1)
print(f"T47: {len(files)} secrets — declarations, ciphertext recipients and host wiring agree ({total_referenced} host declarations)")
PY
echo "T47 ok"
