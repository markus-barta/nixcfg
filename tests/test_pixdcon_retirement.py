"""PIXD-117: exercise the shipped retirement code offline against isolated files/APIs."""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import types
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'hosts/hsb1/bin/pixdcon-handover.sh'
SOURCE = SCRIPT.read_text().split("<<'PY'\n", 1)[1].rsplit('\nPY', 1)[0]


class RetirementTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.tool = types.ModuleType('retirement_test')
        exec(compile(SOURCE, str(SCRIPT), 'exec'), self.tool.__dict__)
        self.tool.CONFIG = self.root / 'data/config.json'
        self.tool.CONFIG.parent.mkdir()
        self.tool.BACKUPS = self.root / 'backups'
        self.tool.LOCK = self.root / 'retirement.lock'
        self.tool.COMPOSE = self.root / 'compose.json'
        self.tool.WAIT_SECONDS = 0  # A failed verification times out on the first pass.
        self.config = {
            'mqtt': {'baseTopic': 'home/hsb1/pixdcon', 'statusBaseTopic': 'home/hsb1/pixdcon2-edge'},
            'devices': [{'name': 'one', 'output': 'drive'}, {'name': 'two', 'output': 'drive'}],
            'unrelated': {'privateFixture': 'DO_NOT_PRINT_CONFIG'},
        }
        self.write_config(self.config)
        self.original = self.tool.CONFIG.read_bytes()
        self.tool.COMPOSE.write_text(json.dumps({'services': {
            'pixdcon': {}, 'pixdcon2-edge': {'environment': ['WEB_PORT=8082']}}}))
        self.v1_state = 'running'
        self.v2_state = 'running'
        self.port = 8082
        self.transition = True
        self.effective = []
        self.health = {}
        self.api_available = True
        self.valid = True
        self.shadow = False
        self.driving = True
        self.connected = True
        self.extra_device = False
        self.force_transition = None
        self.playing = True
        self.active_scene = 'fixture-scene'
        self.restart_policy = 'unless-stopped'
        # Model <base>/config/effective: both processes publish retained lists.
        # v2 subscribes afresh on restart; interlock/device answers use that feed.
        self.retained = []
        self.writes = []
        self.connection = 1
        self.feed = {'known': True, 'devices': [], 'connection': self.connection}
        self.deliver_v1 = True
        self.replay_on_connect = True
        self.recover_api_on_restart = True
        self.verification_reads = []
        self.commands = []
        self.fail_command = None
        self.stdout = io.StringIO()
        self.stderr = io.StringIO()
        for target, replacement in [('docker', self.docker), ('api', self.api)]:
            mock = patch.object(self.tool, target, side_effect=replacement)
            mock.start()
            self.addCleanup(mock.stop)
        out = contextlib.redirect_stdout(self.stdout)
        err = contextlib.redirect_stderr(self.stderr)
        out.__enter__()
        err.__enter__()
        self.addCleanup(out.__exit__, None, None, None)
        self.addCleanup(err.__exit__, None, None, None)

    def write_config(self, config):
        self.tool.CONFIG.write_text(json.dumps(config) + '\n')
        self.tool.CONFIG.chmod(0o640)

    def publish(self, writer, devices):
        self.retained = list(devices)
        self.writes.append((writer, list(devices)))
        if self.transition and self.connected and (writer != 'v1' or self.deliver_v1):
            self.feed = {'known': True, 'devices': list(devices), 'connection': self.connection}

    def docker(self, *args):
        if args[:2] == ('container', 'ls'):
            name = args[4]
            state = self.v1_state if name == 'name=^/pixdcon$' else self.v2_state
            return '' if state == 'absent' else state
        self.commands.append(args)
        if self.fail_command == args[0]:
            raise self.tool.Refused('docker_command_failed')
        if args[0] == 'stop':
            # Backup must be durable and protected before v1 is stopped.
            _, saved, _ = self.tool.load_backup()
            self.assertEqual(saved, self.original)
            self.v1_state = 'exited'
        elif args[0] == 'update':
            self.restart_policy = args[1].split('=', 1)[1]
        elif args[-1] == 'pixdcon' and args[0] in ('start', 'restart'):
            # `start` on a running container is a no-op; `restart` republishes.
            if args[0] == 'restart' or self.v1_state != 'running':
                self.publish('v1', [d['name'] for d in self.effective])
            self.v1_state = 'running'
        elif args[0] == 'restart':
            if not self.transition:
                self.publish('v2-stop', ['one', 'two'])
            config = json.loads(self.tool.CONFIG.read_bytes())
            self.transition = (config['mqtt']['statusBaseTopic'] != config['mqtt']['baseTopic'])
            if self.force_transition is not None:
                self.transition = self.force_transition
            self.v2_state = 'running'
            self.connection += 1
            self.feed = {'known': False, 'devices': [], 'connection': 0}
            if self.transition and self.connected and self.replay_on_connect and self.retained is not None:
                self.feed = {'known': True, 'devices': list(self.retained), 'connection': self.connection}
            if not self.transition:
                self.publish('v2-connect', ['one', 'two'])
            if self.recover_api_on_restart:
                self.api_available = True
        return args[-1]

    def api(self, port, route):
        if route.startswith('/api/v2/'):
            if port != self.port or not self.api_available:
                raise OSError('fixture API unavailable')
            if route == '/api/v2/status':
                return {
                    'controller': {'instance': 'pixdcon2-edge', 'forceShadow': self.shadow,
                                   'restartRequired': None, 'mqttNamespace': {
                                       'transition': self.transition,
                                       'baseTopic': 'home/hsb1/pixdcon',
                                       'statusBaseTopic': 'home/hsb1/pixdcon2-edge' if self.transition
                                       else 'home/hsb1/pixdcon'}},
                    'mqtt': {'state': 'connected' if self.connected else 'disconnected',
                             'connection': self.connection},
                    'config': {'valid': self.valid},
                    'v1': {'transition': self.transition, **copy.deepcopy(self.feed)},
                }
            if route == '/api/v2/devices':
                names = ['one', 'two'] + (['extra'] if self.extra_device else [])
                views = []
                for name in names:
                    held = self.transition and (not self.feed['known'] or name in self.feed['devices'])
                    driving = self.driving and not held
                    views.append({'name': name, 'desired': {
                        'output': 'drive' if driving else 'shadow',
                        'outputProblem': 'v1_interlock' if held else None, 'enabled': True,
                        'mode': {'value': 'play' if self.playing else 'pause'}},
                        'effective': {'scene': self.active_scene, 'phase': 'running'},
                        'health': {'state': 'online' if driving else 'shadow'}})
                if self.commands and self.commands[-1][-1] == 'pixdcon' and self.transition:
                    self.verification_reads.append((copy.deepcopy(self.feed), copy.deepcopy(views)))
                return views
        if port == 8080 and self.v1_state == 'running':
            if route == '/api/config':
                return {'devices': self.effective}
            if route == '/api/status':
                return {'deviceHealth': self.health}
        raise OSError('fixture route unavailable')

    def assert_refused_without_mutations(self):
        with self.assertRaises(Exception):
            self.tool.main(['retire'])
        self.assertEqual(self.tool.CONFIG.read_bytes(), self.original)
        self.assertFalse(self.tool.BACKUPS.exists())
        self.assertEqual(self.commands, [])
        self.assertEqual(self.v1_state, 'running')

    def test_retire_order_backup_permissions_atomic_metadata_and_rollback(self):
        original_stat = self.tool.CONFIG.stat()
        inode = original_stat.st_ino
        self.tool.main(['retire'])
        current = json.loads(self.tool.CONFIG.read_bytes())
        expected = copy.deepcopy(self.config)
        expected['mqtt']['statusBaseTopic'] = expected['mqtt']['baseTopic']
        self.assertEqual(current, expected)
        self.assertNotEqual(self.tool.CONFIG.stat().st_ino, inode)
        self.assertEqual(self.v1_state, 'exited')
        self.assertFalse(self.transition)
        self.assertEqual(self.commands, [('stop', '--time', '10', 'pixdcon'),
                                        ('update', '--restart=no', 'pixdcon'),
                                        ('restart', '--time', '10', 'pixdcon2-edge')])
        self.assertEqual(self.restart_policy, 'no')
        directory, raw, metadata = self.tool.load_backup()
        self.assertEqual(raw, self.original)
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((directory / 'config.json').stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((directory / 'metadata.json').stat().st_mode), 0o600)
        self.assertEqual(metadata['uid'], original_stat.st_uid)
        self.assertEqual(metadata['gid'], original_stat.st_gid)
        self.assertEqual(stat.S_IMODE(self.tool.CONFIG.stat().st_mode), 0o640)
        self.tool.main(['rollback'])
        self.assertEqual(self.tool.CONFIG.read_bytes(), self.original)
        self.assertEqual(self.tool.CONFIG.stat().st_uid, original_stat.st_uid)
        self.assertEqual(self.tool.CONFIG.stat().st_gid, original_stat.st_gid)
        self.assertEqual(stat.S_IMODE(self.tool.CONFIG.stat().st_mode), 0o640)
        self.assertTrue(self.transition)
        self.assertEqual(self.commands[-3:], [('restart', '--time', '10', 'pixdcon2-edge'),
                                             ('update', '--restart=unless-stopped', 'pixdcon'),
                                             ('start', 'pixdcon')])
        self.assert_rollback_proven()
        self.assertNotIn('DO_NOT_PRINT_CONFIG', self.stdout.getvalue() + self.stderr.getvalue())

    def assert_rollback_proven(self):
        self.assertEqual(self.restart_policy, 'unless-stopped')
        self.assertEqual(self.writes[-2:], [('v2-stop', ['one', 'two']), ('v1', [])])
        self.assertEqual(self.retained, [])
        self.assertTrue(self.transition)
        self.assertTrue(self.verification_reads, 'rollback must read API proof after v1 publishes last')
        feed, views = self.verification_reads[-1]
        self.assertEqual(feed, {'known': True, 'devices': [], 'connection': self.connection})
        self.assertTrue(all(d['desired']['output'] == 'drive' for d in views))
        self.assertIn('rollback=verified', self.stdout.getvalue())

    def test_rollback_restarts_already_running_v1_after_v2_stop_flush(self):
        self.tool.main(['retire'])
        # Reverting the closure starts both containers; ended v2 publishes last.
        self.docker('start', 'pixdcon')
        self.publish('v2-periodic', ['one', 'two'])
        self.tool.main(['rollback'])
        self.assertEqual(self.commands[-1], ('restart', 'pixdcon'))
        self.assert_rollback_proven()

    def mutant(self, source):
        mutant = types.ModuleType('retirement_mutant')
        exec(compile(source, str(SCRIPT), 'exec'), mutant.__dict__)
        for key in ('CONFIG', 'BACKUPS', 'LOCK', 'COMPOSE', 'WAIT_SECONDS', 'docker', 'api'):
            setattr(mutant, key, getattr(self.tool, key))
        return mutant

    def test_must_fail_old_order_leaves_retained_full_list_and_is_refused(self):
        self.tool.main(['retire'])
        sequence = """        docker('restart', '--time', '10', 'pixdcon2-edge')
        docker('update', '--restart=unless-stopped', 'pixdcon')
        # v2's old process flushes its full retained list on stop. Publish v1's
        # empty list LAST, including when compose already started v1 at switch-back.
        docker('restart' if container_state('pixdcon') == 'running' else 'start', 'pixdcon')"""
        old_order = """        docker('start', 'pixdcon')
        docker('restart', '--time', '10', 'pixdcon2-edge')"""
        self.assertIn(sequence, SOURCE)
        mutant = self.mutant(SOURCE.replace(sequence, old_order))
        with self.assertRaisesRegex(mutant.Refused, 'rollback_verification_timeout'):
            mutant.main(['rollback'])
        self.assertEqual(self.retained, ['one', 'two'])
        self.assertTrue(all(d['desired']['output'] == 'shadow'
                            for d in self.api(8082, '/api/v2/devices')))
        self.assertNotIn('rollback=verified', self.stdout.getvalue())

    def test_must_fail_no_verification_is_rejected_by_proof_oracle(self):
        self.tool.main(['retire'])
        verification = "        verify_rollback(names, config['mqtt']['baseTopic'])\n"
        self.assertIn(verification, SOURCE)
        mutant = self.mutant(SOURCE.replace(verification, ''))
        mutant.main(['rollback'])
        # A success string alone must not satisfy the normal success oracle.
        with self.assertRaisesRegex(AssertionError, 'must read API proof'):
            self.assert_rollback_proven()

    def test_rollback_rejects_nonempty_unknown_stale_or_disconnected_feed(self):
        self.tool.main(['retire'])
        original_api = self.api
        for invalid in ('nonempty', 'unknown', 'stale', 'disconnected', 'transition_off', 'not_driving'):
            with self.subTest(invalid=invalid):
                def invalid_proof(port, route):
                    answer = original_api(port, route)
                    if route == '/api/v2/status':
                        if invalid == 'nonempty':
                            answer['v1']['devices'] = ['one']
                        elif invalid == 'unknown':
                            answer['v1']['known'] = False
                        elif invalid == 'stale':
                            answer['v1']['connection'] -= 1
                        elif invalid == 'disconnected':
                            answer['mqtt']['state'] = 'offline'
                        elif invalid == 'transition_off':
                            answer['v1']['transition'] = False
                    elif route == '/api/v2/devices' and invalid == 'not_driving':
                        answer[0]['desired']['output'] = 'shadow'
                    return answer

                with patch.object(self.tool, 'api', side_effect=invalid_proof):
                    with self.assertRaisesRegex(self.tool.Refused, 'rollback_verification_timeout'):
                        self.tool.main(['rollback'])
                self.assertNotIn('rollback=verified', self.stdout.getvalue())
                self.assertIn("ssh mba@hsb1.lan 'bash -s' -- rollback ", self.stderr.getvalue())
                self.assertIn(' < hosts/hsb1/bin/pixdcon-handover.sh', self.stderr.getvalue())

    def test_rollback_cannot_report_success_if_api_stays_down(self):
        self.tool.main(['retire'])
        self.api_available = False
        self.recover_api_on_restart = False
        with self.assertRaisesRegex(self.tool.Refused, 'rollback_verification_timeout'):
            self.tool.main(['rollback'])
        self.assertNotIn('rollback=verified', self.stdout.getvalue())

    def test_play_mode_and_active_scene_required(self):
        for flag, value in [('playing', False), ('active_scene', None)]:
            with self.subTest(flag=flag):
                previous = getattr(self, flag)
                setattr(self, flag, value)
                self.assert_refused_without_mutations()
                setattr(self, flag, previous)

    def test_v1_effective_overlay_device_blocks_retirement(self):
        self.effective = [{'name': 'overlay-only-device'}]
        self.assert_refused_without_mutations()

    def test_v1_render_loop_blocks_even_when_effective_config_empty(self):
        self.health = {'one': {}}
        self.assert_refused_without_mutations()

    def test_missing_api_evidence_blocks_retirement(self):
        self.api_available = False
        self.assert_refused_without_mutations()

    def test_all_devices_must_drive(self):
        self.driving = False
        self.assert_refused_without_mutations()

    def test_overlay_only_v2_device_blocks_retirement(self):
        self.extra_device = True
        self.assert_refused_without_mutations()

    def test_invalid_shadow_or_disconnected_runtime_blocks_retirement(self):
        for flag, value in [('valid', False), ('shadow', True), ('connected', False)]:
            with self.subTest(flag=flag):
                setattr(self, flag, value)
                self.assert_refused_without_mutations()
                setattr(self, flag, not value)

    def test_empty_config_does_not_vacuously_pass(self):
        self.config['devices'] = []
        self.write_config(self.config)
        self.original = self.tool.CONFIG.read_bytes()
        self.assert_refused_without_mutations()

    def test_stop_failure_preserves_config_and_prints_exact_backup_recovery(self):
        self.fail_command = 'stop'
        with self.assertRaises(self.tool.Refused):
            self.tool.main(['retire'])
        self.assertEqual(self.tool.CONFIG.read_bytes(), self.original)
        directory, _, _ = self.tool.load_backup()
        self.assertIn('rollback ' + str(directory), self.stderr.getvalue())
        hint = self.stderr.getvalue()
        self.assertIn("ssh mba@hsb1.lan 'bash -s' -- rollback " + str(directory)
                      + ' < hosts/hsb1/bin/pixdcon-handover.sh', hint)
        self.assertLess(hint.index('docker restart --time 10 pixdcon2-edge'),
                        hint.index('docker restart pixdcon'))
        self.assertIn('sudo nix-env -p /nix/var/nix/profiles/system --set <recorded-system-path>', hint)
        self.assertIn('then revert the PR on main', hint)

    def test_restart_failure_can_rollback_with_api_down(self):
        self.fail_command = 'restart'
        with self.assertRaises(self.tool.Refused):
            self.tool.main(['retire'])
        self.assertEqual(self.v1_state, 'exited')
        self.api_available = False
        self.fail_command = None
        self.tool.main(['rollback'])
        self.assertEqual(self.tool.CONFIG.read_bytes(), self.original)
        self.assertEqual(self.v1_state, 'running')

    def test_transition_must_end_after_restart(self):
        self.force_transition = True
        with self.assertRaisesRegex(self.tool.Refused, 'v2_verification_timeout'):
            self.tool.main(['retire'])
        self.assertIn('rollback ', self.stderr.getvalue())
        self.assertNotIn('retired=yes', self.stdout.getvalue())

    def test_rollback_refuses_port_8080_before_changing_config(self):
        self.tool.main(['retire'])
        self.commands.clear()
        self.port = 8080
        self.tool.COMPOSE.write_text(json.dumps({'services': {
            'pixdcon2-edge': {'environment': ['WEB_PORT=8080']}}}))
        raw = self.tool.CONFIG.read_bytes()
        with self.assertRaises(self.tool.Refused):
            self.tool.main(['rollback'])
        self.assertEqual(self.tool.CONFIG.read_bytes(), raw)
        self.assertEqual(self.commands, [])
        self.assertIn('pre-PIXD-117 system generation', self.stderr.getvalue())

    def test_rollback_refuses_missing_v1_before_changing_config(self):
        self.tool.main(['retire'])
        self.commands.clear()
        self.v1_state = 'absent'
        raw = self.tool.CONFIG.read_bytes()
        with self.assertRaises(self.tool.Refused):
            self.tool.main(['rollback'])
        self.assertEqual(self.tool.CONFIG.read_bytes(), raw)
        self.assertEqual(self.commands, [])

    def test_rollback_chooses_newest_complete_backup_and_accepts_explicit_backup(self):
        first = self.tool.backup_config(self.original)
        self.tool.BACKUPS.joinpath('pixd117-99999999-incomplete').mkdir()
        second = self.tool.BACKUPS / 'pixd117-99999998-complete'
        first.rename(second)
        self.assertEqual(self.tool.load_backup()[0], second)
        self.tool.main(['rollback', str(second)])
        self.assertEqual(self.tool.CONFIG.read_bytes(), self.original)

    def test_newest_backup_uses_completion_time_not_random_suffix(self):
        first = self.tool.backup_config(self.original)
        second = self.tool.backup_config(self.original)
        first_mtime = (first / 'complete').stat().st_mtime_ns
        os.utime(second / 'complete', ns=(first_mtime + 1_000_000, first_mtime + 1_000_000))
        self.assertEqual(self.tool.load_backup()[0], second)

    def test_atomic_failure_after_stop_keeps_backup_and_supports_rollback(self):
        with patch.object(self.tool.os, 'replace', side_effect=OSError('fixture rename refused')):
            with self.assertRaises(OSError):
                self.tool.main(['retire'])
        self.assertEqual(self.v1_state, 'exited')
        self.assertEqual(self.tool.CONFIG.read_bytes(), self.original)
        self.assertEqual(list(self.tool.CONFIG.parent.glob('.pixd117-*')), [])
        self.tool.main(['rollback'])
        self.assertEqual(self.v1_state, 'running')

    def test_simultaneous_retirement_is_refused(self):
        with self.tool.LOCK.open('a') as lock:
            self.tool.fcntl.flock(lock, self.tool.fcntl.LOCK_EX | self.tool.fcntl.LOCK_NB)
            with self.assertRaisesRegex(self.tool.Refused, 'already_running'):
                self.tool.main(['retire'])
        self.assertEqual(self.commands, [])

    def test_post_restart_device_failure_is_not_success(self):
        original_docker = self.docker

        def lose_drive_after_restart(*args):
            result = original_docker(*args)
            if args[0] == 'restart':
                self.driving = False
            return result

        with patch.object(self.tool, 'docker', side_effect=lose_drive_after_restart):
            with self.assertRaisesRegex(self.tool.Refused, 'verification_timeout'):
                self.tool.main(['retire'])
        self.assertNotIn('retired=yes', self.stdout.getvalue())

    def test_ambiguous_v2_api_is_rejected(self):
        original_api = self.api

        def both_ports(port, route):
            if route == '/api/v2/status':
                return original_api(8082, route)
            return original_api(port, route)

        with patch.object(self.tool, 'api', side_effect=both_ports):
            self.assert_refused_without_mutations()

    def test_corrupt_backup_is_rejected(self):
        backup = self.tool.backup_config(self.original)
        (backup / 'config.json').write_text('{}')
        with self.assertRaisesRegex(self.tool.Refused, 'backup_digest_mismatch'):
            self.tool.main(['rollback'])
        self.assertEqual(self.commands, [])

    def test_atomic_update_detects_concurrent_save_and_cleans_own_tempfile(self):
        backup = self.tool.backup_config(self.original)
        metadata = self.tool.load_backup(backup)[2]
        self.write_config({'concurrent': True})
        with self.assertRaisesRegex(self.tool.Refused, 'changed_during_retirement'):
            self.tool.atomic_config(self.original, metadata, expected=self.original)
        self.assertEqual(json.loads(self.tool.CONFIG.read_bytes()), {'concurrent': True})
        self.assertEqual(list(self.tool.CONFIG.parent.glob('.pixd117-*')), [])

    def test_status_readonly_on_both_ports_and_after_v1_removal(self):
        for port in (8082, 8080):
            self.port = port
            self.v1_state = 'running' if port == 8082 else 'absent'
            self.tool.main(['status'])
        self.assertEqual(self.commands, [])
        self.assertEqual(self.tool.CONFIG.read_bytes(), self.original)
        self.assertFalse(self.tool.BACKUPS.exists())
        self.assertFalse(self.tool.LOCK.exists())
        self.assertIn('v2_api_port=8082', self.stdout.getvalue())
        self.assertIn('v2_api_port=8080', self.stdout.getvalue())
        self.assertIn('v1_container=absent', self.stdout.getvalue())
        self.assertNotIn('DO_NOT_PRINT_CONFIG', self.stdout.getvalue())

    def test_status_does_not_claim_success_without_api(self):
        self.api_available = False
        self.tool.main(['status'])
        self.assertIn('retirement_verified=no', self.stdout.getvalue())
        self.assertNotIn('retirement_verified=yes', self.stdout.getvalue())

    def test_post_switch_status_verifies_ended_transition_and_devices(self):
        self.tool.main(['retire'])
        self.port = 8080
        self.v1_state = 'absent'
        self.tool.main(['status'])
        self.assertIn('retirement_verified=yes', self.stdout.getvalue())


if __name__ == '__main__':
    unittest.main()
