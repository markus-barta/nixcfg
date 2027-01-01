#!/usr/bin/env bash
set -euo pipefail

# Guard: macOS ships bash 3.2, where `set -e` does NOT abort on a failing
# bare `[[ ]]` — this script would report a FALSE PASS. CI runs bash 5.
if [ "${BASH_VERSINFO[0]}" -lt 4 ]; then
  printf '%s: bash %s is too old -- set -e does not abort on a failing [[ ]], so this test would FALSELY PASS. Run under bash 5: nix run nixpkgs#bash -- %s\n' \
    "${0##*/}" "$BASH_VERSION" "$0" >&2
  exit 2
fi

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
helper="${repo}/modules/shared/compose-stack/update-transaction.sh"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

expected_a="${work}/generation-a.yml"
expected_b="${work}/generation-b.yml"
active="${work}/active.yml"
lock="${work}/compose.lock"
log="${work}/compose.log"
fake_compose="${work}/docker-compose"
project_dir="${work}/project directory"

touch "$expected_a" "$expected_b" "$log"
mkdir "$project_dir"
ln -s "$expected_a" "$active"

cat >"$fake_compose" <<'EOF'
#!/usr/bin/env bash
{
  printf '%s' "$1"
  shift
  for arg in "$@"; do printf '|%s' "$arg"; done
  printf '\n'
} >>"$COMPOSE_LOG"
if flock -n "$COMPOSE_LOCK" true; then
  echo "compose command ran without the transaction lock" >&2
  exit 99
fi
if [[ "$*" == *"pull --quiet"* && -n "${ADVANCE_TO:-}" ]]; then
  ln -sfn "$ADVANCE_TO" "$ACTIVE_COMPOSE"
fi
if [[ "$*" == *"pull --quiet"* && -n "${DEPLOY_STARTS:-}" ]]; then
  cp "$DEPLOY_STARTS" "$COMPOSE_UPDATE_LOCK_TABLE"
fi
if [[ -n "${FAIL_ON:-}" && "$*" == *"$FAIL_ON"* ]]; then
  printf '%s\n' "$FAIL_TEXT" >&2
  exit "${FAIL_STATUS:-18}"
fi
EOF
chmod +x "$fake_compose"

# The packaged transaction finds registry-attempt on its PATH.
mkdir "${work}/bin"
printf '#!%s\nexec %q %q "$@"\n' "$BASH" "$BASH" "${helper%/*}/registry-attempt.sh" >"${work}/bin/registry-attempt"
chmod +x "${work}/bin/registry-attempt"
export PATH="${work}/bin:${PATH}"

export COMPOSE_LOG="$log" COMPOSE_LOCK="$lock" ACTIVE_COMPOSE="$active"

# systemd passes the unit's StateDirectory like this (OPS-789).
export STATE_DIRECTORY="${work}/state"
mkdir "$STATE_DIRECTORY"
stamp="${STATE_DIRECTORY}/registry-unreachable"

# A normal current-generation update preserves every compose argument and
# performs one pull followed by one converge under the transaction.
bash "$helper" "$active" "$expected_a" "$lock" 5 "$fake_compose" \
  "project name" "$project_dir" targets service-a service-b
mapfile -t calls <"$log"
[[ ${#calls[@]} -eq 2 ]]
[[ "${calls[0]}" == "-p|project name|-f|${expected_a}|--project-directory|${project_dir}|pull|--quiet|service-a|service-b" ]]
[[ "${calls[1]}" == "-p|project name|-f|${expected_a}|--project-directory|${project_dir}|up|-d|--pull|never" ]]

# No eligible pull targets still converges the whole stack without pulling.
: >"$log"
bash "$helper" "$active" "$expected_a" "$lock" 5 "$fake_compose" \
  project "" none
mapfile -t calls <"$log"
[[ ${#calls[@]} -eq 1 ]]
[[ "${calls[0]}" == "-p|project|-f|${expected_a}|up|-d|--pull|never" ]]

# Hosts without exclusions retain untargeted pull and their existing up policy.
: >"$log"
bash "$helper" "$active" "$expected_a" "$lock" 5 "$fake_compose" \
  project "" all
mapfile -t calls <"$log"
[[ ${#calls[@]} -eq 2 ]]
[[ "${calls[0]}" == "-p|project|-f|${expected_a}|pull|--quiet" ]]
[[ "${calls[1]}" == "-p|project|-f|${expected_a}|up|-d" ]]

# Reproduce NIX-495: activation advances /etc while the old generation pulls.
# The second guard must refuse the stale `up`, leaving the new reconcile as the
# only process allowed to converge after it acquires this same lock.
: >"$log"
ln -sfn "$expected_a" "$active"
export ADVANCE_TO="$expected_b"
bash "$helper" "$active" "$expected_a" "$lock" 5 "$fake_compose" \
  project "" all
mapfile -t calls <"$log"
[[ ${#calls[@]} -eq 1 ]]
[[ "${calls[0]}" == "-p|project|-f|${expected_a}|pull|--quiet" ]]

# A generation already stale before lock acquisition performs no compose work.
: >"$log"
unset ADVANCE_TO
bash "$helper" "$active" "$expected_a" "$lock" 5 "$fake_compose" \
  project "" all
[[ ! -s "$log" ]]

# Missing active-generation evidence is an error rather than a silent skip.
if bash "$helper" "${work}/missing.yml" "$expected_a" "$lock" 5 \
  "$fake_compose" project "" none 2>/dev/null; then
  echo "FAIL: missing active compose file was accepted" >&2
  exit 1
fi

# --- OPS-789: no update during a switch or deploy ------------------------------
ln -sfn "$expected_a" "$active"
deploy_lock="${work}/deploy.lock"
held="${work}/locks.held"
free="${work}/locks.free"
table="${work}/locks"
touch "$deploy_lock"
python3 - "$deploy_lock" "$held" "$free" <<'PY'
import os, sys
lock, held, free = sys.argv[1:]
st = os.stat(lock)
device = f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}"
row = "1: FLOCK  ADVISORY  WRITE 4242 {}:{} 0 EOF\n"
with open(held, "w") as out:
    out.write(row.format(device, st.st_ino))
# Same device, and inode numbers that only start or end like ours.
with open(free, "w") as out:
    out.write(row.format(device, f"{st.st_ino}0") + row.format(device, f"1{st.st_ino}"))
PY
run_update() {
  : >"$log"
  status=0
  output="$(bash "$helper" "$active" "$expected_a" "$lock" 5 "$fake_compose" project "" all 2>&1)" || status=$?
  mapfile -t calls <"$log"
}
export COMPOSE_UPDATE_LOCK_TABLE="$table"
export COMPOSE_UPDATE_DEPLOY_LOCKS="${work}/absent.lock:${deploy_lock}"

# Held: exit 0 with the reason, and no compose command at all.
cp "$held" "$table"
run_update
[[ $status -eq 0 && ${#calls[@]} -eq 0 ]]
[[ "$output" == "compose update skipped: a switch or deploy is running (${deploy_lock} is held)" ]]

# Free: the normal pull and converge.
cp "$free" "$table"
run_update
[[ $status -eq 0 && ${#calls[@]} -eq 2 ]]

# A deploy that starts while images are pulled still prevents the converge.
export DEPLOY_STARTS="$held"
run_update
unset DEPLOY_STARTS
[[ $status -eq 0 && ${#calls[@]} -eq 1 && "${calls[0]}" == *"|pull|--quiet" ]]
[[ "$output" == *"a switch or deploy is running"* ]]

# An unreadable lock table is an error, not "no deploy".
export COMPOSE_UPDATE_LOCK_TABLE="${work}/no-such-table"
run_update
[[ $status -ne 0 && ${#calls[@]} -eq 0 ]]

# The kernel's own table. The lock was taken by a flock process that has already exited and
# lives on in this shell's descriptor, as with scripts/hsb0-deploy-lock.sh.
unset COMPOSE_UPDATE_LOCK_TABLE
if [[ -r /proc/locks ]]; then
  exec 8<"$deploy_lock"
  flock -n 8
  run_update
  [[ $status -eq 0 && ${#calls[@]} -eq 0 && "$output" == *"is held)" ]]
  exec 8<&-
  run_update
  [[ $status -eq 0 && ${#calls[@]} -eq 2 ]]
else
  echo "T59 SKIP: no /proc/locks on this system; the real lock table was not read"
fi
unset COMPOSE_UPDATE_DEPLOY_LOCKS

# --- OPS-789: an unreachable registry skips, every other error fails -----------
hub='Get "https://registry-1.docker.io/v2/": '
head='failed to resolve reference "docker.io/library/redis:7": failed to do request: Head "https://registry-1.docker.io/v2/library/redis/manifests/7": '
daemon='Error response from daemon: '
unreachable=(
  "${daemon}${hub}net/http: request canceled while waiting for connection (Client.Timeout exceeded while awaiting headers)"
  "${daemon}${hub}net/http: request canceled (Client.Timeout exceeded while awaiting headers)"
  "${daemon}${hub}context deadline exceeded"
  "${daemon}${hub}context deadline exceeded (Client.Timeout exceeded while awaiting headers)"
  "${daemon}${hub}net/http: TLS handshake timeout"
  "${daemon}${head}dial tcp 192.0.2.1:443: i/o timeout"
  "${daemon}${head}dial tcp 192.0.2.1:443: connect: connection refused"
  "${daemon}${head}dial tcp [2001:db8::1]:443: connect: network is unreachable"
  "${daemon}${head}dial tcp 192.0.2.1:443: connect: no route to host"
  "${daemon}${hub}dial tcp: lookup registry-1.docker.io on 127.0.0.1:53: read udp 127.0.0.1:4321->127.0.0.1:53: i/o timeout"
  "${daemon}${hub}dial tcp: lookup registry-1.docker.io on 127.0.0.1:53: server misbehaving"
  "${daemon}${hub}dial tcp: lookup registry-1.docker.io: Temporary failure in name resolution"
  "${daemon}failed to authorize: failed to fetch anonymous token: Get \"https://auth.docker.io/token?service=registry.docker.io\": dial tcp 192.0.2.1:443: i/o timeout"
  "failed to copy: read tcp 192.0.2.2:4321->192.0.2.1:443: read: connection timed out"
)
real_errors=(
  "${daemon}pull access denied for minio/minio, repository does not exist or may require 'docker login'"
  "${daemon}${hub}denied: denied"
  "${daemon}${hub}unauthorized: incorrect username or password"
  "${daemon}manifest for redis:nope not found: manifest unknown: manifest unknown"
  "${daemon}toomanyrequests: You have reached your unauthenticated pull rate limit."
  "${daemon}received unexpected HTTP status: 503 Service Unavailable"
  "${daemon}${hub}dial tcp: lookup registry-1.docker.example on 127.0.0.1:53: no such host"
  "${daemon}${hub}tls: failed to verify certificate: x509: certificate has expired or is not yet valid"
  "${daemon}${hub}read tcp 192.0.2.2:4321->192.0.2.1:443: read: connection reset by peer"
  "${daemon}Get \"http://192.0.2.1:5000/v2/\": dial tcp 192.0.2.1:5000: connect: connection refused"
  "failed to register layer: write /usr/lib/libfoo.so: no space left on device"
  "failed to copy: unexpected EOF"
  "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?"
  "error during connect: Get \"http://%2Fvar%2Frun%2Fdocker.sock/v1.52/images/json\": context deadline exceeded"
  "yaml: line 3: mapping values are not allowed in this context"
  ""
  # One real error next to a timeout is a real error.
  "${daemon}${hub}context deadline exceeded"$'\n'"${daemon}pull access denied for minio/minio"
  "${daemon}${hub}context deadline exceeded: pull access denied for minio/minio"
)
progress=$'time="2026-11-30T07:51:51+01:00" level=warning msg="The \\"X\\" variable is not set. Defaulting to a blank string."\n Image redis:7 Pulling \n Image nginx:1 Pulled \n ncps Skipped No image to be pulled\n Image db:18 Interrupted \n'
export FAIL_ON="pull --quiet"
for text in "${unreachable[@]}"; do
  rm -f "$stamp"
  # Compose prints a progress event for the failed image and then the error itself.
  export FAIL_TEXT="${progress} Image redis:7 Error ${text#"$daemon"}"$'\n'"$text"
  run_update
  [[ $status -eq 0 && ${#calls[@]} -eq 1 ]] || {
    echo "FAIL: not treated as an unreachable registry: $text" >&2
    exit 1
  }
  [[ "$output" == "$FAIL_TEXT"$'\n'"compose update skipped: registry not reachable, no container was changed;"* ]]
done
rm -f "$stamp"
for text in "${real_errors[@]}"; do
  export FAIL_TEXT="${progress}${text}"
  run_update
  [[ $status -eq 18 && ${#calls[@]} -eq 1 && "$output" != *skipped* ]] || {
    echo "FAIL: real pull error hidden or changed (status $status): $text" >&2
    exit 1
  }
done

# A command's own status 75 is not the "unreachable" signal.
export FAIL_STATUS=75
run_update
unset FAIL_STATUS
[[ $status -eq 1 && ${#calls[@]} -eq 1 && "$output" != *skipped* && ! -e "$stamp" ]]

# One skip is allowed; the registry must answer in the next run or the unit fails, every time.
export FAIL_TEXT="${unreachable[0]}"
run_update
[[ $status -eq 0 && -e "$stamp" ]]
for _ in second third; do
  run_update
  [[ $status -eq 1 && ${#calls[@]} -eq 1 && -e "$stamp" ]]
  [[ "$output" == *"compose update failed: registry not reachable in two or more runs in a row"* ]]
done

# The unit's registry login left its marker: same rule, same stamp, and no pull is tried.
export DOCKER_CONFIG="${work}/docker-auth"
mkdir "$DOCKER_CONFIG"
touch "${DOCKER_CONFIG}/registry-unreachable"
run_update
[[ $status -eq 1 && ${#calls[@]} -eq 0 && "$output" == "compose update failed: "* ]]
rm -f "$stamp"
run_update
[[ $status -eq 0 && ${#calls[@]} -eq 0 && -e "$stamp" && "$output" == "compose update skipped: registry not reachable"* ]]

# A skip for a deploy neither sets nor clears the stamp.
export COMPOSE_UPDATE_DEPLOY_LOCKS="$deploy_lock" COMPOSE_UPDATE_LOCK_TABLE="$held"
run_update
[[ $status -eq 0 && "$output" == *"a switch or deploy is running"* && -e "$stamp" ]]
rm -f "$stamp"
run_update
[[ $status -eq 0 && "$output" == *"a switch or deploy is running"* && ! -e "$stamp" ]]
unset COMPOSE_UPDATE_DEPLOY_LOCKS COMPOSE_UPDATE_LOCK_TABLE DOCKER_CONFIG

# A run that gets through the pull clears it, so a later outage may skip once again.
touch "$stamp"
unset FAIL_ON
run_update
[[ $status -eq 0 && ${#calls[@]} -eq 2 && ! -e "$stamp" ]]

# Once converging has started, even an unreachable registry is a failure.
export FAIL_ON="up -d" FAIL_TEXT="${unreachable[0]}"
run_update
[[ $status -eq 18 && ${#calls[@]} -eq 2 && "$output" != *skipped* ]]
unset FAIL_ON FAIL_TEXT

echo "T59 compose update generation guard OK"

# --- OPS-1191: checkpoint only services whose image changed -------------------
export BEFORE_FIXTURE=$work/before
mkdir "$BEFORE_FIXTURE"
before=$work/bin/container-before
before_update=$work/bin/compose-before-update
before_compose=$work/bin/compose-fixture

printf '#!%s\nsettings=%q\n' "$BASH" "$BEFORE_FIXTURE/settings" >"$before"
cat "${helper%/*}/container-before.sh" >>"$before"
printf '#!%s\nexec %q update "$@"\n' "$BASH" "$before" >"$before_update"
printf '#!%s\nprintf "0\\n"\n' "$BASH" >"$work/bin/id"
cat >"$work/bin/docker" <<'PY'
#!/usr/bin/env python3
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

case = Path(os.environ["BEFORE_CASE"])
state = case / "docker.json"
data = json.loads(state.read_text())
args = sys.argv[1:]
command = Path(sys.argv[0]).name
scenario = os.environ.get("BEFORE_SCENARIO", "")
source = case / "data with spaces"
volume = case / "volume"
mounts = [{"Type": "bind", "Source": str(source), "RW": True},
          {"Type": "volume", "Source": str(volume), "Name": "fixture_db", "RW": True},
          {"Type": "bind", "Source": str(case / "readonly"), "RW": False},
          {"Type": "bind", "Source": str(case / "shared"), "RW": True}]

def log(line):
    with (case / "calls").open("a") as out:
        print(line, file=out)

def save():
    state.write_text(json.dumps(data))

def image(ref):
    return data["tags"].get(ref, "")

if command == "compose-fixture":
    log("compose " + " ".join(args))
    if "pull" in args and scenario != "same":
        data["tags"]["db:latest"] = "sha256:new"
        if scenario in ("fail", "slow", "missing", "busy"):
            data["tags"]["web:latest"] = "sha256:webnew"
        save()
    elif "config" in args:
        print(json.dumps({"services": {
            "db": {"image": "db:latest"}, "web": {"image": "web:latest"},
            "restic-cron-hetzner": {"volumes": [
                {"type": "bind", "source": str(case), "target": "/backup/fixture", "read_only": True},
                {"type": "bind", "source": str(source), "target": "/backup/data", "read_only": True},
            ]}}, "volumes": {"db": {"name": "fixture_db"}}}))
    elif "stop" in args:
        data["running"][args[-1]] = False
        save()
    elif "up" in args:
        try:
            overrides = json.loads(Path(args[args.index("up") - 1]).read_text())["services"]
        except (ValueError, KeyError, json.JSONDecodeError):
            overrides = {}
        selected = [args[-1]] if "--no-deps" in args else list(data["running"])
        for name in selected:
            ref = overrides.get(name, {}).get("image", name + ":latest")
            data["images"][name] = image(ref)
            assert data["images"][name], ref
            data["running"][name] = True
        save()
        if "--wait" in args:
            log("health check " + selected[0])
elif command == "restic-fixture":
    log("restic " + " ".join(args))
    if args[0] == "idle":
        sys.exit(75 if scenario == "busy" else 0)
    if args[0] == "cancel":
        sys.exit(0)
    if args[0] == "snapshots":
        print('[{"id":"0123456789abcdef"}]')
    elif args[0] == "restore":
        target = case / "state/restore" / Path(args[-1]).name
        for folder in ("data", "fixture/volume"):
            restored = target / "backup" / folder
            restored.mkdir(parents=True)
            (restored / "value").write_text("before")
    else:
        assert args == ["sh", "/usr/local/bin/run_backup.sh", "db"], args
        assert set(sys.stdin.buffer.read().split(b"\0")) == {b"/backup/data", b"/backup/fixture/volume", b""}
        assert not data["running"]["db"]
        if scenario == "slow":
            time.sleep(20)
        if scenario == "fail":
            sys.exit(3)
        print('{"message_type":"summary","snapshot_id":"0123456789abcdef"}')
elif args[0] == "ps":
    if any("service=restic-cron-hetzner" in a for a in args):
        if scenario != "missing":
            print("restic")
    else:
        for name, running in data["running"].items():
            if (running or "-a" in args) and (len(args) == 3 or any("service=" + name == a.split("compose.")[-1] for a in args)):
                print(name)
elif args[0] == "inspect":
    for name in args[args.index("--format") + 2:]:
        print(json.dumps({"id": name, "name": name + ":latest", "image": data["images"][name],
                          "project": "fixture", "service": name, "oneoff": "False",
                          "mounts": mounts if name == "db" else [mounts[-1]]}))
elif args[:2] == ["image", "inspect"]:
    ref = args[-1]
    if ".RepoDigests" in args[-2]:
        print(json.dumps(["db@" + ref]))
    else:
        found = image(ref)
        if found:
            print(found)
        else:
            sys.exit(1)
elif args[:2] == ["image", "tag"]:
    data["tags"][args[-1]] = args[-2]
    save()
elif args[:2] == ["image", "rm"]:
    data["tags"].pop(args[-1], None)
    save()
elif args[:2] == ["image", "prune"]:
    # A default prune removes only untagged images without a container.
    protected = set(data["images"].values()) | {
        value for tag, value in data["tags"].items() if "@" not in tag
    }
    data["tags"] = {tag: value for tag, value in data["tags"].items() if value in protected}
    save()
elif args[0] in ("stop", "start"):
    log("docker " + " ".join(args))
    for name in args[1:]:
        data["running"][name] = args[0] == "start"
    save()
    if args[0] == "stop" and scenario == "killed":
        os.kill(os.getppid(), signal.SIGKILL)
elif args[0] == "exec":
    env = [args[i + 1] for i, arg in enumerate(args) if arg == "-e"]
    timeout = int(next(item.split("=")[1] for item in env if item.startswith("COMPOSE_BEFORE_TIMEOUT=")))
    cmd = args[args.index("restic") + 1:]
    if cmd[0].endswith("compose-before-restic"):
        cmd = cmd[1:]
    sys.exit(subprocess.call(["timeout", str(timeout), "restic-fixture", *cmd]))
else:
    raise AssertionError(args)
PY
ln -s docker "$before_compose"
ln -s docker "$work/bin/restic-fixture"
chmod +x "$before" "$before_update" "$work/bin/docker" "$work/bin/id"

before_case() {
  export BEFORE_SCENARIO=$1 BEFORE_CASE=$BEFORE_FIXTURE/$1
  export STATE_DIRECTORY=$BEFORE_CASE/state
  mkdir -p "$STATE_DIRECTORY/restore" "$BEFORE_CASE/"{readonly,shared,volume,"data with spaces"}
  printf 'current' >"$BEFORE_CASE/data with spaces/value"
  printf 'current' >"$BEFORE_CASE/volume/value"
  cat >"$BEFORE_CASE/docker.json" <<'JSON'
{"running":{"db":true,"web":true},"images":{"db":"sha256:old","web":"sha256:webold"},
 "tags":{"db:latest":"sha256:old","web:latest":"sha256:webold","db@sha256:old":"sha256:old","db@sha256:new":"sha256:new"}}
JSON
  jq -n --arg active "$active" --arg lock "$lock" --arg state "$STATE_DIRECTORY" \
    --arg override "$BEFORE_CASE/override.json" --arg compose "$before_compose" '{
      active:$active, state:$state, lock:$lock, override:$override, project:"fixture",
      stack:"fixture", timeout:1, eligible:["db","web"], managed:[], restic:"restic-cron-hetzner",
      versions:[], compose:[$compose,"-p","fixture","-f",$active]
    }' >"$BEFORE_FIXTURE/settings"
}
before_run() {
  local result=0
  bash "$helper" "$active" "$expected_a" "$lock" 5 "$before_update" fixture "" all || result=$?
  [[ $result == "$1" ]]
}

before_case same
before_run 0
[[ $(wc -l <"$BEFORE_CASE/calls") -eq 3 ]]
[[ $(tail -n1 "$BEFORE_CASE/calls") == "compose -p fixture -f $expected_a up -d" ]]
[[ ! -e $STATE_DIRECTORY/before.json ]]

before_case success
before_run 0
jq -e '.services.db.previous | .snapshot == "0123456789abcdef" and .digest == "db@sha256:old"' "$STATE_DIRECTORY/before.json" >/dev/null
jq -e '.images.db == "sha256:new" and .running.db' "$BEFORE_CASE/docker.json" >/dev/null
docker image prune -f
[[ $(docker image inspect --format '{{.Id}}' db@sha256:old) == sha256:old ]]
listing=$("$before" list)
grep -q $'db\t.*available' <<<"$listing"
"$before" back db
grep -qx 'health check db' "$BEFORE_CASE/calls"
[[ $(cat "$BEFORE_CASE/data with spaces/value") == before ]]
[[ $(cat "$BEFORE_CASE/data with spaces".container-before-*/value) == current ]]
[[ $(cat "$BEFORE_CASE/volume/value") == before ]]
[[ $(cat "$BEFORE_CASE/volume".container-before-*/value) == current ]]
before_run 0
jq -e '.images.db == "sha256:old" and .running.db' "$BEFORE_CASE/docker.json" >/dev/null
"$before" release db
before_run 0
jq -e '.images.db == "sha256:new" and .running.db' "$BEFORE_CASE/docker.json" >/dev/null

for case in fail slow missing busy; do
  before_case "$case"
  before_run 1
  jq -e '.running.db and .images.db == "sha256:old" and .images.web == "sha256:webnew"' "$BEFORE_CASE/docker.json" >/dev/null
  jq -e '.pending == null and .services.db.hold.kind == "retry" and .services.db.previous == null' "$STATE_DIRECTORY/before.json" >/dev/null
  if [[ $case == missing || $case == busy ]]; then
    if grep -q '^docker stop db$' "$BEFORE_CASE/calls"; then exit 1; fi
  fi
done

before_case killed
before_run 137
jq -e '.running.db == false' "$BEFORE_CASE/docker.json" >/dev/null
"$before" recover
jq -e '.running.db and .images.db == "sha256:old"' "$BEFORE_CASE/docker.json" >/dev/null
jq -e '.pending == null and .services.db.hold.kind == "retry"' "$STATE_DIRECTORY/before.json" >/dev/null

echo "T59 compose pre-update checkpoints OK"
