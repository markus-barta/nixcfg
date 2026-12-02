#!/usr/bin/env bash
# PIXD-117 retirement tool. Run ON hsb1: bash pixdcon-handover.sh status|retire|rollback
# The historical filename is retained for operator links; per-device handover is retired.
# Requires cached sudo authorization (or root), Docker and Python 3. Never prints raw
# configs, HTTP bodies, container environments, logs, or exception details.
set -euo pipefail
case "${1:-status}" in
status | retire | rollback) ;;
*)
  printf 'Usage: %s status|retire|rollback [backup-directory]\n' "$0" >&2
  exit 2
  ;;
esac

# A heredoc also works when MAC-OPS supplies this script through ssh bash -s.
# Noninteractive sudo fails promptly; no password or confirmation prompt.
sudo -n python3 - "$@" <<'PY'
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request

CONFIG = Path('/home/mba/docker/mounts/pixdcon2-edge/config.json')
BACKUPS = Path('/home/mba/backups/pixdcon')
LOCK = Path('/run/lock/pixdcon-retirement.lock')
COMPOSE = Path('/etc/compose/hsb1/docker-compose.yml')  # JSON authored by composeStack; no env resolution.
SCRIPT = 'hosts/hsb1/bin/pixdcon-handover.sh'
PORTS = (8082, 8080)
WAIT_SECONDS = 90
# Ignore HTTP proxy environment settings: all requests stay on loopback.
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Refused(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise Refused(reason)


def read_config():
    require(CONFIG.is_file() and not CONFIG.is_symlink(), 'v2_config_missing_or_symlink')
    raw = CONFIG.read_bytes()
    config = json.loads(raw)
    require(isinstance(config, dict), 'v2_config_invalid')
    mqtt = config.get('mqtt', {})
    require(isinstance(mqtt, dict), 'mqtt_config_invalid')
    base = mqtt.get('baseTopic')
    require(isinstance(base, str) and re.fullmatch(r'[a-zA-Z0-9_./-]{1,256}', base),
            'explicit_mqtt_base_topic_required')
    devices = config.get('devices')
    require(isinstance(devices, list) and devices, 'no_configured_devices')
    names = [d.get('name') for d in devices if isinstance(d, dict)]
    require(len(names) == len(devices) and all(isinstance(n, str) and
            re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', n) for n in names), 'invalid_device_names')
    require(len(set(names)) == len(names), 'duplicate_device_names')
    return raw, config, names


def docker(*args):
    # Capture both streams; Docker errors can contain runtime details.
    result = subprocess.run(['docker', *args], capture_output=True, text=True,
                            timeout=30, check=False)
    require(result.returncode == 0, 'docker_command_failed')
    return result.stdout.strip()


def container_state(name):
    state = docker('container', 'ls', '--all', '--filter', f'name=^/{name}$',
                   '--format', '{{.State}}')
    require(state in ('', 'running', 'exited', 'created', 'paused', 'restarting',
                     'removing', 'dead'), 'container_state_unknown')
    return state or 'absent'


def api(port, route):
    with HTTP.open(f'http://127.0.0.1:{port}{route}', timeout=3) as response:
        return json.load(response)


def discover_v2():
    found = []
    for port in PORTS:
        try:
            status = api(port, '/api/v2/status')
            if status['controller']['instance'] == 'pixdcon2-edge':
                found.append((port, status))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    require(len(found) == 1, 'v2_api_missing_or_ambiguous')
    return found[0]


def all_driving(port, status, names, ended=False, expected_base=None):
    require(container_state('pixdcon2-edge') == 'running', 'v2_not_running')
    controller = status['controller']
    require(status['config']['valid'] is True and controller['forceShadow'] is False,
            'v2_invalid_or_force_shadow')
    require(status['mqtt']['state'] == 'connected', 'v2_mqtt_not_connected')
    require(controller['restartRequired'] is None, 'v2_restart_required')
    namespace = controller['mqttNamespace']
    if ended:
        require(namespace['transition'] is False and status['v1']['transition'] is False
                and namespace['statusBaseTopic'] == namespace['baseTopic'] == expected_base,
                'mqtt_transition_not_ended')
    views = api(port, '/api/v2/devices')
    require(isinstance(views, list), 'v2_devices_invalid')
    require(len(views) == len(names) and {d['name'] for d in views} == set(names),
            'v2_device_inventory_mismatch')
    for device in views:
        desired = device['desired']
        require(desired['output'] == 'drive' and not desired.get('outputProblem')
                and desired['enabled'] is True
                and device['health']['state'] in ('online', 'idle'), 'device_not_driving')
        require(desired['mode']['value'] == 'play'
                and isinstance(device['effective']['scene'], str) and device['effective']['scene']
                and device['effective']['phase'] in ('running', 'builtin'), 'device_not_playing')
    return views


def verify_rollback(names, expected_base):
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        try:
            port, status = discover_v2()
            require(port == 8082, 'rollback_requires_v2_8082')
            namespace = status['controller']['mqttNamespace']
            require(namespace['transition'] is True and status['v1']['transition'] is True
                    and namespace['baseTopic'] == expected_base
                    and namespace['statusBaseTopic'] != expected_base, 'rollback_transition_not_on')
            v1 = status['v1']
            connection = status['mqtt']['connection']
            require(v1['known'] is True and v1['devices'] == []
                    and type(connection) is int and connection > 0
                    and v1['connection'] == connection, 'rollback_v1_list_not_current_and_empty')
            all_driving(port, status, names)
            require(container_state('pixdcon') == 'running', 'rollback_v1_not_running')
            return
        except (Refused, OSError, ValueError, KeyError, TypeError):
            require(time.monotonic() < deadline, 'rollback_verification_timeout')
            time.sleep(2)


def status_report():
    v1_state = container_state('pixdcon')
    print('v1_container=' + v1_state)
    _, config, names = read_config()
    # Only operational fields: never print config values beyond the requested topic/output.
    topic = config['mqtt'].get('statusBaseTopic', config['mqtt']['baseTopic'])
    require(isinstance(topic, str) and re.fullmatch(r'[a-zA-Z0-9_./-]{1,256}', topic),
            'invalid_status_topic')
    print('v2_statusBaseTopic=' + topic)
    print('configured_devices=' + str(len(names)))
    for device in config['devices']:
        output = device.get('output', 'unknown')
        print('device=' + device['name'] + ' configured_output=' +
              (output if output in ('drive', 'shadow') else 'unknown'))
    try:
        port, status = discover_v2()
    except Refused:
        print('v2_api=unavailable interlock=unknown retirement_verified=no')
        return
    namespace = status['controller']['mqttNamespace']
    print(f'v2_api_port={port} transition=' +
          {True: 'on', False: 'ended'}.get(namespace.get('transition'), 'unknown'))
    print('v1_interlock_list=' + ('known' if status.get('v1', {}).get('known') is True else 'unknown'))
    try:
        views = api(port, '/api/v2/devices')
        for name in names:
            device = next(d for d in views if d['name'] == name)
            output = device['desired']['output']
            print('device=' + name + ' resolved_output=' +
                  (output if output in ('drive', 'shadow') else 'unknown'))
        all_driving(port, status, names, ended=True, expected_base=config['mqtt']['baseTopic'])
        require(v1_state in ('absent', 'exited'), 'v1_not_retired')
        print('retirement_verified=yes')
    except (Refused, OSError, ValueError, KeyError, TypeError, StopIteration):
        print('retirement_verified=no')


def backup_config(raw):
    BACKUPS.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not BACKUPS.is_symlink(), 'backup_root_symlink')
    stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    directory = Path(tempfile.mkdtemp(prefix='pixd117-' + stamp + '-', dir=BACKUPS))
    info = CONFIG.stat()
    metadata = dict(uid=info.st_uid, gid=info.st_gid, mode=stat.S_IMODE(info.st_mode),
                    sha256=hashlib.sha256(raw).hexdigest())
    for name, data in [('config.json', raw), ('metadata.json', json.dumps(metadata).encode())]:
        with (directory / name).open('xb') as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    # Only complete backups are eligible for automatic rollback.
    (directory / 'complete').touch(mode=0o600)
    return directory


def atomic_config(raw, metadata, expected=None):
    json.loads(raw)  # Validate BEFORE creating or replacing anything.
    require(not CONFIG.is_symlink(), 'v2_config_symlink')
    fd, filename = tempfile.mkstemp(prefix='.pixd117-', dir=CONFIG.parent)
    try:
        with os.fdopen(fd, 'wb') as handle:
            os.fchown(handle.fileno(), metadata['uid'], metadata['gid'])
            os.fchmod(handle.fileno(), metadata['mode'])
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        json.loads(Path(filename).read_bytes())  # Validate the actual staged file too.
        if expected is not None:
            require(CONFIG.read_bytes() == expected, 'v2_config_changed_during_retirement')
        os.replace(filename, CONFIG)
        directory_fd = os.open(CONFIG.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        # Only our own temporary file, never any runtime data directory.
        Path(filename).unlink(missing_ok=True)


def load_backup(directory=None):
    if directory is None:
        candidates = sorted((p for p in BACKUPS.glob('pixd117-*') if (p / 'complete').is_file()),
                            key=lambda p: ((p / 'complete').stat().st_mtime_ns, p.name))
        require(bool(candidates), 'no_complete_retirement_backup')
        directory = candidates[-1]
    directory = Path(directory)
    require(directory.parent == BACKUPS and not directory.is_symlink()
            and (directory / 'complete').is_file(), 'invalid_backup_directory')
    raw = (directory / 'config.json').read_bytes()
    metadata = json.loads((directory / 'metadata.json').read_bytes())
    json.loads(raw)
    require(hashlib.sha256(raw).hexdigest() == metadata['sha256'], 'backup_digest_mismatch')
    return directory, raw, metadata


def recovery(directory):
    print('Recovery: if v2 is on :8080 or v1 is absent, first restore v1\'s archived files ON hsb1 '
          '(tar -xzf ~/docker/mounts/pixdcon-v1-leftovers-20261202.tar.gz -C ~/docker/mounts/pixdcon), '
          'then the recorded pre-PIXD-117 system generation: '
          'sudo nix-env -p /nix/var/nix/profiles/system --set <recorded-system-path> && '
          'sudo <recorded-system-path>/bin/switch-to-configuration switch. '
          'Setting the profile makes rollback survive reboot (restores v1 and v2 :8082); '
          'then revert the PR on main before the next deploy.', file=sys.stderr)
    if directory is not None:
        print("Next from the reviewed workstation checkout: ssh mba@hsb1.lan 'bash -s' -- rollback "
              + shlex.quote(str(directory)) + ' < ' + SCRIPT, file=sys.stderr)
        print('This atomically restores ' + str(directory / 'config.json') + ' to ' + str(CONFIG)
              + ' with its original owner/mode, then runs docker restart --time 10 pixdcon2-edge; '
              'docker update --restart=unless-stopped pixdcon; docker restart pixdcon '
              '(docker start pixdcon if stopped). v1 must publish its empty list LAST. '
              'Rollback must verify transition=on, a known empty v1 list on the current MQTT '
              'connection, and every configured device driving and playing; '
              'no verified rollback means recovery is incomplete.', file=sys.stderr)
    else:
        print('No retirement change made; resolve the preflight failure before retrying.', file=sys.stderr)


def retire():
    directory = None
    try:
        raw, config, names = read_config()
        port, status = discover_v2()
        require(port == 8082 and container_state('pixdcon') == 'running',
                'retire_requires_pre_switch_v1_and_v2_8082')
        effective = api(8080, '/api/config')
        health = api(8080, '/api/status')
        require(effective['devices'] == [] and health['deviceHealth'] == {}, 'v1_still_has_devices')
        all_driving(port, status, names)
        require(all(d.get('output') == 'drive' for d in config['devices']), 'configured_output_not_drive')
        require(CONFIG.read_bytes() == raw, 'v2_config_changed_during_preflight')
        directory = backup_config(raw)
        print('backup=' + str(directory), flush=True)
        docker('stop', '--time', '10', 'pixdcon')
        require(container_state('pixdcon') == 'exited', 'v1_not_stopped')
        docker('update', '--restart=no', 'pixdcon')
        metadata = load_backup(directory)[2]
        config['mqtt']['statusBaseTopic'] = config['mqtt']['baseTopic']
        atomic_config((json.dumps(config, indent=2) + '\n').encode(), metadata, expected=raw)
        docker('restart', '--time', '10', 'pixdcon2-edge')
        deadline = time.monotonic() + WAIT_SECONDS
        while True:
            try:
                port, status = discover_v2()
                all_driving(port, status, names, ended=True, expected_base=config['mqtt']['baseTopic'])
                # A concurrent UI save must not silently drop a configured device.
                current = read_config()
                require(current[2] == names and current[1]['mqtt']['statusBaseTopic'] ==
                        config['mqtt']['baseTopic'] and all(d.get('output') == 'drive'
                        for d in current[1]['devices']), 'config_changed_after_restart')
                require(container_state('pixdcon') == 'exited', 'v1_restarted_during_retirement')
                print('retired=yes transition=ended all_devices=driving')
                return
            except (Refused, OSError, ValueError, KeyError, TypeError):
                require(time.monotonic() < deadline, 'v2_verification_timeout')
                time.sleep(2)
    except Exception:
        recovery(directory)
        raise


def rollback(directory=None):
    directory, raw, metadata = load_backup(directory)
    try:
        # Starting v1 while v2 owns :8080 would collide. Fail before restoring anything.
        require(container_state('pixdcon') != 'absent', 'restore_previous_generation_before_rollback')
        services = json.loads(COMPOSE.read_bytes())['services']
        environment = services['pixdcon2-edge']['environment']
        if isinstance(environment, list):
            environment = dict(item.split('=', 1) for item in environment)
        require('pixdcon' in services and str(environment['WEB_PORT']) == '8082',
                'restore_previous_generation_before_rollback')
        # The API may be down precisely because restart failed; the recorded
        # pre-switch compose must still allow restoring and restarting it.
        for port in PORTS:
            try:
                status = api(port, '/api/v2/status')
            except (OSError, ValueError, KeyError, TypeError):
                continue
            require(status['controller']['instance'] != 'pixdcon2-edge' or port == 8082,
                    'restore_previous_generation_before_rollback')
        atomic_config(raw, metadata)
        _, config, names = read_config()
        docker('restart', '--time', '10', 'pixdcon2-edge')
        docker('update', '--restart=unless-stopped', 'pixdcon')
        # v2's old process flushes its full retained list on stop. Publish v1's
        # empty list LAST, including when compose already started v1 at switch-back.
        docker('restart' if container_state('pixdcon') == 'running' else 'start', 'pixdcon')
        verify_rollback(names, config['mqtt']['baseTopic'])
        print('rollback=verified transition=on v1_list=current_empty all_devices=driving '
              'playback=active backup=' + str(directory))
    except Exception:
        recovery(directory)
        raise


def main(args):
    command = args[0] if args else 'status'
    require(command in ('status', 'retire', 'rollback') and
            len(args) <= (2 if command == 'rollback' else 1), 'invalid_arguments')
    if command == 'status':
        status_report()  # No lock, temp files, backups or Docker mutations.
        return
    with LOCK.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused('retirement_already_running') from None
        if command == 'retire':
            retire()
        else:
            rollback(args[1] if len(args) == 2 else None)


if __name__ == '__main__':
    try:
        main(sys.argv[1:])
    except Exception as error:
        # Never emit exception strings/tracebacks containing config or API values.
        print('FAIL: ' + (str(error) if isinstance(error, Refused) else 'operation_failed'), file=sys.stderr)
        sys.exit(1)
PY
