"""OPS-1003/OPS-1004: execute the attended RUNBOOK block against offline fakes.

All runtime/drop-in paths live in temporary storage. No systemd, network,
credentials, NixOS evaluation or real devices are involved. Resolve Bash from
PATH (5+ required); T134/CI puts the caller's Bash directory first.
"""

from itertools import product
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time

bash = shutil.which('bash')
if not bash:
    raise SystemExit('Bash 5+ is required on PATH')
subprocess.run([bash, '-c', '(( BASH_VERSINFO[0] >= 5 ))'], check=True)
repo = Path(__file__).resolve().parents[1]
runbook = (repo / 'hosts/hsb1/docs/RUNBOOK.md').read_text()
section = runbook.split('### Attended Hue stream commissioning one-shot (OPS-1001)\n', 1)[1].split('\n### ', 1)[0]
opener = "bash -euo pipefail <<'BASH'\n"
assert section.count(opener) == 1, 'one attended RUNBOOK block required'
script = section.split(opener, 1)[1].split('\nBASH\n', 1)[0]
assert '\nBASH\n' in section, 'RUNBOOK heredoc terminator required'
subprocess.run([bash, '-n'], input=script, text=True, check=True)
# Shell functions cannot guard absolute executables. Reject literal absolute
# command paths before running; the isolated PATH below guards command/env/sudo
# bypasses and refuses everything outside the small fixture tool set.
assert not any(re.search(r'(?:^|[$(;|&])/(?!run/|dev/null$)', word)
               for word in shlex.split(script, comments=True)), 'absolute executable/path bypass in RUNBOOK'
handlers = re.findall(r"^trap '([^'\n]*)' (INT|TERM HUP|QUIT)$", script, re.M)
assert len(handlers) == 3 and all(
    handler.startswith('trap "" INT TERM HUP QUIT;') for handler, _ in handlers
), 'each signal handler must ignore every repeat before its exit'
assert re.search(r"cleanup\(\) \{\n  result=\$\?\n  trap '' INT TERM HUP QUIT\n  trap - EXIT", script), 'cleanup must ignore signals before disabling EXIT'
assert "trap '' INT TERM HUP QUIT\nexit \"$check_status\"" in script, 'normal exit must ignore signals before EXIT'
assert "trap '' INT TERM HUP QUIT; exit 1 ;;" in script, 'producer refusal must ignore signals before EXIT'
prefix = r'''
proof_root=$1
proof_case=$2
proof_log=$proof_root/calls
proof_seconds=0
id() { printf '0\n'; }
stat() { printf '0:755\n'; }
sleep() {
  printf 'sleep %s\n' "$1" >> "$proof_log"
  proof_seconds=$((proof_seconds + $1))
}
trap() {
  builtin trap "$@"
  if [[ ( $proof_case == identify-handler-race-* || $proof_case == cleanup-*-race-* ) && $* == '- EXIT' ]]; then
    # This injection tests cleanup's ignore, including normal/error exits.
    # The static handler-prefix check covers the earlier handler entry window.
    local second=${proof_case##*-}
    printf 'handler-race-injected\n' >> "$proof_log"
    kill -"${second^^}" "$$"
  fi
}
install() {
  local args=()
  while [ "$#" -gt 0 ]; do
    case "$1" in -o|-g) shift 2 ;; *) args+=("$1"); shift ;; esac
  done
  if [[ $proof_case == identify-install-fail && ${args[*]} == *input.json ]]; then return 1; fi
  command install "${args[@]}"
}
mv() {
  if [[ $1 == -n && $3 == "$runtime" ]]; then
    printf 'retire-runtime\n' >> "$proof_log"
    if [[ $proof_case == *retire-fail ]]; then return 1; fi
    if [[ $proof_case == *retire-noop ]]; then return 0; fi
  fi
  command mv "$@"
}
chmod() {
  if [[ ( $proof_case == chmod-fail || $proof_case == cleanup-error-race-* ) && $* == *ops1001-*.conf* ]]; then return 1; fi
  command chmod "$@"
}
mktemp() {
  if [[ $proof_case == mktemp-fail && $* == *.conf* ]]; then return 1; fi
  command mktemp "$@"
}
curl() {
  if [[ -f $proof_root/stopped ]]; then
    local attempt=0
    if [[ -f $proof_root/post-polls ]]; then read -r attempt < "$proof_root/post-polls"; fi
    attempt=$((attempt + 1))
    printf '%s\n' "$attempt" > "$proof_root/post-polls"
    printf 'post-status %s %s\n' "$attempt" "$proof_seconds" >> "$proof_log"
    case "$proof_case" in
      post-http-never-ready) printf 'Synthetic HTTP unavailable\n' >&2; return 7 ;;
      post-http-delayed)
        if [[ $attempt -le 3 ]]; then printf 'Synthetic HTTP unavailable\n' >&2; return 7; fi ;;
      post-invalid-json) printf 'invalid JSON'; return 0 ;;
      post-wrong-contract) printf '{"contract_version":2,"mqtt":"connected","lights":[]}'; return 0 ;;
      post-playback-running) printf '{"contract_version":3,"mqtt":"connected","lights":[{"playback":{"running":true}},{"playback":{"running":false}},{"playback":{"running":false}},{"playback":{"running":false}},{"playback":{"running":false}}]}'; return 0 ;;
    esac
  fi
  if [[ $proof_case == bad-post-status && -f $proof_root/stopped ]]; then
    printf '{"contract_version":3,"mqtt":"disconnected","lights":[]}'
  else
    printf '{"contract_version":3,"mqtt":"connected","lights":[{"playback":{"running":false}},{"playback":{"running":false}},{"playback":{"running":false}},{"playback":{"running":false}},{"playback":{"running":false}}]}'
  fi
}
journalctl() { printf '{"verdict":"passed"}\n'; }
systemctl() {
  printf '%s\n' "$*" >> "$proof_log"
  case "$*" in
    'is-active --quiet farbspiel.service') test -f "$proof_root/active" ;;
    'is-active farbspiel.service')
      if [[ $proof_case == cleanup-producer-race-* && ! -f $proof_root/active ]]; then printf 'active\n'; return 0; fi
      if [ -f "$proof_root/active" ]; then printf 'active\n'; else printf 'inactive\n'; return 3; fi ;;
    'is-active farbspiel-hue-stream-check.service')
      if [ -f "$proof_root/stopped" ]; then
        case "$proof_case" in
          identify-checker-still-active) printf 'active\n'; return 0 ;;
          identify-checker-state-unavailable) printf 'unknown\n'; return 4 ;;
          identify-start-failed-state) printf 'failed\n'; return 3 ;;
        esac
      fi
      printf 'inactive\n'; return 3 ;;
    'stop farbspiel.service')
      command mv "$proof_root/active" "$proof_root/stopped"
      if [ "$proof_case" = stop-fail ]; then return 1; fi ;;
    'stop farbspiel-hue-stream-check.service')
      if [[ $proof_case == checker-stop-fail || $proof_case == identify-checker-stop-fail ]]; then return 1; fi
      if [[ $proof_case == second-int || $proof_case == second-quit ]]; then
        python3 - "$proof_root" <<'PY'
from pathlib import Path
import os, signal, sys, time
root = Path(sys.argv[1])
assert all(signal.getsignal(sig) == signal.SIG_IGN for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT))
(root / 'stop-pid').write_text(f'{os.getpid()} {os.getppid()}\n')
(root / 'stop-ready').touch()
deadline = time.monotonic() + 10
while not (root / 'release-stop').exists():
    assert time.monotonic() < deadline
    time.sleep(0.01)
(root / 'stop-completed').touch()
PY
      fi ;;
    'start farbspiel.service') touch "$proof_root/active" ;;
    'start farbspiel-hue-stream-check.service')
      if [ "$proof_case" = signal ]; then kill -TERM "$$"; fi
      if [ "$proof_case" = second-int ]; then kill -INT "$$"; fi
      if [ "$proof_case" = second-quit ]; then kill -QUIT "$$"; fi
      case "$proof_case" in
        identify-start-unavailable|identify-checker-stop-fail|identify-checker-still-active|identify-checker-state-unavailable|identify-start-retire-fail|identify-start-retire-noop|identify-start-failed-state) return 1 ;;
        identify-start-term) kill -TERM "$$" ;;
        identify-start-quit) kill -QUIT "$$" ;;
        identify-start-closed-output) exec 1>&- 2>&-; return 1 ;;
        identify-handler-race-*)
          local first=${proof_case#identify-handler-race-}
          first=${first%%-*}
          kill -"${first^^}" "$$" ;;
      esac
      if [[ $proof_case == hup-closed-stdout* ]]; then
        exec 1>&-
        if [ "$proof_case" = hup-closed-stdout-stale-env ]; then exec 2>&-; fi
        kill -HUP "$$"
      fi
      if [ -e "$runtime" ]; then command mv "$runtime" "$proof_root/systemd-runtime"; fi
      if [ "$proof_case" = check-refused ]; then return 1; fi ;;
    'daemon-reload')
      if [[ ( $proof_case == *reload-fail || $proof_case == identify-retire-fail ) && -f $proof_root/stopped ]] && compgen -G "$dropin_root/*.conf" > /dev/null; then return 1; fi ;;
    'show -p Environment --value farbspiel-hue-stream-check.service')
      if [[ $proof_case == *stale-env && -f $proof_root/stopped ]] || compgen -G "$proof_root/run/systemd/system/farbspiel-hue-stream-check.service.d/*.conf" > /dev/null; then
        printf 'FARBSPIEL_HUE_STREAM_PHASE=own-release\n'
      fi ;;
    *) printf 'Unexpected mock command\n' >&2; return 90 ;;
  esac
}
'''
cases = (
    'success', 'own-release', 'identify', 'check-refused', 'chmod-fail',
    'mktemp-fail', 'stop-fail', 'reload-fail', 'signal', 'second-int',
    'hup-closed-stdout', 'hup-closed-stdout-stale-env', 'stale-env',
    'checker-stop-fail', 'bad-post-status', 'existing-runtime',
    'existing-dropin', 'existing-dropin-file', 'existing-dropin-symlink',
    'missing-phase', 'invalid-phase', 'missing-sync', 'invalid-sync',
    'identify-reload-fail', 'identify-install-fail', 'identify-retire-fail',
    'identify-start-unavailable', 'identify-start-term', 'identify-start-quit',
    'identify-start-closed-output', 'identify-checker-stop-fail', 'second-quit',
    'own-sync', 'own-candidate', 'own-seconds', 'foreign-candidate',
    'foreign-seconds', 'identify-sync', 'identify-missing-seconds',
    'identify-zero-seconds', 'identify-excess-seconds', 'identify-decimal-seconds',
    'identify-whitespace-seconds', 'identify-missing-candidate',
    'identify-start-retire-fail', 'identify-start-retire-noop',
    'identify-checker-still-active', 'identify-checker-state-unavailable',
    'identify-start-failed-state', 'identify-before-start-int',
    'identify-before-start-term', 'identify-before-start-hup',
    'identify-before-start-quit',
) + tuple('identify-handler-race-' + first + '-' + second
          for first, second in product(('int', 'term', 'hup', 'quit'), repeat=2)
) + tuple('cleanup-' + outcome + '-race-' + sig
          for outcome, sig in product(('success', 'error', 'producer'), ('int', 'term', 'hup', 'quit'))
) + ('post-http-delayed', 'post-http-never-ready', 'post-invalid-json',
     'post-wrong-contract', 'post-playback-running', 'unmocked-command',
     'unmocked-env', 'unmocked-sudo', 'unmocked-systemd-run')


def owned_stop_pid(root, process):
    # The fake writes this inside our private temporary directory before ready.
    pid, parent = map(int, (root / 'stop-pid').read_text().split())
    assert pid > 1 and pid != process.pid, 'invalid cleanup child PID'
    assert parent == process.pid, 'cleanup child must belong to our Bash'
    assert os.getpgid(pid) == os.getsid(pid) == process.pid, 'cleanup child left our session'
    return pid


def group_members(process):
    try:
        listing = subprocess.run(['/bin/ps' if sys.platform == 'darwin' else 'ps', '-axo', 'pid=,pgid='],
                                 capture_output=True, text=True, check=True, timeout=2)
    except PermissionError:
        if sys.platform != 'darwin':
            raise
        # Codex's macOS sandbox can forbid ps. CI must still check membership;
        # report this local evidence gap rather than claiming the check passed.
        print('SKIP process-group membership: macOS sandbox refused ps')
        return None
    members = {int(pid) for pid, group in (row.split() for row in listing.stdout.splitlines())
               if int(group) == process.pid}
    assert all(os.getsid(pid) == process.pid for pid in members), 'fixture group left its session'
    return members


for case in cases:
    with tempfile.TemporaryDirectory(prefix='ops1001-runbook-') as name:
        root = Path(name).resolve()
        (root / 'active').touch()
        (root / 'run/systemd/system').mkdir(parents=True)
        dropins = root / 'run/systemd/system/farbspiel-hue-stream-check.service.d'
        if case == 'existing-runtime':
            (root / 'run/farbspiel-hue-stream-check').mkdir()
        if case == 'existing-dropin':
            dropins.mkdir()
            (dropins / 'foreign.conf').write_text('preserve')
        if case == 'existing-dropin-file':
            dropins.write_text('preserve')
            dropins.chmod(0o755)
        if case == 'existing-dropin-symlink':
            other = root / 'other-dropins'
            other.mkdir()
            dropins.symlink_to(other, target_is_directory=True)
        # A virtual Bash clock makes the 60-second bound exact and fast offline;
        # only sleep advances it. The status parser and retry control stay real.
        selected = re.sub(r'\bSECONDS\b', 'proof_seconds', script)
        selected = selected.replace('/run/', str(root / 'run') + '/')
        tools_dir = root / 'bin'
        tools_dir.mkdir()
        # No inherited PATH fallback: command systemctl/curl, env, sudo and
        # systemd-run must never escape the mocks, even on a Linux test host.
        for tool in ('systemctl', 'curl', 'journalctl', 'env', 'sudo', 'systemd-run', 'id', 'stat', 'sleep'):
            stub = tools_dir / tool
            stub.write_text(f'#!{bash}\nprintf "Unmocked command refused\\n" >&2\nprintf "unmocked-command\\n" >> calls\nexit 90\n')
            stub.chmod(0o700)
        for tool in ('chmod', 'date', 'find', 'install', 'mktemp', 'mv', 'touch'):
            executable = shutil.which(tool)
            assert executable, 'missing fixture tool: ' + tool
            (tools_dir / tool).symlink_to(executable)
        (tools_dir / 'python3').symlink_to(sys.executable)
        fixture_env = {'PATH': str(tools_dir), 'LC_ALL': 'C'}
        phase = ('identify' if case.startswith('identify') else
                 'own-release' if case == 'own-release' or case.startswith('own-') else
                 'invalid' if case == 'invalid-phase' else 'foreign-active')
        if case != 'missing-phase':
            selected = selected.replace('phase=\n', 'phase=' + phase + '\n', 1)
        if phase == 'foreign-active' and case not in ('missing-sync', 'missing-phase'):
            sync = 'invalid' if case == 'invalid-sync' else '1'
            selected = selected.replace('sync_on=  #', 'sync_on=' + sync + '  #', 1)
        if case in ('own-sync', 'identify-sync'):
            selected = selected.replace('sync_on=  #', 'sync_on=1  #', 1)
        if (phase == 'identify' and case != 'identify-missing-candidate'
                or case in ('own-candidate', 'foreign-candidate')):
            candidate = root / 'candidate.json'
            candidate.write_text('{"bindings":[]}')
            candidate.chmod(0o600)
            selected = selected.replace('candidate_source=  #', 'candidate_source=' + shlex.quote(str(candidate)) + '  #', 1)
        if phase == 'identify' or case in ('own-seconds', 'foreign-seconds'):
            seconds = {
                'identify-missing-seconds': '', 'identify-zero-seconds': '0',
                'identify-excess-seconds': '11', 'identify-decimal-seconds': '1.5',
                'identify-whitespace-seconds': "' 4'",
            }.get(case, '4')
            selected = selected.replace('seconds=  #', 'seconds=' + seconds + '  #', 1)
        if case.startswith('identify-before-start-'):
            sig = case.rsplit('-', 1)[1].upper()
            selected = selected.replace('systemctl start "$unit" || check_status=$?',
                                        f'kill -{sig} "$$"\nsystemctl start "$unit" || check_status=$?', 1)
        if case.startswith('unmocked-'):
            command = {
                'unmocked-command': 'command systemctl start farbspiel.service',
                'unmocked-env': 'env systemctl start farbspiel.service',
                'unmocked-sudo': 'sudo systemctl start farbspiel.service',
                'unmocked-systemd-run': 'systemd-run systemctl start farbspiel.service',
            }[case]
            selected = command + '\n' + selected
        process = subprocess.Popen([bash, '-euo', 'pipefail', '-s', '--', str(root), case], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True, cwd=root, env=fixture_env)
        stop_pid = None
        try:
            process.stdin.write(prefix + selected)
            process.stdin.close()
            process.stdin = None
            if case in ('second-int', 'second-quit'):
                deadline = time.monotonic() + 10
                while not (root / 'stop-ready').exists() and process.poll() is None:
                    assert time.monotonic() < deadline, 'cleanup child did not become ready'
                    time.sleep(0.01)
                assert (root / 'stop-ready').exists(), 'cleanup child did not inherit ignored signals'
                stop_pid = owned_stop_pid(root, process)
                members = group_members(process)
                if members is not None:
                    assert members == {process.pid, stop_pid}, ('unexpected fixture group member', members, process.pid, stop_pid)
                # Deliver the repeated signals only to our Bash and stop child.
                for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
                    os.kill(process.pid, sig)
                    os.kill(stop_pid, sig)
                    time.sleep(0.05)
                    assert process.poll() is None, 'cleanup interrupted by repeated signal'
                    os.kill(stop_pid, 0)  # The blocking child must survive too.
                (root / 'release-stop').touch()
            stdout, stderr = process.communicate(timeout=15)
        finally:
            try:
                if (root / 'stop-pid').exists() and not (root / 'stop-completed').exists():
                    try:
                        stop_pid = owned_stop_pid(root, process)
                        os.kill(stop_pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            finally:
                if process.poll() is None:
                    try:
                        os.kill(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                # A stray descendant holding a pipe must not hang failing CI.
                try:
                    process.communicate(timeout=2)
                except subprocess.TimeoutExpired:
                    process.stdout.close()
                    process.stderr.close()
        calls_file = root / 'calls'
        calls = calls_file.read_text().splitlines() if calls_file.exists() else []
        if case.startswith('unmocked-'):
            assert process.returncode == 90 and calls == ['unmocked-command'], (case, process.returncode, calls)
            assert stderr == 'Unmocked command refused\n', (case, stderr)
            print('PASS ' + case)
            continue
        restart = 'start farbspiel.service' in calls
        mismatch = case in (
            'missing-phase', 'invalid-phase', 'missing-sync', 'invalid-sync',
            'own-sync', 'own-candidate', 'own-seconds', 'foreign-candidate',
            'foreign-seconds', 'identify-sync', 'identify-missing-seconds',
            'identify-zero-seconds', 'identify-excess-seconds',
            'identify-decimal-seconds', 'identify-whitespace-seconds',
            'identify-missing-candidate',
        )
        preflight = case.startswith('existing-') or mismatch
        retained = case in (
            'identify-retire-fail', 'identify-start-retire-fail',
            'identify-start-retire-noop', 'identify-checker-stop-fail',
            'identify-checker-still-active', 'identify-checker-state-unavailable',
        )
        gated = retained or case in ('stale-env', 'hup-closed-stdout-stale-env', 'checker-stop-fail')
        assert restart == (not preflight and not gated), (case, process.returncode, stderr, calls)
        succeeds = case in ('success', 'own-release', 'identify', 'post-http-delayed') or case.startswith('cleanup-success-race-')
        assert (process.returncode == 0) == succeeds, (case, process.returncode, stderr)
        if case in ('second-int', 'second-quit'):
            assert process.returncode == (130 if case == 'second-int' else 131) and (root / 'stop-completed').exists()
        if case.startswith('identify-handler-race-'):
            first = case.split('-')[-2]
            expected = {'int': 130, 'term': 143, 'hup': 143, 'quit': 131}[first]
            assert process.returncode == expected, (case, process.returncode)
            injected = calls.index('handler-race-injected')
            assert calls[injected + 1] == 'stop farbspiel-hue-stream-check.service', (case, calls)
        if case.startswith('cleanup-'):
            assert process.returncode == (0 if succeeds else 1), (case, process.returncode)
            injected = calls.index('handler-race-injected')
            assert calls[injected + 1] == 'stop farbspiel-hue-stream-check.service', (case, calls)
        if case == 'hup-closed-stdout':
            assert process.returncode == 143
        if case in ('identify-start-term', 'identify-start-quit', 'identify-start-closed-output', 'identify-start-unavailable', 'identify-start-failed-state') or case.startswith('identify-before-start-'):
            expected = (130 if case.endswith('-int') else
                        131 if case.endswith('-quit') else
                        143 if case.endswith(('-term', '-hup')) else 1)
            assert process.returncode == expected, (case, process.returncode)
        if mismatch:
            assert stderr == 'Settings do not match selected phase; stop before staging\n', (case, stderr)
            assert not calls, (case, calls)
        if preflight:
            assert 'stop farbspiel.service' not in calls
            assert not list((root / 'run').glob('farbspiel-hue-session.*'))
            if case == 'existing-dropin':
                assert (dropins / 'foreign.conf').read_text() == 'preserve'
            if case == 'existing-dropin-file':
                assert dropins.read_text() == 'preserve'
            if case == 'existing-dropin-symlink':
                assert dropins.is_symlink() and list(other.iterdir()) == []
        else:
            assert not list(dropins.glob('*.conf'))
            if restart:
                start = calls.index('start farbspiel.service')
                assert calls[start - 1] == 'show -p Environment --value farbspiel-hue-stream-check.service'
                assert calls[start - 2] == 'daemon-reload'
                assert calls[start + 1] == 'is-active --quiet farbspiel.service'
            work, = (root / 'run').glob('farbspiel-hue-session.*')
            assert work.stat().st_mode & 0o777 == 0o700
            if case not in ('mktemp-fail', 'stop-fail') and not case.startswith('cleanup-producer-race-'):
                retired, = work.glob('*.conf')
                assert retired.stat().st_mode & 0o777 == 0o600
                if case == 'success':
                    assert 'Environment=FARBSPIEL_HUE_STREAM_SYNC_ON=1\n' in retired.read_text()
            moved = (case in ('identify-reload-fail', 'identify-install-fail',
                             'identify-start-unavailable', 'identify-start-term',
                             'identify-start-quit', 'identify-start-closed-output',
                             'identify-start-failed-state')
                     or case.startswith(('identify-before-start-', 'identify-handler-race-')))
            if moved:
                assert not (root / 'run/farbspiel-hue-stream-check').exists()
                saved_tree = work / 'farbspiel-hue-stream-check'
                assert saved_tree.stat().st_mode & 0o777 == 0o700
                assert (saved_tree / 'candidates').stat().st_mode & 0o777 == 0o700
                assert restart and 'retire-runtime' in calls
                retired_at = calls.index('retire-runtime')
                assert calls[retired_at - 1] == 'is-active farbspiel-hue-stream-check.service'
                assert calls[retired_at - 2] == 'stop farbspiel-hue-stream-check.service'
                assert retired_at < calls.index('start farbspiel.service')
                if case != 'identify-install-fail':
                    saved_candidate = saved_tree / 'candidates/input.json'
                    assert saved_candidate.read_bytes() == candidate.read_bytes()
                    assert saved_candidate.stat().st_mode & 0o777 == 0o600
            if case in ('identify-reload-fail', 'identify-install-fail') or case.startswith('identify-before-start-'):
                assert 'start farbspiel-hue-stream-check.service' not in calls
            if retained:
                runtime = root / 'run/farbspiel-hue-stream-check'
                assert runtime.is_dir() and runtime.stat().st_mode & 0o777 == 0o700
                staged = runtime / 'candidates/input.json'
                assert staged.read_bytes() == candidate.read_bytes()
                assert staged.stat().st_mode & 0o777 == 0o600
                warning = work / 'runtime-retained'
                assert warning.stat().st_mode & 0o777 == 0o600
                assert warning.read_text() == 'Staged runtime tree remains; preserve and inspect before restart\n'
                assert warning.read_text() in stderr
                if case in ('identify-checker-stop-fail', 'identify-checker-still-active', 'identify-checker-state-unavailable'):
                    assert 'retire-runtime' not in calls
                else:
                    assert 'retire-runtime' in calls
            else:
                assert not (work / 'runtime-retained').exists()
            failed_status = case == 'bad-post-status' or case.startswith('post-') and case != 'post-http-delayed'
            if gated or failed_status:
                failure = work / 'cleanup-failure'
                assert failure.stat().st_mode & 0o777 == 0o600
                assert failure.read_text() == 'Cleanup/restart verification failed; use this recovery shell and retained work directory\n'
                if case not in ('hup-closed-stdout-stale-env', 'identify-start-closed-output'):
                    assert failure.read_text() in stderr
                if failed_status:
                    assert stderr == failure.read_text(), (case, stderr)
                    assert (root / 'post-polls').read_text() == '30\n', (case, calls)
                    assert [call for call in calls if call.startswith('sleep ')] == ['sleep 2'] * 30
                    assert calls[-1] == 'sleep 2', (case, calls)
            else:
                assert not (work / 'cleanup-failure').exists()
            if case == 'post-http-delayed':
                assert stderr == '', stderr
                assert (root / 'post-polls').read_text() == '4\n'
                assert [call for call in calls if call.startswith('post-status ')] == [
                    'post-status 1 0', 'post-status 2 2', 'post-status 3 4', 'post-status 4 6']
                assert [call for call in calls if call.startswith('sleep ')] == ['sleep 2'] * 3
        print('PASS ' + case)
print(f'RUNBOOK: bash syntax and {len(cases)} synthetic success/abort/preflight/restart-gate cases; no systemd or network calls')
