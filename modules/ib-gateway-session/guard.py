#!/usr/bin/env python3
"""Kill ib-gateway on the first halt line of its output — OPS-1127.

IBC submits a rejected password again within seconds, so this process follows
the container for as long as it runs and kills it before it does anything else.
It talks to the Docker socket itself: no child process, no disk, no log driver
(hsb0 logs to journald, which drops lines in a flood). `attach` connects to the
live output first and then replays the log, so a reconnect leaves no gap.
Keep it tiny: the supervisor does everything that can wait.
"""

import json
import os
import socket
import sys
import time
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))

from login_patterns import halt_reason  # noqa: E402

CONTAINER = "ib-gateway"
DOCKER_SOCKET = os.environ.get("IBGSS_DOCKER_SOCKET", "/run/docker.sock")
HEARTBEAT = Path(os.environ.get("IBGSS_GUARD_HEARTBEAT", "/run/ib-gateway-guard/alive"))
# The first one is in memory and survives a full disk, the second one a reboot.
MARKERS = os.environ.get(
    "IBGSS_GUARD_MARKERS", "/run/ib-gateway-guard/halt.json:/var/lib/ib-gateway-session/guard-halt.json"
).split(":")


def request(method: str, path: str, timeout: float) -> tuple[socket.socket, int, bytes]:
    """HTTP/1.0, so that a body simply ends with the connection. Returns the start of the body too."""
    link = socket.socket(socket.AF_UNIX)
    try:
        link.settimeout(timeout)
        link.connect(DOCKER_SOCKET)
        link.sendall(f"{method} {path} HTTP/1.0\r\nHost: docker\r\nContent-Length: 0\r\n\r\n".encode())
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = link.recv(65536)
            if not chunk:
                raise ConnectionError("no reply")
            data += chunk
        head, _, rest = data.partition(b"\r\n\r\n")
        return link, int(head.split()[1]), rest
    except BaseException:
        link.close()
        raise


def running_container() -> str | None:
    link, status, body = request(
        "GET", "/containers/json?filters=" + quote(json.dumps({"name": [f"^{CONTAINER}$"]})), 2
    )
    with link:
        while chunk := link.recv(65536):
            body += chunk
    if status != 200:
        raise ConnectionError(f"list {status}")
    found = json.loads(body)
    return found[0]["Id"] if found else None


def beat() -> None:
    """Fresh only while Docker answers and this loop runs. The supervisor starts nothing without it."""
    try:
        HEARTBEAT.touch()
    except OSError:
        pass


def follow(container: str) -> str | None:
    """Read the output until it ends or a halt line appears; return the reason for the kill."""
    link, status, data = request(
        "POST", f"/containers/{container}/attach?logs=1&stream=1&stdout=1&stderr=1", 5
    )
    with link:
        if status not in (101, 200):
            raise ConnectionError(f"attach {status}")
        link.settimeout(1)
        rest: dict[int, str] = {}
        beaten = 0.0
        while True:
            # Frames of the attach stream: one byte stdout/stderr, three zero bytes, length, payload.
            start = 0
            while len(data) >= start + 8:
                end = start + 8 + int.from_bytes(data[start + 4 : start + 8], "big")
                if len(data) < end:
                    break
                source = data[start]
                text = rest.get(source, "") + data[start + 8 : end].decode("utf-8", "replace")
                reason = halt_reason(text)
                if reason:
                    return reason
                rest[source] = text.rpartition("\n")[2][-4096:]
                start = end
            data = data[start:]
            if time.monotonic() - beaten >= 1:
                beat()
                beaten = time.monotonic()
            try:
                chunk = link.recv(65536)
            except TimeoutError:
                # Silence: is it still the running container, and does Docker still answer?
                if running_container() != container:
                    return None
                continue
            if not chunk:
                return None
            data += chunk


def kill(container: str) -> None:
    while True:
        try:
            link, status, _ = request("POST", f"/containers/{container}/kill", 5)
            link.close()
            if status in (204, 404, 409):  # killed, gone, not running
                return
        except OSError:
            pass
        time.sleep(0.2)


def write_marker(path: str, marker: dict) -> None:
    temporary = path + ".new"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(marker, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def main() -> None:
    unwritten: dict[str, dict] = {}
    lost = False
    while True:
        for path, marker in list(unwritten.items()):
            try:
                write_marker(path, marker)
                del unwritten[path]
            except OSError:
                pass  # a full disk; kept and tried again every second
        try:
            container = running_container()
            beat()
            if lost:
                print("Docker answers again", flush=True)
                lost = False
            if container is None:
                time.sleep(1)
                continue
            reason = follow(container)
            if reason:
                seen = time.time()
                kill(container)
                done = time.time()
                unwritten = {path: {"at": seen, "reason": reason} for path in MARKERS}
                print(f"killed {CONTAINER} {done - seen:.3f} s after a halt line: {reason}", flush=True)
        except (OSError, ValueError, LookupError) as error:
            if not lost:
                print(f"Docker stream lost: {type(error).__name__}", flush=True)
                lost = True
            time.sleep(0.3)


if __name__ == "__main__":
    main()
