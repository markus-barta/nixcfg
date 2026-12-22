#!/usr/bin/env python3
"""Which containers still trust a root certificate that was withdrawn? (OPS-430)

Looks for the certificate itself, not its name: most images carry bundles without names.

Runs on a host, as root, and only reads:
  ssh HOST 'sudo python3 - [NAME...]' < scripts/container-root-check.py
It enters each container's file system from the host, so it needs no shell in there and sees
what the processes see, mounts included. One line per container:
  ok       nothing that a program reads by default holds it
  TRUSTS   the places that do
  PIP      only the copy inside pip, which pip uses while it installs packages
  UNKNOWN  something could not be read, and nothing was found elsewhere
Exit 1 if one trusts it (PIP too), 2 if one could not be checked.

Read: certificate files by name anywhere, all of /etc/ssl and /etc/pki, the files that SSL_CERT_FILE
and its like name, and the programs of the running processes, for lists compiled into them (Node.js).
A mounted folder with more than 50000 entries is data (a backup, the host's Nix store), and so is a
mounted file system of another container. They are left out and named on the line.
"""
import base64
import errno
import json
import os
import re
import stat
import subprocess
import sys

# emSign ECC Root CA - G3, withdrawn 2026-10. SHA-256 of the certificate:
# 86a1ecba089c4a8d3bbe2734c612ba341d813e043cf9e8a862cd5c57a36bbe6b
PEM = b"""
MIICTjCCAdOgAwIBAgIKPPYHqWhwDtqLhDAKBggqhkjOPQQDAzBrMQswCQYDVQQG
EwJJTjETMBEGA1UECxMKZW1TaWduIFBLSTElMCMGA1UEChMcZU11ZGhyYSBUZWNo
bm9sb2dpZXMgTGltaXRlZDEgMB4GA1UEAxMXZW1TaWduIEVDQyBSb290IENBIC0g
RzMwHhcNMTgwMjE4MTgzMDAwWhcNNDMwMjE4MTgzMDAwWjBrMQswCQYDVQQGEwJJ
TjETMBEGA1UECxMKZW1TaWduIFBLSTElMCMGA1UEChMcZU11ZGhyYSBUZWNobm9s
b2dpZXMgTGltaXRlZDEgMB4GA1UEAxMXZW1TaWduIEVDQyBSb290IENBIC0gRzMw
djAQBgcqhkjOPQIBBgUrgQQAIgNiAAQjpQy4LRL1KPOxst3iAhKAnjlfSU2fySU0
WXTsuwYc58Byr+iuL+FBVIcUqEqy6HyC5ltqtdyzdc6LBtCGI79G1Y4PPwT01xyS
fvalY8L1X44uT6EYGQIrMgqCZH0Wk9GjQjBAMB0GA1UdDgQWBBR8XQKEE9TMipuB
zhccLikenEhjQjAOBgNVHQ8BAf8EBAMCAQYwDwYDVR0TAQH/BAUwAwEB/zAKBggq
hkjOPQQDAwNpADBmAjEAvvNhzwIQHWSVB7gYboiFBS+DCBeQyh+KTOgNG3qxrdWB
CUfvO6wIBHxcmbHtRwfSAjEAnbpV/KlK6O3t5nYBQnvI+GDZjVGLVTv7jHvrZQnD
+JbNR6iC8hZVdyR+EhCVBCyj
"""
BLANKS = b" \t\r\n"
TEXT = PEM.translate(None, BLANKS)
DER = base64.b64decode(TEXT)
# Its public key: also in lists that hold only name and key, as programs in Rust do.
KEY = DER[DER.index(bytes.fromhex("2b81040022036200")) + 8 :][:97]

BY_NAME = re.compile(r"\.(pem|crt|cer|jks|keystore|truststore)$|^cacerts$|ca-?(bundle|cert)|^[0-9a-f]{8}\.\d+$", re.I)
ALL_BELOW = re.compile(r"^/etc/(ssl|pki)/|^/usr/(lib|local)/ssl/")
# What update-ca-certificates and its like build the bundles from. No program reads it by itself.
# An image made with Nix keeps the bundle in its store and links to it from /etc/ssl/certs.
SOURCES = re.compile(r"^/usr/(local/)?share/(ca-certificates|pki)/|^/etc/pki/ca-trust/source/|^/nix/store/[^/]+-nss-cacert-")
PIP = re.compile(r"/pip/_vendor/certifi/")
SKIP = {"/proc", "/sys", "/dev", "/run", "/var/run"}
MOST_ENTRIES = 50_000
LARGEST = 32 << 20
GO = b"\xff Go buildinf:"  # in every program made with Go
FILE_VARIABLES = ("SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "PIP_CERT", "GIT_SSL_CAINFO", "AWS_CA_BUNDLE")
# Not there, or a link that leads nowhere: no program can read it either.
ABSENT = (errno.ENOENT, errno.ENOTDIR, errno.ELOOP)


def holds(data):
    return KEY in data or TEXT in data.translate(None, BLANKS)


class Scan:
    """What one container's file system holds. `top` is "/" after chroot, a folder in the test."""

    def __init__(self, top="/", mounts=()):  # mounts: (path, file system)
        self.top, self.places, self.stored, self.problems, self.left_out, self.seen, self.known = top, [], [], [], [], 0, {}
        self.mounts = {m: kind for m, kind in mounts if m != "/" and not any(m == s or m.startswith(s + "/") for s in SKIP)}

    def failed(self, path, error):
        if error.errno not in ABSENT:
            self.problems.append(f"{path} ({error.strerror})")

    def look(self, path, stored=False):
        """Read one file, links followed; the same file under a second name is not read again."""
        real = os.path.join(self.top, path.lstrip("/"))
        try:
            info = os.stat(real)
            if not stat.S_ISREG(info.st_mode):
                return
            key = (info.st_dev, info.st_ino)
            if key not in self.known:
                if info.st_size > LARGEST:
                    self.problems.append(f"{path} (larger than {LARGEST >> 20} MB)")
                    return
                with open(real, "rb") as file:
                    data = file.read()
                self.known[key] = holds(data)
                self.seen += b"BEGIN CERTIFICATE" in data or path.endswith("/cacerts")
        except OSError as error:
            self.failed(path, error)
            return
        if self.known[key]:
            (self.stored if stored else self.places).append(path)

    def walk(self):
        self.tree("/")
        for mount, kind in sorted(self.mounts.items()):
            if any(mount.startswith(m + "/") for m in self.left_out):
                continue
            if kind == "overlay":
                self.left_out.append(mount)
                continue
            before = len(self.places), len(self.stored), len(self.problems)
            if not self.tree(mount, None if ALL_BELOW.search(mount + "/") else MOST_ENTRIES):
                del self.places[before[0] :], self.stored[before[1] :], self.problems[before[2] :]
                self.left_out.append(mount)

    def tree(self, start, most=None):
        """One mount without those below it. False if it has more entries than `most`."""
        entries = 0
        for folder, folders, files in os.walk(os.path.join(self.top, start.lstrip("/")), onerror=lambda e: self.failed(self.inside(e.filename), e)):
            here = self.inside(folder)
            entries += len(folders) + len(files)
            if most is not None and entries > most:
                return False
            folders[:] = sorted(f for f in folders if os.path.join(here, f) not in SKIP | self.mounts.keys())
            for name in sorted(files):
                path = os.path.join(here, name)
                if BY_NAME.search(name) or ALL_BELOW.search(path):
                    self.look(path, stored=bool(SOURCES.search(path)))
        return True

    def inside(self, real):
        return os.path.normpath("/" + os.path.relpath(real, self.top))

    def named(self, path):
        """A file or folder that a variable names; it may lie outside of what walk() reads."""
        real = os.path.join(self.top, path.lstrip("/"))
        if os.path.isdir(real):
            try:
                names = sorted(os.listdir(real))
            except OSError as error:
                return self.failed(path, error)
            for name in names:
                self.look(os.path.join(path, name))
        else:
            self.look(path)

    def result(self):
        return {"places": self.places, "stored": self.stored, "problems": self.problems, "left_out": self.left_out, "seen": self.seen}


def programs(processes):
    """Programs with the certificate compiled in. `processes`: (executable, arguments, variables)."""
    places, fallbacks, problems, known = [], [], [], {}
    for executable, arguments, variables in processes:
        # Node.js leaves its own list alone when it is told to use OpenSSL's.
        if "--use-openssl-ca" in arguments + variables.get("NODE_OPTIONS", "").split():
            continue
        try:
            info = os.stat(executable)
            key = (info.st_dev, info.st_ino)
            if key not in known:
                with open(executable, "rb") as file:
                    data = file.read()
                known[key] = holds(data), GO in data
            name = "the program " + os.path.basename(os.path.realpath(executable) if not executable.startswith("/proc/") else os.readlink(executable))
            compiled, go = known[key]
            # Go uses a compiled-in list only where the system has none, or when told to.
            if compiled and go and "x509usefallbackroots=1" not in variables.get("GODEBUG", ""):
                fallbacks.append(name)
            elif compiled:
                places.append(name)
        except OSError as error:
            if error.errno not in ABSENT:
                problems.append(f"a running program ({error.strerror})")
    return {"places": places, "fallbacks": fallbacks, "problems": problems}


def shorter(places):
    """Several files of one folder as one entry."""
    folders = {}
    for place in places:
        folders.setdefault(os.path.dirname(place), []).append(place)
    return ", ".join(f"{folder}/ ({len(files)} files)" if folder and len(files) > 1 else ", ".join(files) for folder, files in folders.items())


def verdict(container, result):
    places = list(dict.fromkeys(result["places"]))
    shown = shorter(places)
    notes = [f"not searched: {', '.join(result['left_out'])}"] if result["left_out"] else []
    if places:
        code, word = 1, f"{'PIP' if all(PIP.search(p) for p in places) else 'TRUSTS'}: {shown}"
    elif result["problems"]:
        code, word = 2, "UNKNOWN"
    else:
        code, word = 0, "ok"
        notes += [] if result["seen"] else ["no root certificates found"]
        notes += ["only among the sources of its bundles"] if result["stored"] else []
    if result["problems"]:
        notes.insert(0, f"could not read {', '.join(result['problems'][:3])}")
    return code, f"{container} {word}" + (f" ({'; '.join(notes)})" if notes else "")


def processes(container):
    out = subprocess.run(["docker", "top", container, "-eo", "pid"], capture_output=True, text=True, check=True).stdout.split()[1:]
    found = []
    for pid in out:
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as file:
                arguments = file.read().decode(errors="replace").split("\0")
            with open(f"/proc/{pid}/environ", "rb") as file:
                entries = [e.split("=", 1) for e in file.read().decode(errors="replace").split("\0") if "=" in e]
        except (FileNotFoundError, ProcessLookupError):
            continue  # ended in the meantime, for example a health check
        # Only these variables are kept; none of their values is printed.
        found.append((pid, arguments, {k: v for k, v in entries if k in (*FILE_VARIABLES, "NODE_OPTIONS", "GODEBUG")}))
    return found


def mounts(pid):
    """Mount points as the container sees them, with their file systems."""
    with open(f"/proc/{pid}/mountinfo") as file:
        lines = [line.split() for line in file]
    return [(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), line[4]), line[line.index("-") + 1]) for line in lines]


def inside(pid, paths):
    """Scan from a child that has the container's root as its own, so links lead where they lead in there."""
    points = mounts(pid)
    reader, writer = os.pipe()
    child = os.fork()
    if child == 0:
        try:
            os.close(reader)
            os.chroot(f"/proc/{pid}/root")
            os.chdir("/")
            scan = Scan(mounts=points)
            scan.walk()
            for path in paths:
                scan.named(path)
            with os.fdopen(writer, "w") as file:
                json.dump(scan.result(), file)
            os._exit(0)
        except BaseException as error:  # the parent reports it; nothing may pass as "nothing found"
            os.write(2, f"{type(error).__name__}: {error}\n".encode())
            os._exit(1)
    os.close(writer)
    with os.fdopen(reader) as file:
        text = file.read()
    if os.waitpid(child, 0)[1] != 0:
        raise OSError(errno.EIO, "the scan inside the container failed")
    return json.loads(text)


def check(container):
    try:
        running = processes(container)
        if not running:
            return 2, f"{container} UNKNOWN: no process found"
        paths = sorted({p for _, _, variables in running for k in FILE_VARIABLES if k in variables for p in variables[k].split(":") if p})
        result = inside(running[0][0], paths)
        compiled = programs([(f"/proc/{pid}/exe", arguments, variables) for pid, arguments, variables in running])
    except (OSError, subprocess.CalledProcessError) as error:
        return 2, f"{container} UNKNOWN: {getattr(error, 'strerror', None) or 'docker does not list its processes'}"
    result["places"] += compiled["places"] + (compiled["fallbacks"] if not result["seen"] else [])
    result["problems"] += compiled["problems"]
    return verdict(container, result)


def main(names):
    if os.geteuid() != 0:
        sys.exit("run it as root: it reads the containers' files from the host")
    os.nice(19)
    if not names:
        names = sorted(subprocess.run(["docker", "container", "ls", "--format", "{{.Names}}"], capture_output=True, text=True, check=True).stdout.split())
        if not names:
            print("no running containers", file=sys.stderr)
            return 2
    codes = set()
    for name in names:
        code, line = check(name)
        codes.add(code)
        print(line, flush=True)
    return 1 if 1 in codes else 2 if 2 in codes else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
