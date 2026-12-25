#!/usr/bin/env python3
"""NIX-591: classify exact Aeon pin replacements and verify release metadata.

Only the canonical csb1 Aeon image line may use the Pharos fast lane. Every diff
that changes the Aeon pin is verified, whatever else it changes. The gate reads
Nix as text and evaluates nothing, so it answers only while one plain string is
the image and the files below cannot change it; anything else fails (NIX-614).
Read git metadata before content; only the named files are ever read.
Registry credentials stay in memory; neither HTTP bodies nor errors are logged.
"""

import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request


PIN_PATH = "hosts/csb1/docker/compose-spec.nix"
# The spec passes through these two on its way to nixcfg.composeStack.spec.
HOSTDASH_PATH = "lib/hostdash-pharos.nix"
HOST_PATH = "hosts/csb1/configuration.nix"
HOST_MERGE = b"in spec // { services = spec . services // {".split()
# What stands in front of it: the pin file, through HOSTDASH_PATH or, before NIX-612, straight.
SPEC_FILE = b"= import . / docker / compose-spec . nix"
SPEC_DIRECT = (b"spec = let spec %s ;" % SPEC_FILE).split()
SPEC_HOSTDASH = b"spec = let spec = hostdashPharos . spec ;".split()
HOSTDASH_CALL = b"hostdashPharos = import . . / . . / lib / hostdash-pharos . nix".split()
AEON_SERVICE = b"    aeon = {\n"
# AEON-2640: the image moves from the public package `aeon` to the private `aeon-server`.
# This job has no registry credential, so it can check a digest only in the public one.
PUBLIC_IMAGE = "aeon"
# Two published images per release: `<version>` and, with the CLI, `<version>-cli`.
PIN = (
    rb'"ghcr\.io/inspr-at/(?P<image>aeon(?:-server)?):'
    rb'(?P<tag>(?P<version>[0-9]{12}\.0\.0)(?:-cli)?)@(?P<digest>sha256:[0-9a-f]{64})"'
)
PIN_LINE = re.compile(rb"      image = " + PIN + rb";(?: #[^\r\n]*)?\n")
# Just enough Nix to tell code from comments and strings.
NIX_NEXT = re.compile(rb"(?:\s|#[^\n]*|/\*.*?\*/)*(\$\{|//|''|[A-Za-z_][\w'-]*|.)?", re.S)
NIX_STRINGS = {
    b'"': re.compile(rb'(?:[^$"\\]|\\.|\$(?:[^{"\\]|(?=["\\])))*("|\$\{)', re.S),
    b"''": re.compile(rb"(?:[^$']|\$(?:[^{']|(?='))|'(?!')|''(?:['$]|\\.))*(''|\$\{)", re.S),
}
SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
SSH_REMOTE = "ssh://git@github.com/inspr-at/paimos.git"
PUBLIC_REMOTE = "https://github.com/inspr-at/paimos.git"
GITHUB_HOST_KEY = "github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
ACCEPT = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)


class GateError(Exception):
    """A safe, value-free failure suitable for CI logs."""


def command(args, cwd=None, env=None, timeout=20):
    try:
        result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        raise GateError("git request could not complete") from None
    if result.returncode:
        raise GateError("git request failed")
    return result.stdout


def git_in(repo):
    return ["git", "--no-replace-objects", "-C", str(repo)]


def raw_diff(repo, base, head):
    """Git command, merge base and raw diff; None without a usable base."""
    # Manual dispatch and an initial push have no usable base.
    if not base or base == "0" * 40:
        return None
    if not SHA.fullmatch(base) or not SHA.fullmatch(head):
        raise GateError("base and head must be full commit SHAs")
    git = git_in(repo)
    ancestor = command(git + ["merge-base", base, head]).decode().strip()
    raw = command(
        git + [
            "diff", "--raw", "--no-ext-diff", "--no-textconv", "--no-abbrev",
            "--no-renames", "-z", ancestor, head, "--",
        ]
    ).split(b"\0")
    return git, ancestor, raw


def spec_lines(git, commit):
    return command(git + ["show", f"{commit}:{PIN_PATH}"]).splitlines(keepends=True)


def nix_code(path, text):
    """The tokens of a Nix file with their brace depth: no comments, strings whole."""
    code, inside, at = [], [], 0
    while True:
        found = NIX_NEXT.match(text, at)
        token, at = found[1], found.end()
        if token is None and not inside:
            return code
        if token is None or (token == b"}" and not inside):
            raise GateError(f"{path}: the braces do not match")
        # A closing brace ends a set, or the code inside a string.
        quote = inside.pop() if token == b"}" else token if token in NIX_STRINGS else None
        depth, string = len(inside), None
        if quote:
            string = NIX_STRINGS[quote].match(text, at)
            if not string:
                raise GateError(f"{path}: a string does not end")
            token, at = token + string[0], string.end()
        code.append((depth, token))
        if token in (b"{", b"${"):
            inside.append(None)
        elif string and string[1] == b"${":
            inside.append(quote)


def named(code, *wanted):
    """Where one of these names stands in the code, bare or quoted, not after a dot."""
    wanted = {form for name in wanted for form in (name, b'"' + name + b'"')}
    return [index for index, (depth, token) in enumerate(code)
            if token in wanted and code[index - 1:index] != [(depth, b".")]]


def may_set(code, name):
    """Whether `name`, `x.name =` or `inherit name` is anywhere; reading `x.name` is fine."""
    return bool(named(code, name)) or any(
        token.strip(b'"') == name and after == b"=" for (_, token), (_, after) in zip(code, code[1:]))


def block(code, start):
    """What is between the brace at `start` and its closing brace."""
    return code[start + 1:code.index((code[start][0], b"}"), start)]


def setting(path, code, name, shape=None, optional=False):
    """How `name = ...;` looks in this attribute set, and what is in its braces."""
    depth = code[0][0] if code else 0
    # `${...}` in place of a name can be any name.
    found = [index for index in named(code, name, b"${") if code[index][0] == depth]
    if optional and not found:
        return None
    end = (depth, b";")
    if len(found) == 1 and end in code[found[0]:]:
        given = code[found[0] + 1:code.index(end, found[0])]
        form = b" ".join(token for level, token in given if level == depth)
        if shape in (None, form):
            return form, [part for part in given if part[0] > depth]
    raise GateError(f"{path}: `{name.decode()}` is not one plain setting (missing, set twice, merged, "
                    "inherited or computed), so this gate cannot tell which image Aeon gets")


def places(code, wanted):
    """Where these tokens stand in a row."""
    tokens = [token for _, token in code]
    return [index for index in range(len(tokens)) if tokens[index:index + len(wanted)] == wanted]


def known_source(host, merge):
    """Whether the spec merged there is the one from PIN_PATH, in a form this gate knows."""
    if merge - len(SPEC_DIRECT) in places(host, SPEC_DIRECT):
        return True
    calls = places(host, HOSTDASH_CALL + [b"{"])
    # Bound once and otherwise only read.
    bound = [host[index + 1][1] for index in named(host, b"hostdashPharos") if host[index + 1][1] != b"."]
    if merge - len(SPEC_HOSTDASH) not in places(host, SPEC_HOSTDASH) or len(calls) != 1 or bound != [b"="]:
        return False
    start = calls[0] + len(HOSTDASH_CALL)
    given = block(host, start)
    try:
        setting(HOST_PATH, given, b"baseSpec", SPEC_FILE)
    except GateError:
        return False
    return host[start + len(given) + 2:][:1] == [(host[start][0], b";")]


def aeon_pin(git, commit):
    """The pin in the only image string the Aeon service can get at this commit."""
    paths = (PIN_PATH, HOST_PATH, HOSTDASH_PATH)
    present = command(git + ["ls-tree", "-z", "--name-only", commit, "--", *paths]).split(b"\0")
    code = {path: nix_code(path, command(git + ["show", f"{commit}:{path}"]))
            for path in paths if path.encode() in present}
    if PIN_PATH not in code or HOST_PATH not in code:
        raise GateError(f"{PIN_PATH} or {HOST_PATH} is missing")
    # The file must end with one plain set: `let ... in { ... }` or `{ ... }`.
    spec = code[PIN_PATH]
    start = max((index for index, part in enumerate(spec) if part == (0, b"{")), default=0)
    if spec[-1:] != [(0, b"}")] or spec[start - 1:start] not in ([], [(0, b"in")]):
        raise GateError(f"{PIN_PATH} does not end with one plain attribute set")
    services = setting(PIN_PATH, block(spec, start), b"services", b"= { }")[1]
    aeon = setting(PIN_PATH, services, b"aeon", b"= { }")[1]
    image = setting(PIN_PATH, aeon, b"image")[0]
    # What happens to the spec afterwards must not touch the image.
    for path, word in ((HOST_PATH, "image"), (HOSTDASH_PATH, "image"), (HOSTDASH_PATH, "aeon")):
        if may_set(code.get(path, []), word.encode()):
            raise GateError(f"{path} sets `{word}`; this gate only follows images in {PIN_PATH}")
    host = code[HOST_PATH]
    tokens = [token for _, token in host]
    merges = places(host, HOST_MERGE)
    # One place sets composeStack; `config.nixcfg.composeStack` only reads it.
    stacks = [index for index, token in enumerate(tokens)
              if token == b"composeStack" and tokens[index - 4:index - 2] != [b"config", b"."]]
    if len(merges) != 1 or len(stacks) != 1:
        raise GateError(f"{HOST_PATH} does not build the compose spec in the one way this gate knows")
    if not known_source(host, merges[0]):
        raise GateError(f"{HOST_PATH}: the source of spec changed: check the image by hand and update this gate")
    start = merges[0] + HOST_MERGE.index(b"{")
    merged = block(host, start)
    if tokens[start + len(merged) + 2:][:1] != [b";"]:
        raise GateError(f"{HOST_PATH} merges something else into the compose spec")
    services = setting(HOST_PATH, merged, b"services", b"= spec . services // { }")[1]
    setting(HOST_PATH, services, b"aeon", b"= spec . services . aeon // { }", optional=True)
    pin = re.fullmatch(b"= " + PIN, image)
    if not pin:
        raise GateError(f"{PIN_PATH}: the Aeon image pin has a form this gate does not know")
    return {key: text.decode("ascii") for key, text in pin.groupdict().items()}


def changed_pin(repo, base, head):
    """The Aeon pin this diff brings, alone or with other changes; else None."""
    if not SHA.fullmatch(head):
        raise GateError("base and head must be full commit SHAs")
    git = git_in(repo)
    # First, whatever the diff is: no answer without knowing the image.
    pin = aeon_pin(git, head)
    diff = raw_diff(repo, base, head)
    if diff is None:
        return None
    try:
        before = aeon_pin(git, diff[1])
    except GateError:
        before = None  # unknown before, so new now
    return None if before == pin else pin


def classify(repo, base, head):
    """The pin when the diff is exactly one pin replacement; else full suite."""
    diff = raw_diff(repo, base, head)
    if diff is None:
        return None
    git, ancestor, raw = diff
    if len(raw) != 3 or raw[1] != PIN_PATH.encode() or raw[2]:
        return None
    metadata = raw[0].split()
    if len(metadata) != 5 or metadata[:2] != [b":100644", b"100644"] or metadata[4] != b"M":
        return None
    old, new = spec_lines(git, ancestor), spec_lines(git, head)
    if len(old) != len(new):
        return None
    changed = [index for index, (left, right) in enumerate(zip(old, new)) if left != right]
    if len(changed) != 1:
        return None
    index = changed[0]
    # Anchor the image to the Aeon service, even if another service uses Aeon.
    if index == 0 or old[index - 1] != AEON_SERVICE:
        return None
    before, after = PIN_LINE.fullmatch(old[index]), PIN_LINE.fullmatch(new[index])
    if not before or not after or before.groups() == after.groups():
        return None
    if any(line["image"].decode("ascii") != PUBLIC_IMAGE for line in (before, after)):
        print("aeon-pin-gate: this pin change involves the private Aeon package, whose digest "
              "cannot be checked here: full suite", file=sys.stderr)
        return None
    return {key: value.decode("ascii") for key, value in after.groupdict().items()}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        # Never forward the registry bearer credential to another endpoint.
        raise GateError("registry redirects are not accepted")


def registry_get(url, headers=None):
    try:
        request = urllib.request.Request(url, headers=headers or {})
        opener = urllib.request.build_opener(NoRedirect)
        with opener.open(request, timeout=15) as response:
            if response.status != 200:
                raise GateError("registry request did not succeed")
            payload = response.read(4 * 1024 * 1024 + 1)
            if len(payload) > 4 * 1024 * 1024:
                raise GateError("registry response exceeds the size limit")
            return payload, response.headers
    except (OSError, urllib.error.URLError, http.client.HTTPException, ValueError):
        raise GateError("registry request failed") from None


def json_object(payload):
    try:
        value = json.loads(payload)
    except (ValueError, UnicodeError):
        raise GateError("invalid registry response") from None
    if not isinstance(value, dict):
        raise GateError("expected a registry object")
    return value


def verify_registry(pin):
    query = urllib.parse.urlencode(
        {"service": "ghcr.io", "scope": "repository:inspr-at/aeon:pull"}
    )
    payload, _ = registry_get(f"https://ghcr.io/token?{query}")
    token = json_object(payload).get("token")
    if (
        not isinstance(token, str) or not token
        or any(ord(char) < 33 or ord(char) > 126 for char in token)
    ):
        raise GateError("registry did not provide a usable pull credential")
    headers = {"Accept": ACCEPT, "Authorization": f"Bearer {token}"}
    # Check the tagged manifest AND the immutable digest reference. Hash the
    # actual bytes as well as checking the registry's declared digest.
    for reference in (pin["tag"], pin["digest"]):
        payload, response_headers = registry_get(
            f"https://ghcr.io/v2/inspr-at/aeon/manifests/{reference}", headers
        )
        actual = "sha256:" + hashlib.sha256(payload).hexdigest()
        if (
            actual != pin["digest"]
            or response_headers.get("Docker-Content-Digest") != pin["digest"]
        ):
            raise GateError("registry manifest does not equal the pinned digest")
        if json_object(payload).get("schemaVersion") != 2:
            raise GateError("registry response is not a v2 image manifest")


def advertised_refs(payload, allowed):
    try:
        lines = payload.decode("ascii").splitlines()
    except UnicodeError:
        raise GateError("git returned invalid release refs") from None
    refs = {}
    for line in lines:
        fields = line.split("\t")
        if (
            len(fields) != 2 or not SHA.fullmatch(fields[0])
            or fields[1] not in allowed or fields[1] in refs
        ):
            raise GateError("git returned invalid release refs")
        refs[fields[1]] = fields[0]
    return refs


def verify_tag(pin):
    if not re.fullmatch(r"[0-9]{12}\.0\.0", pin["version"]):
        raise GateError("invalid release tag version")
    tag = f"refs/tags/v{pin['version']}"
    main = "refs/heads/main"
    # Never persist a key beyond this verification or pass its value to Git.
    key = os.environ.pop("PAIMOS_DEPLOY_KEY", "")
    child_env = dict(os.environ)
    for name in (
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_REPLACE_REF_BASE", "GIT_NAMESPACE", "GIT_SHALLOW_FILE",
    ):
        child_env.pop(name, None)
    child_env.update(
        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
        GIT_CONFIG_COUNT="0", GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="false",
    )
    # tempfile picks the directory (CodeQL py/path-injection: no env-supplied path);
    # TemporaryDirectory is 0700 and removed on exit, the key file inside is 0600.
    with tempfile.TemporaryDirectory(prefix="aeon-pin-git-") as scratch:
        root = Path(scratch)
        root.chmod(0o700)
        remote = PUBLIC_REMOTE
        if key:
            key_file = root / "deploy-key"
            key_file.touch(mode=0o600)
            key_file.write_text(key + "\n")
            known_hosts = root / "known_hosts"
            known_hosts.write_text(GITHUB_HOST_KEY + "\n")
            child_env["GIT_SSH_COMMAND"] = shlex.join([
                "ssh", "-F", "/dev/null", "-i", str(key_file),
                "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
                "-o", "ConnectTimeout=15", "-o", "StrictHostKeyChecking=yes",
                "-o", f"UserKnownHostsFile={known_hosts}",
                "-o", "GlobalKnownHostsFile=/dev/null",
            ])
            remote = SSH_REMOTE
        else:
            # Forks/Dependabot may verify public releases without credentials.
            # No credential helper or interactive prompt may supply hidden auth.
            child_env["GIT_SSH_COMMAND"] = "false"
        key = ""
        git = ["git", "--no-replace-objects", "-c", "credential.helper=",
               "-c", "core.askPass="]

        def run(*args, timeout=20):
            return command(git + list(args), cwd=root, env=child_env, timeout=timeout)

        try:
            # Never read the checkout's local Git config: checkout may persist
            # a nixcfg-only HTTP Authorization header there.
            repository = root / "repository"
            run("init", "--bare", "--quiet", str(repository))
            git.extend(["-C", str(repository)])
            tags = advertised_refs(run("ls-remote", "--tags", remote, tag, tag + "^{}"),
                                   {tag, tag + "^{}"})
            heads = advertised_refs(run("ls-remote", "--heads", remote, main), {main})
            if tag not in tags or main not in heads:
                raise GateError("release tag or main is missing")
            # Blob-less, no checkout, no shallow boundary: the complete commit
            # graph is needed to reject off-main tags without false negatives.
            run("fetch", "--quiet", "--filter=blob:none", "--no-tags",
                "--no-write-fetch-head", remote,
                f"+{main}:refs/remotes/release/main", f"+{tag}:{tag}", timeout=120)
            fetched_tag = run("rev-parse", "--verify", tag).decode().strip()
            main_sha = run("rev-parse", "--verify", "refs/remotes/release/main^{commit}").decode().strip()
            tagged_sha = run("rev-parse", "--verify", tag + "^{commit}").decode().strip()
            if (
                fetched_tag != tags[tag] or main_sha != heads[main]
                or not SHA.fullmatch(tagged_sha)
                or tagged_sha != tags.get(tag + "^{}", tags[tag])
            ):
                raise GateError("release refs changed during verification")
            if run("merge-base", tagged_sha, main_sha).decode().strip() != tagged_sha:
                raise GateError("release tag commit is not on paimos main")
            return tagged_sha
        except GateError as error:
            # Keep all diagnostics value-free, including SSH errors.
            access = "check PAIMOS_DEPLOY_KEY read-only access" if remote == SSH_REMOTE else (
                "PAIMOS_DEPLOY_KEY is required if paimos is private; anonymous Git access failed"
            )
            raise GateError(f"{error}; {access}") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("classify", "verify"))
    parser.add_argument("--base", default=os.environ.get("BASE_SHA", ""))
    parser.add_argument("--head", default=os.environ.get("HEAD_SHA", ""))
    parser.add_argument("--repo", default=".")
    args = parser.parse_args()
    if args.mode == "classify":
        pin = classify(args.repo, args.base, args.head)
        # The workflow copies this exact line into $GITHUB_OUTPUT; the script
        # itself never opens a path taken from the environment.
        print(f"pin_only={'true' if pin else 'false'}")
        if pin:
            print("pharos_fast_lane=pin_only tests_ran=0")
        else:
            print("pharos_fast_lane=full_suite")
        return
    pin = changed_pin(args.repo, args.base, args.head)
    if not pin:
        print("aeon_pin_gate=not_applicable reason=no_aeon_pin_change")
        return
    public = pin["image"] == PUBLIC_IMAGE
    if public:
        verify_registry(pin)
    tagged_sha = verify_tag(pin)
    if not public:
        print("::warning::The Aeon pin names a private package. Its digest was not checked here: "
              "compare it with the published release by hand.")
        print(f"aeon_pin_gate=digest_not_checked reason=private_package image=ghcr.io/inspr-at/{pin['image']} "
              f"digest={pin['digest']} tag_commit={tagged_sha}")
        return
    # TODO(AEON-407): require gh attestation verify for the pinned digest with
    # inspr-at/paimos/.github/workflows/release.yml@refs/tags/v<version> identity.
    # Phase 0 explicitly defers this until the producer publishes attestations.
    print(f"aeon_pin_gate=verified digest={pin['digest']} tag_commit={tagged_sha}")
    print("attestation_verification=deferred dependency=AEON-407")


if __name__ == "__main__":
    try:
        main()
    except GateError as error:
        print(f"::error::{error}", file=sys.stderr)
        sys.exit(1)
