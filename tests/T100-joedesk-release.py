#!/usr/bin/env python3
"""OPS-354 release-set consistency and evaluation-only refactor proof."""
import argparse
import json
import hashlib
import pathlib
import re
import subprocess
import tempfile
import copy
import importlib.util
import shutil
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
RELEASE = ROOT / 'hosts/csb0/joedesk-release.json'
BASELINE = '68ae68464c9930c740be70c82b141e3a08f2319e'
# OPS-408: exact pre-r17 runtime, including the release-set wiring.
HSB0_BASELINE = "67e15fad20c946975e9ce9012ee3d103af0fd18d"
HSB0_IMAGE = 'hsb0-joe-board-pusher:household-v2-switch-set-r16d-202610201800'
CANDIDATE_IMAGE = 'hsb0-joe-board-pusher:household-v2-switch-set-r24-202611172230'
LEGACY = 'db621bf7f00a4c609b0930ef7d5020f3c8935ee9'
PUBLISHED = '6de15a0fbf8d62e3f9c05f06afa87400844e2192'
PUBLISHED_TREE = '846f7b02639fa5ac869ff6465899b4423df4bb63'
DEPLOYED_CONTRACT_SET_SHA256 = 'c266b39e33e6e15be491263b0ca3575598dd264da3e1a9f6d5a147fc9f1bd49b'
DEPLOYED_CONTRACTS_CANONICAL_SHA256 = '654bda444458362836f659ab73380af409beaa226b07eb317a44f0e0beff6930'
DEPLOYED_CONTRACT_MANIFEST_REVISION = 11
PUBLISHED_CONTRACT_SET_SHA256 = 'abcfb3ede5712751d18d38b22a26805e05b6eef1d2e6e7f50f643bd792f4f84f'
PUBLISHED_CONTRACTS_JSON_SHA256 = '2d1285a27a74db80df8d843aec98209a6376dd2ea0b742800ad95e073e14c973'
PUBLISHED_CONTRACT_MANIFEST_REVISION = 12
SHA = re.compile(r'[0-9a-f]{64}')
REV = re.compile(r'[0-9a-f]{40}')


def require(value, reason):
    if not value:
        raise AssertionError(reason)


def hsb0_runtime(release, hsb0_config):
    # hsb0 follows the release set, and its stager uses the pusher image of the selected set. `previous` names the
    # flat-net downstream pins, kept as history only (OPS-410): hsb0 must never select them.
    require('joeRelease' in hsb0_config, 'hsb0 must follow the release set')
    require(release['active'] in ('current', 'v2'), 'hsb0 must not select the historical previous set')
    stage_image = re.search(r'services\.joe-household-v2-stage = \{.*?image = ([^;]+);', hsb0_config, re.S)[1]
    require(stage_image == 'joeSet.pusher.image', 'stager must follow the release-set pusher pin')


def hsb0_runtime_regressions():
    release = json.loads(RELEASE.read_text())
    following = 'let joeRelease = x; in services.joe-household-v2-stage = { image = joeSet.pusher.image; };'
    for selected in ('current', 'v2'):
        hsb0_runtime(dict(release, active=selected), following)
    literal = following.replace('joeSet.pusher.image', json.dumps(HSB0_IMAGE))
    negatives = [
        ('previous', following, 'historical previous set'),
        ('previous', literal.replace('joeRelease', 'other'), 'must follow the release set'),
        ('v2', literal.replace('joeRelease', 'other'), 'must follow the release set'),
        ('v2', literal, 'release-set pusher pin'),
    ]
    for selected, config, reason in negatives:
        try:
            hsb0_runtime(dict(release, active=selected), config)
        except AssertionError as error:
            require(reason in str(error), 'hsb0 runtime rejected for the wrong reason: ' + str(error))
        else:
            raise AssertionError('invalid hsb0 runtime state passed: ' + reason)
    print('hsb0_runtime=release-set negatives=%d' % len(negatives))


def check(source=None):
    release = json.loads(RELEASE.read_text())
    require(release['schema'] == 'nixcfg.joedesk-release-set.v1', 'release set schema')
    require(set(release['sets']) == {'current', 'v2', 'previous'}, 'three explicit release sets')
    for name in ('pusher', 'executor'):
        require(release['sets']['current'][name]['image'] == HSB0_IMAGE, name + ': current image must be the r16d switch set')
    hsb0_config = (ROOT / 'hosts/hsb0/configuration.nix').read_text()
    hsb0_runtime(release, hsb0_config)
    fixture = (ROOT / 'tests/paper-desk-executor-eval.nix').read_text()
    require(CANDIDATE_IMAGE in fixture, 'executor fixture must identify the r17 candidate')
    # The executor eval fixture must evaluate to the EFFECTIVE hsb0 pusher image of this release state.
    block = re.search(r'joe-board-pusher\.image =\s*(let.*?in\s*release\.sets\.\$\{release\.active\}\.pusher\.image);', fixture, re.S)
    require(block, 'executor fixture must select the effective hsb0 runtime set')
    expr = block[1].replace('../hosts/csb0/joedesk-release.json', str(RELEASE))
    fixture_image = subprocess.check_output(['nix', 'eval', '--impure', '--raw', '--expr', expr], cwd=ROOT, text=True).strip()
    effective = release['sets'][release['active']]['pusher']['image']
    require(fixture_image == effective, 'executor fixture image differs from the effective hsb0 pusher image')
    active = release['sets'][release['active']]
    lock = json.loads((ROOT / 'flake.lock').read_text())
    require(active['board']['rev'] == lock['nodes']['joedesk']['locked']['rev'], 'active board disagrees with lock')
    url_rev = re.search(r'joedesk = \{\s*url = \"github:markus-barta/joedesk/([0-9a-f]{40})\";', (ROOT / 'flake.nix').read_text())[1]
    require(active['board']['rev'] == url_rev, 'active source disagrees with flake URL')
    for item in release['sets'].values():
        board = item['board']
        require(REV.fullmatch(board['rev']), 'board revision is not immutable')
        if board['data_schema'] == 'v1':
            require(board['rev'] == LEGACY and board['version_scheme'] == 'calendar' and board['version'] == '26.09.21.12.00' and board['release_sequence'] == 23 and board['tag'] is None, 'legacy anchor/history changed')
            require(item['contracts'] is None and board['public_health'] is False, 'v1 has no v2 contract or public health')
        else:
            require(board['data_schema'] == 'v2', 'unknown board data schema')
            require(board['rev'] == PUBLISHED, 'published v2 revision mismatch')
            require(board['version_scheme'] == 'inspr-calver-3' and board['version'] == '261229204934.0.0' and board['release_sequence'] == 96, 'published canonical CalVer3 metadata mismatch')
            contracts = item['contracts']
            canonical = json.dumps(contracts, sort_keys=True, separators=(',', ':')).encode()
            require(hashlib.sha256(canonical).hexdigest() == DEPLOYED_CONTRACTS_CANONICAL_SHA256,
                    'deployed downstream contract declaration mismatch')
            digest = contracts['contract_set_sha256']
            require(SHA.fullmatch(digest) and digest == DEPLOYED_CONTRACT_SET_SHA256, 'deployed downstream contract digest mismatch')
            require(contracts['manifest_revision'] == DEPLOYED_CONTRACT_MANIFEST_REVISION, 'deployed downstream contract manifest revision mismatch')
            expected = {'data': ['inspr.joe.household.v2'], 'history': ['inspr.joe.household.history.v2'], 'results': ['inspr.joe.household.results.v2'], 'fleet-config': ['inspr.joe.fleet-config.v1'], 'healthz': ['inspr.joe.healthz.v2']}
            require(contracts['compatibility'] == expected and contracts['participants']['board']['accepts'] == expected, 'exact compatibility IDs required')
            for participant in ('pusher', 'executor'):
                require(contracts['participants'][participant]['required_contract_set_sha256'] == digest, 'participant digest mismatch')
        if item is active:
            for name in ('pusher', 'executor'):
                require(item[name] and REV.fullmatch(item[name]['nixcfg_rev']) and REV.fullmatch(item[name]['source_tree']) and item[name]['image'], 'active downstream pins missing')
            require(board['image'] == 'csb0-joe-board:source-' + board['rev'], 'active board image pin')
            require(item['pusher']['image'] == item['executor']['image'], 'executor runtime must match the pinned pusher image')
    if source:
        candidate_version = json.loads((source / 'release.json').read_text())
        for field in ('version_scheme', 'version', 'release_sequence'):
            require(release['sets']['v2']['board'][field] == candidate_version[field], 'candidate version metadata mismatch')
        contracts_bytes = (source / 'release/contracts.json').read_bytes()
        require(hashlib.sha256(contracts_bytes).hexdigest() == PUBLISHED_CONTRACTS_JSON_SHA256, 'published contracts.json hash mismatch')
        expected = json.loads(contracts_bytes)
        require(expected['contract_set_sha256'] == PUBLISHED_CONTRACT_SET_SHA256, 'published contract-set digest mismatch')
        require(expected['manifest_revision'] == PUBLISHED_CONTRACT_MANIFEST_REVISION, 'published contract manifest revision mismatch')
        # Release 96 keeps both published revision-12 hashes from release 95.
        # The deployed release-49 declaration (revision 11) is
        # unchanged from releases 56 through 95; downstream runtime pins do not move.
        deployed_contracts = release['sets']['v2']['contracts']
        normalized = copy.deepcopy(expected)
        normalized['contract_set_sha256'] = DEPLOYED_CONTRACT_SET_SHA256
        normalized['manifest_revision'] = DEPLOYED_CONTRACT_MANIFEST_REVISION
        for participant in ('pusher', 'executor', 'producer'):
            require(expected['participants'][participant]['required_contract_set_sha256'] == PUBLISHED_CONTRACT_SET_SHA256, 'published participant contract digest mismatch')
            normalized['participants'][participant]['required_contract_set_sha256'] = DEPLOYED_CONTRACT_SET_SHA256
            status = expected['participants'][participant]['status']
            require(status.count('revision 12') == 1 and status.count('rev-12') == 1,
                    'published participant status must name revision 12 exactly')
            normalized['participants'][participant]['status'] = status.replace('revision 12', 'revision 11').replace('rev-12', 'rev-11')
        require(deployed_contracts == normalized, 'published contract change exceeds the declared digest/revision/status transition')
        revision = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
        require(release['sets']['v2']['board']['rev'] == revision, 'candidate revision mismatch')
        tree = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD^{tree}'], text=True).strip()
        require(tree == PUBLISHED_TREE, 'published source tree mismatch')
    return release


def evaluation_proof():
    # Compare the release refactor with the recorded baseline declarations against the SAME
    # compose spec. Item 1's intentional routing change is outside this proof.
    # Stubs affect only external source/service paths, identically on both sides.
    update = 'update = a: b: a // builtins.mapAttrs (n: v: if builtins.hasAttr n a && builtins.isAttrs a.${n} && builtins.isAttrs v then update a.${n} v else v) b;'
    args = '''{ lib = { recursiveUpdate = update; cleanSourceWith = _: "/nix/store/pusher-stand-in"; mkOption = x: x; }; pkgs = {}; config.nixcfg = { paperDeskExecutor.serviceSpec = {}; agentMailbox.serviceSpec = {}; }; inputs.joedesk = { outPath = "/nix/store/joedesk-stand-in"; rev = "''' + LEGACY + '''"; }; }'''
    for relative in ('hosts/csb0/configuration.nix',):
        path = ROOT / relative
        before = subprocess.check_output(['git', 'show', BASELINE + ':' + relative], cwd=ROOT, text=True)
        before = before.replace('import ./docker/compose-spec.nix', 'import ' + str(path.parent / 'docker/compose-spec.nix'))
        with tempfile.TemporaryDirectory(prefix='ops354-eval-') as folder:
            old = pathlib.Path(folder) / 'before.nix'
            old.write_text(before)
            values = []
            for file in (old, path):
                expr = 'let ' + update + ' in (import ' + str(file) + ' ' + args + ').nixcfg.composeStack.spec'
                values.append(subprocess.check_output(['nix', 'eval', '--impure', '--json', '--expr', expr], cwd=ROOT))
            require(values[0] == values[1], relative + ': rendered spec changed in release refactor')
    current = check()['sets']['current']
    actual_image = subprocess.check_output(['nix', 'eval', '--impure', '--raw', '--expr', '(import ' + str(ROOT / 'modules/paper-desk-executor/default.nix') + ' { config = {}; pkgs = {}; lib.mkOption = x: x; }).options.nixcfg.paperDeskExecutor.image.default'], cwd=ROOT, text=True)
    require(current['executor']['image'] == actual_image == HSB0_IMAGE, 'executor default must use the r16d switch set')
    for name in ('pusher', 'executor'):
        pin = current[name]
        tree = subprocess.check_output(['git', 'rev-parse', pin['nixcfg_rev'] + ':' + pin['source_path']], cwd=ROOT, text=True).strip()
        require(tree == pin['source_tree'], 'recorded source tree mismatch')
    # Compare hsb0 with the recorded exact main, including its stage and local
    # mailbox, against 67e15fad and its live r16d switch set.
    hsb0_evaluation_proof()
    print('release_refactor=byte-identical-static-specs executor_default=r16d-main-equal linux_toplevel_drvPath=pending')


def hsb0_evaluation_proof():
    # Reuse the real module evaluator with real Linux packages in a disposable
    # local store. This only evaluates derivations; it never builds or contacts
    # the daemon, network or any host. Source drvPaths bind the closure bytes.
    harness = (ROOT / 'tests/paper-desk-executor-eval.nix').read_text()
    start = harness.index('    specialArgs.pkgs = {')
    end = harness.index('    modules = [', start)
    harness = harness[:start] + '    specialArgs.pkgs = import <nixpkgs> { system = "x86_64-linux"; };\n' + harness[end:]
    harness = harness.replace(
        'extraRestartTriggers = lib.mkOption { type = lib.types.listOf lib.types.str; };',
        'extraRestartTriggers = lib.mkOption { type = lib.types.listOf lib.types.anything; };')
    # Feed the actual host executor options into the real module evaluator too.
    harness = harness.replace('''          nixcfg.paperDeskExecutor = {
            enable = true;
          }''', '''          nixcfg.paperDeskExecutor = (import @ROOT@/hosts/hsb0/configuration.nix {
            inherit lib; pkgs = import <nixpkgs> { system = "x86_64-linux"; }; config = cfg; inputs = {};
          }).nixcfg.paperDeskExecutor''')
    harness = harness[:harness.index('if tailnetContract then\n')] + '''{
      image = cfg.nixcfg.paperDeskExecutor.image;
      executorOptions = builtins.removeAttrs cfg.nixcfg.paperDeskExecutor [ "serviceSpec" ];
      service = cfg.nixcfg.paperDeskExecutor.serviceSpec;
      systemd = cfg.systemd;
      firewall = cfg.networking.firewall;
      users = cfg.users;
      triggers = map (drv: { sourcePath = toString drv; drvPath = drv.drvPath; }) cfg.nixcfg.composeStack.extraRestartTriggers;
      hostCompose = (import @ROOT@/hosts/hsb0/configuration.nix {
        inherit lib; pkgs = import <nixpkgs> { system = "x86_64-linux"; }; config = cfg; inputs = {};
      }).nixcfg.composeStack.spec;
    }
    '''
    with tempfile.TemporaryDirectory(prefix='ops354-hsb0-eval-') as folder:
        folder = pathlib.Path(folder).resolve()
        main = folder / 'main'
        main.mkdir()
        paths = ['hosts/csb0/joedesk-release.json', 'modules/paper-desk-executor', 'modules/tailnet-peers',
                 'modules/agent-mailbox', 'modules/joe-results-producer',
                 'modules/ib-gateway-session', 'hosts/hsb0/configuration.nix',
                 'hosts/hsb0/docker/compose-spec.nix', 'hosts/hsb0/docker/joe-board-pusher']
        archive = subprocess.check_output(['git', 'archive', HSB0_BASELINE, *paths], cwd=ROOT)
        subprocess.run(['tar', '-xf', '-', '-C', str(main)], input=archive, check=True)
        values = []
        for name, source in (('main', main), ('merged', ROOT)):
            expression = folder / (name + '.nix')
            source_harness = harness.replace('../hosts/', str(source / 'hosts') + '/')
            expression.write_text(source_harness.replace('../modules/', str(source / 'modules') + '/').replace('@ROOT@', str(source)))
            values.append(subprocess.check_output([
                'nix', 'eval', '--offline', '--store', str(folder / 'store'), '--impure',
                '--json', '--file', str(expression), '--apply', 'f: f {}'], cwd=ROOT))
        actual = json.loads(values[1])
        for name in ('joe-board-pusher', 'paper-desk-executor', 'joe-household-v2-stage'):
            require(actual['hostCompose']['services'][name]['image'] == HSB0_IMAGE, name + ': evaluated host image must be the r16d switch set')
        require(actual['image'] == HSB0_IMAGE, 'evaluated executor image must be the r16d switch set')
        baseline = json.loads(values[0])
        # The unchanged build-context policy necessarily captures new .mjs bytes.
        # Nothing else may change while current.data_schema remains v1.
        build_changes = []
        for name, service in actual['hostCompose']['services'].items():
            previous = baseline['hostCompose']['services'][name]
            if service.get('build') != previous.get('build'):
                build_changes.append(name)
            service.pop('build', None)
            previous.pop('build', None)
        require(sorted(build_changes) == ['joe-board-pusher', 'joe-household-v2-stage'], 'only pusher-source build contexts may change')
        require(baseline == actual, 'v1 runtime differs from 67e15fad: image, service, units, firewall, users, executor derivations or compose')
        pusher = actual['hostCompose']['services']['joe-board-pusher']
        require(pusher == {
            'container_name': 'joe-board-pusher', 'restart': 'unless-stopped', 'network_mode': 'host',
            'env_file': ['/run/agenix/hsb0-ib-desk-env'], 'image': HSB0_IMAGE, 'pull_policy': 'never',
            'labels': ['com.centurylinklabs.watchtower.enable=false', 'traefik.enable=false'],
            'environment': ['TZ=Europe/Vienna', 'JOE_PUSH_INTERVAL_SEC=30',
                'JOE_EXECUTOR_CLIENT_IDS=[705,700]', 'JOE_V2_STAGE_SOCKET=/run/joe-household-v2/stage.sock'],
            'volumes': ['/run/agenix/joe-board-push-token:/run/secrets/joe-board-push-token:ro',
                '/var/lib/joe-board-pusher:/var/lib/joe-board-pusher:rw', '/var/lib/paper-desk-executor:/var/lib/paper-desk-executor:ro',
                '/run/joe-household-v2:/run/joe-household-v2:rw'],
        }, 'v1 complete pusher runtime golden changed')
        candidate = folder / 'candidate'
        for relative in paths:
            source_path, target = ROOT / relative, candidate / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if source_path.is_dir():
                shutil.copytree(source_path, target, ignore=shutil.ignore_patterns('node_modules', '__pycache__'))
            else:
                shutil.copy2(source_path, target)
        # The archived baseline predates the Restic helper. Only the candidate imports it.
        subprocess.run(['bash', str(ROOT / 'tests/copy-restic-bind-fixture.sh')], cwd=candidate, check=True)
        selected = check()
        selected['active'] = 'v2'
        for participant in ('pusher', 'executor'):
            selected['sets']['v2'][participant] = copy.deepcopy(selected['sets']['current'][participant])
            selected['sets']['v2'][participant]['image'] = CANDIDATE_IMAGE
        (candidate / 'hosts/csb0/joedesk-release.json').write_text(json.dumps(selected))
        expression = folder / 'v2.nix'
        expression.write_text(harness.replace('../modules/', str(candidate / 'modules') + '/')
                              .replace('../hosts/', str(candidate / 'hosts') + '/').replace('@ROOT@', str(candidate)))
        activated = json.loads(subprocess.check_output([
            'nix', 'eval', '--offline', '--store', str(folder / 'store'), '--impure',
            '--json', '--file', str(expression), '--apply', 'f: f {}'], cwd=ROOT))
        services = activated['hostCompose']['services']
        for name in ('joe-board-pusher', 'paper-desk-executor', 'joe-household-v2-stage'):
            require(services[name]['image'] == CANDIDATE_IMAGE, name + ': v2 must select r17')
        require(activated['image'] == CANDIDATE_IMAGE, 'v2 executor option must select r17')
        require('JOE_PUSH_SCHEMA=inspr.joe.household.v2' in services['joe-board-pusher']['environment'], 'v2 schema activation missing')
        require(services['joe-board-pusher']['volumes'] == pusher['volumes'] + [
            '/var/lib/joe-board-pusher/v2:/var/lib/joe-board-pusher/v2:ro'], 'v2 exact nested read-only mount missing')
        stage = services['joe-household-v2-stage']
        require(stage['network_mode'] == 'none' and stage['read_only'] is True
                and '/var/lib/joe-board-pusher/v2:/var/lib/joe-board-pusher/v2:rw' in stage['volumes'], 'stager isolation changed')
        expected_stage = copy.deepcopy(actual['hostCompose']['services']['joe-household-v2-stage'])
        expected_stage['image'] = CANDIDATE_IMAGE
        require({k: v for k, v in stage.items() if k != 'build'} == expected_stage, 'v2 stager behavior changed beyond its selected image')
        # Disabling staging while v2 is active must not select an old v1 sender
        # or remove the read-only bind. The committed cursor still governs POSTs.
        host_path = candidate / 'hosts/hsb0/configuration.nix'
        host_path.write_text(host_path.read_text().replace('joeHouseholdV2StageEnabled = true;', 'joeHouseholdV2StageEnabled = false;'))
        disabled = json.loads(subprocess.check_output([
            'nix', 'eval', '--offline', '--store', str(folder / 'store'), '--impure',
            '--json', '--file', str(expression), '--apply', 'f: f {}'], cwd=ROOT))
        services = disabled['hostCompose']['services']
        require('joe-household-v2-stage' not in services, 'disabled stager remains present')
        require(services['joe-board-pusher']['image'] == disabled['image'] == CANDIDATE_IMAGE, 'disabled stager selected a v1-only runtime')
        require('JOE_PUSH_SCHEMA=inspr.joe.household.v2' in services['joe-board-pusher']['environment'], 'disabled stager removed v2 mode')
        require('/var/lib/joe-board-pusher/v2:/var/lib/joe-board-pusher/v2:ro' in services['joe-board-pusher']['volumes'], 'disabled stager removed read-only mount')
        print('ops408_v1_runtime=67e15fad-identical_except_build v2_images=r17 schema=v2 pusher_v2_mount=ro stager_v2_mount=rw disabled_stager=v2_fail_closed')
        require(actual['hostCompose']['services']['paper-desk-executor'] == actual['service'], 'host executor service mismatch')
        print('hsb0_v1_runtime_equality=image,options,service,units,firewall,users,executor_source_drvPaths,compose_except_build sha256=' + hashlib.sha256(json.dumps(actual, sort_keys=True).encode()).hexdigest())


def selector_regressions():
    # Evaluate the actual csb0 declaration with isolated release JSON fixtures.
    # No flake mutation, daemon access or NixOS build is needed.
    module_path = ROOT / 'tests/T76-joe-slash-routing.py'
    spec = importlib.util.spec_from_file_location('joe_routing', module_path)
    routing = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(routing)
    release = check()
    update = 'update = a: b: a // builtins.mapAttrs (n: v: if builtins.hasAttr n a && builtins.isAttrs a.${n} && builtins.isAttrs v then update a.${n} v else v) b;'
    for selected in ('current', 'previous', 'v2'):
        fixture = copy.deepcopy(release)
        fixture['active'] = selected
        active = fixture['sets'][selected]
        if selected == 'v2':
            # Synthetic downstream pins exercise evaluation; never producer sign-off.
            active['board']['image'] = 'csb0-joe-board:source-' + active['board']['rev']
            for name in ('pusher', 'executor'):
                active[name] = copy.deepcopy(fixture['sets']['current'][name])
        with tempfile.TemporaryDirectory(prefix='ops354-selector-') as folder:
            folder = pathlib.Path(folder).resolve()
            release_path = folder / 'release.json'
            release_path.write_text(json.dumps(fixture))
            config = (ROOT / 'hosts/csb0/configuration.nix').read_text()
            config = config.replace('./joedesk-release.json', str(release_path))
            config = config.replace('import ./docker/compose-spec.nix', 'import ' + str(ROOT / 'hosts/csb0/docker/compose-spec.nix'))
            config = config.replace('import ../../lib/hostdash-pharos.nix', 'import ' + str(ROOT / 'lib/hostdash-pharos.nix'))
            module = folder / 'configuration.nix'
            module.write_text(config)
            args = '''{ lib.recursiveUpdate = update; pkgs = {}; config = {}; inputs.joedesk = { outPath = "/nix/store/joedesk-selector-fixture"; rev = "''' + active['board']['rev'] + '''"; }; }'''
            expr = 'let ' + update + ' in (import ' + str(module) + ' ' + args + ').nixcfg.composeStack.spec.services.joe-board'
            service = json.loads(subprocess.check_output(['nix', 'eval', '--impure', '--json', '--expr', expr], cwd=ROOT))
            contract = {'service': service, 'excludeFromPull': ['joe-board']}
            # Only the Dockerfile I/O is stubbed: image, policy and immutable-path
            # assertions run unchanged against the real evaluated host declaration.
            with patch.object(pathlib.Path, 'is_file', return_value=True):
                routing.verify_pinned_build(contract, fixture, active['board']['rev'])
                broken = copy.deepcopy(contract)
                broken['service']['pull_policy'] = 'build'
                try:
                    routing.verify_pinned_build(broken, fixture, active['board']['rev'])
                except routing.ContractError:
                    pass
                else:
                    raise AssertionError('incorrect release policy passed')
                broken = copy.deepcopy(contract)
                broken['service']['image'] = 'wrong-image'
                try:
                    routing.verify_pinned_build(broken, fixture, active['board']['rev'])
                except routing.ContractError:
                    pass
                else:
                    raise AssertionError('incorrect release image passed')
    probes = []
    def fake_request(opener, url, method='GET', extra_headers=None):
        probes.append((url, method, extra_headers or {}))
        if '/joe?' in url or url.endswith('/joe'):
            return 301, {'Location': url.replace('/joe', '/joe/', 1)}
        return 302, {'Location': '/oauth2/start'}
    with patch.object(routing, 'request_without_redirects', side_effect=fake_request):
        routing.verify_live('v1')
    for route in ('/joe/', '/joe/data.json', '/joe/history.json', '/joe/joe.css'):
        require(any(url.endswith(route) and not headers for url, _, headers in probes), 'missing v1 anonymous live probe')
        require(any(url.endswith(route) and 'X_Auth_Request_User' in headers and 'X.Auth.Request.User' in headers and 'X-Forwarded_User' in headers for url, _, headers in probes), 'missing alias live negative probe')
    require(not any('/healthz' in url for url, _, _ in probes), 'v1 must not require public v2 health')
    for schema in ('v1', 'v2'):
        fixture = copy.deepcopy(release)
        fixture['sets'][fixture['active']]['board']['data_schema'] = schema
        argv = ['T76', '--labels-only', '--live'] + (['--joedesk-source', '/fixture'] if schema == 'v2' else [])
        with patch.object(routing, 'RELEASE_SET') as path_mock, \
             patch.object(routing.sys, 'argv', argv), \
             patch.object(routing, 'load_joe_labels', return_value={}), \
             patch.object(routing, 'verify_rendered_contract'), \
             patch.object(routing, 'verify_live') as live, \
             patch.object(routing, 'verify_release_smoke') as delegate, \
             patch('builtins.print'):
            path_mock.read_text.return_value = json.dumps(fixture)
            routing.main()
            live.assert_called_once_with(schema)
            require(delegate.call_count == (1 if schema == 'v2' else 0), 'live delegate must follow active schema')
    workflow = (ROOT / '.github/workflows/check.yml').read_text()
    for name in ('T100-joedesk-release.py', 'T101-joedesk-operations.mjs', 'T102-joedesk-host-gate.mjs'):
        require(name in workflow, 'JoeDesk regression test missing from CI: ' + name)
    print('release_selector_fixtures=current,previous,v2 live_mode_fixtures=v1,v2 alias_negatives=ok')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--joedesk-source', type=pathlib.Path)
    parser.add_argument('--prove-current', action='store_true', help='pre-cutover byte equality against baseline HEAD')
    args = parser.parse_args()
    check(args.joedesk_source)
    hsb0_runtime_regressions()
    selector_regressions()
    if args.prove_current:
        evaluation_proof()
    print('joedesk_release_set=ok')
