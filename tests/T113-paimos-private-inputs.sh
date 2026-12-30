#!/usr/bin/env bash
# OPS-480: offline CI structure and real composite-script failure fixtures.
set -euo pipefail
if [ "${BASH_VERSINFO[0]}" -lt 5 ]; then
  printf '%s: run this contract under Bash 5 (found %s)\n' "${0##*/}" "$BASH_VERSION" >&2
  exit 2
fi
repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$repo_root"
CONTRACT_BASH="$BASH" python3 -B - <<'PY'
import copy
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile


def yaml(path):
    # Match test_pharos_ci.py: runner Ruby/Psych, no downloaded Python packages.
    return json.loads(subprocess.check_output([
        'ruby', '-rjson', '-rpsych', '-e',
        'puts JSON.generate(Psych.load_file(ARGV[0]))', str(path),
    ], text=True))


action_path = Path('.github/actions/paimos-private-inputs/action.yml')
assert action_path.is_file()
action_text = action_path.read_text()
action = yaml(action_path)
assert action['runs']['using'] == 'composite'
step, = action['runs']['steps']
assert step['shell'] == 'bash'
assert step['env'] == {
    'PAIMOS_DEPLOY_KEY': '${{ inputs.paimos-key }}',
    'REQUIRE_KEYS': '${{ inputs.require-keys }}',
}
assert set(action['inputs']) == {'paimos-key', 'require-keys'}
# NIX-585: the classic repository and its deploy key stay out of CI, and the
# lock holds no Paimos source that this action would not prefetch.
for path in sorted(p for p in Path('.github').rglob('*') if p.is_file()):
    assert not re.search(r'paimos[-_]legacy', path.read_text(errors='replace'), re.I), (path, 'classic Paimos access returned')
real_lock = json.loads(Path('flake.lock').read_text())
paimos_nodes = {name for name, node in real_lock['nodes'].items()
                if node.get('locked', {}).get('repo', '').lower().startswith('paimos')}
assert paimos_nodes == {real_lock['nodes'][real_lock['root']]['inputs']['aeon']}, paimos_nodes
script = step['run']
assert 'flake.lock' in script and '.nodes[.root].inputs.aeon' in script
assert '.owner' in script and '.repo' in script and '.rev' in script and '.narHash' in script
assert '[ "$hash" != "$nar_hash" ]' in script
assert 'GIT_SSH_COMMAND="$ssh_command" timeout --kill-after=10 240 nix flake prefetch --json' in script
# OPS-1176: every action with a private key ends a silent connection by itself. hausnetz-input
# downloads nothing, it hands its command to other steps: those carry their own time limit.
users = [s for j in yaml('.github/workflows/check.yml')['jobs'].values() for s in j.get('steps', [])
         if 'steps.hausnetz-input.outputs' in str(s.get('env', ''))]
assert users and all(s.get('timeout-minutes') == 10 for s in users), users
for name in ('paimos-private-inputs', 'nixcfg-secrets-input', 'hausnetz-input'):
    text = Path(f'.github/actions/{name}/action.yml').read_text()
    assert text.count('-o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 ') == 1, name
    assert text.count('timeout --kill-after=10 240 nix flake prefetch') == text.count('nix flake prefetch') == (name != 'hausnetz-input'), name
assert 'GITHUB_ENV' not in script and 'GITHUB_OUTPUT' not in script
assert '$RUNNER_TEMP/paimos-inputs-ssh.' in script
assert 'ssh-keyscan ' not in script and not re.search(r'\b[0-9a-f]{40}\b', script)
host_key, = re.findall(r'github.com ssh-ed25519 [A-Za-z0-9+/=]+', action_text)
assert host_key in Path('.github/actions/hausnetz-input/action.yml').read_text()
assert host_key in Path('scripts/aeon-pin-gate.py').read_text()

# Scan every workflow and recursively inspect referenced local scripts/actions.
# These jobs run standalone expressions/tools, never the repository flake.
standalone = {
    ('check.yml', 'farbspiel-v3-vm'):
        'standalone NixOS test via verified public <nixpkgs>; no repository flake or private input',
    ('emergency-login-vm.yml', 'emergency-login-vm'):
        'standalone NixOS test via verified public <nixpkgs>; no repository flake or private input',
    ('container-version-vm.yml', 'container-version-vm'):
        'standalone NixOS test via verified public <nixpkgs>; no repository flake or private input',
    ('hausnetz-version-vm.yml', 'hausnetz-version-vm'):
        'standalone NixOS test via verified public <nixpkgs>; no repository flake or private input',
    ('hostdash-export-vm.yml', 'hostdash-export-vm'):
        'standalone NixOS test via verified public <nixpkgs>; no repository flake or private input',
    # T125 parses modules and evaluates hausnetz-cd-eval.nix with stubbed inputs;
    # its PATH-fake transactions/mutants never evaluate the repository flake.
    **{('check.yml', 'pharos-hausnetz-cd-' + mode):
       'offline PATH-fake tests; local parse/eval with stubbed inputs, no repository flake'
       for mode in [*(f'transactions-{n}' for n in range(1, 5)), 'mutants']},
    ('check.yml', 'pharos-hausnetz-cd-coverage'):
        'pure Python shard inventory; textual T125 expansion includes unused local eval modes',
    ('build.yml', 'build'): 'nix-build of pkgs/nixbit/package.nix via <nixpkgs>',
    ('format-check.yml', 'format-check'): 'formatter packages from devenv.lock, eval --file only',
}
# These execute mock subprocesses and inspect workflow YAML; expanding their
# source would mistake fixture strings for actual flake consumers. T125's CD
# fixture writes its own T99 stub; the lock fixture copies recipes and replaces
# every deployment command with PATH fakes. Neither evaluates the repo flake.
offline = {'tests/T113-paimos-private-inputs.sh', 'tests/test_aeon_pin_gate.py',
           'tests/test_pharos_ci.py', 'tests/test_hausnetz_cd.py',
           'tests/test_hsb0_deploy_lock.py'}

# The Pharos release tools move the pin inside this test and never run it, so
# naming it is not a flake consumer there. Everywhere else it still counts.
pin_target = 'tests/T80-shared-flow-activation.sh'
pin_editors = {'scripts/update-pharos-release.sh', 'scripts/prepare-pharos-release-candidates.sh',
               'scripts/select-pharos-release-candidates.sh', 'scripts/pharos-release-metadata.py',
               'tests/T22-pharos-release-update.sh', 'tests/T51-pharos-release-proposals.sh'}


def expand(text, seen=None):
    seen = set() if seen is None else seen
    for name in re.findall(r'(?:tests|scripts)/[\w./-]+\.(?:sh|py|nix)', text):
        if name in seen or name in offline:
            continue
        seen.add(name)
        path = Path(name)
        if path.is_file():
            source = path.read_text().replace('$SCRIPT_DIR/', str(path.parent) + '/')
            if name in pin_editors:
                source = source.replace(pin_target, '')
            text += '\n' + expand(source, seen)
    for name in re.findall(r'\./\.github/actions/[\w/-]+', text):
        if name.endswith('/paimos-private-inputs') or name in seen:
            continue
        seen.add(name)
        path = Path(name) / 'action.yml'
        if path.is_file():
            for nested in yaml(path)['runs']['steps']:
                text += '\n' + expand(nested.get('run', '') + '\n' + nested.get('uses', ''), seen)
    return '\n'.join(line for line in text.splitlines() if not line.lstrip().startswith('#'))


expected_jobs = {
    ('check.yml', 'check'),
    ('check.yml', 'joedesk-contracts'),
    *(('check.yml', f'pharos-contracts-{n}') for n in range(1, 5)),
    ('pharos-system-update.yml', 'propose'),
    ('pharos-release-rollout.yml', 'propose'),
    ('update-flake-lock.yml', 'update-and-merge'),
}
found_jobs = set()
seen_standalone = set()
trusted_keys = "${{ github.actor != 'dependabot[bot]' && (github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository) }}"
for path in sorted(Path('.github/workflows').glob('*')):
    if path.suffix not in ('.yml', '.yaml'):
        continue
    # OPS-911: no workflow may recover the legacy cross-repository PAT.
    assert 'GH_TOKEN_FOR_UPDATES' not in path.read_text().upper(), path
    for name, job in yaml(path)['jobs'].items():
        identity = (path.name, name)
        steps = job.get('steps', [])
        texts = [expand(s.get('run', '') + '\n' + s.get('uses', '')) for s in steps]
        consumers = [i for i, text in enumerate(texts)
                     if re.search(r'\bnix(?:-shell|-build|-instantiate)?(?:\s|[\"\'],\s*[\"\'](?:eval|build|flake))|builtins\.getFlake|\b(?:nixos-rebuild|darwin-rebuild|home-manager|devenv)\s|DeterminateSystems/update-flake-lock@', text)]
        prefetch = [(i, s) for i, s in enumerate(steps)
                    if s.get('uses') == './.github/actions/paimos-private-inputs']
        if identity in standalone:
            combined = '\n'.join(texts)
            assert not re.search(r'builtins\.getFlake|\.#|\bnix\s+flake\s|\b(?:nixos-rebuild|darwin-rebuild|home-manager|devenv)\s', combined), identity
            assert not prefetch and consumers, identity
            seen_standalone.add(identity)
            continue
        if not consumers and not prefetch:
            continue
        found_jobs.add(identity)
        assert len(prefetch) == 1, (identity, 'missing or duplicate prefetch')
        (index, configured), = prefetch
        setups = [i for i, s in enumerate(steps)
                  if s.get('uses') == './.github/actions/pharos-nix'
                  or s.get('uses', '').startswith(('cachix/install-nix-action@', 'DeterminateSystems/nix-installer-action@'))]
        setup, = setups
        assert index == setup + 1, (identity, 'prefetch must follow Nix/public cache setup')
        # The setup's own public-tool fetches are exempt; every later Nix/script
        # consumer (including lock-update actions) must follow private prefetch.
        assert all(index < i for i in consumers if i != setup), (identity, consumers)
        assert configured['with'] == {
            'paimos-key': '${{ secrets.PAIMOS_DEPLOY_KEY }}',
            'require-keys': trusted_keys if path.name == 'check.yml' else 'true',
        }, identity
        assert 'continue-on-error' not in configured
        if name.startswith('pharos-contracts-') or name == 'joedesk-contracts':
            assert configured['if'] == "steps.pin.outputs.pin_only != 'true'", identity
        else:
            assert 'if' not in configured, identity
assert found_jobs == expected_jobs, found_jobs
assert seen_standalone == set(standalone), seen_standalone
workflow = yaml('.github/workflows/check.yml')
jobs = workflow['jobs']
assert sum('bash tests/T113-paimos-private-inputs.sh' in s.get('run', '')
           for job in jobs.values() for s in job.get('steps', [])) == 1
verify = next(s for s in jobs['aeon-pin-gate']['steps'] if 'scripts/aeon-pin-gate.py verify' in s.get('run', ''))
assert verify['env']['PAIMOS_DEPLOY_KEY'] == '${{ secrets.PAIMOS_DEPLOY_KEY }}'
assert 'GH_TOKEN' not in verify['env']
assert jobs['check']['steps'][1]['uses'] == yaml('.github/actions/pharos-nix/action.yml')['runs']['steps'][0]['uses']
# OPS-911: limit each installation to the one repository it serves. Verify
# consumers too, especially the two identities in the Pharos rollout job.
writer = '${{ steps.nixcfg-token.outputs.token }}'
reader = '${{ steps.release-token.outputs.token }}'
for workflow_name in ('update-flake-lock', 'pharos-system-update',
                      'pharos-release-rollout'):
    workflow = yaml(f'.github/workflows/{workflow_name}.yml')
    job, = workflow['jobs'].values()
    steps = job['steps']
    assert 'GH_TOKEN' not in job.get('env', {}), workflow_name
    checkout, = [s for s in steps if s.get('uses', '').startswith('actions/checkout@')]
    assert checkout['with']['persist-credentials'] is False, workflow_name
    if workflow_name == 'pharos-release-rollout':
        assert workflow['permissions'] == {'contents': 'read', 'packages': 'read'}
        assert {s['id']: s['env']['GH_TOKEN'] for s in steps if 'GH_TOKEN' in s.get('env', {})} == {
            'release': reader, 'existing': writer, 'proposals': writer,
        }
        registry = [s for s in steps if 'GHCR_TOKEN' in s.get('env', {})]
        assert len(registry) == 2
        for step, command in zip(registry, ('docker buildx imagetools inspect', 'cosign verify "ghcr.io/')):
            assert step['env']['GHCR_TOKEN'] == '${{ github.token }}'
            assert command in step['run'] and 'DOCKER_CONFIG' in step['run']
        # Exercise the helper with a synthetic credential and no real registry.
        with tempfile.TemporaryDirectory() as tmp:
            fixture = {'PATH': os.environ['PATH'], 'RUNNER_TEMP': tmp,
                       'GITHUB_ACTOR': 'fixture', 'GHCR_TOKEN': 'synthetic'}
            setup = registry[0]['run'].split('image=ghcr.io/', 1)[0]
            subprocess.run([os.environ['CONTRACT_BASH'], '-e', '-c', setup], env=fixture, check=True)
            directory = Path(tmp) / 'pharos-ghcr'
            config = json.loads((directory / 'config.json').read_text())
            assert config == {'credHelpers': {'ghcr.io': 'pharos'}}
            helper = directory / 'docker-credential-pharos'
            assert fixture['GHCR_TOKEN'] not in helper.read_text()
            for server in ('ghcr.io', 'example.org'):
                result = subprocess.run([helper, 'get'], input=server, env=fixture, text=True, capture_output=True)
                if server == 'ghcr.io':
                    assert result.returncode == 0 and json.loads(result.stdout) == {'Username': 'fixture', 'Secret': 'synthetic'}
                else:
                    assert result.returncode != 0 and not result.stdout
    expected = {'nixcfg-token': ('NIXCFG_AUTOMATION', 'markus-barta', 'nixcfg')}
    if workflow_name == 'pharos-release-rollout':
        expected['release-token'] = ('INSPR_RELEASE_READER', 'inspr-at', 'pharos')
    mints = {s['id']: s for s in steps if s.get('uses', '').startswith('actions/create-github-app-token@')}
    assert mints.keys() == expected.keys(), workflow_name
    for key, (prefix, owner, repo) in expected.items():
        assert re.fullmatch(r'actions/create-github-app-token@[0-9a-f]{40}', mints[key]['uses'])
        inputs = mints[key]['with']
        assert inputs['owner'] == owner and inputs['repositories'] == repo
        for field, suffix in [('app-id', 'ID'), ('private-key', 'KEY')]:
            secret = f'{prefix}_APP_{suffix}'
            assert inputs[field] == '${{ secrets.' + secret + ' }}'
            assert secret in steps[0]['env']['HAS_' + prefix] and secret in steps[0]['run']
        if key == 'release-token':
            assert {k: v for k, v in inputs.items() if k.startswith('permission-')} == {'permission-contents': 'read'}
    # Exercise the actual guard without putting credentials in the fixture.
    guard = steps[0]
    for missing in [None, *guard['env']]:
        flags = {k: 'false' if k == missing else 'true' for k in guard['env']}
        result = subprocess.run([os.environ['CONTRACT_BASH'], '-e', '-c', guard['run']],
                                env=flags, capture_output=True, text=True)
        assert result.returncode == (1 if missing else 0), (workflow_name, missing)
        if missing:
            assert '::error::' in result.stdout and missing[4:] in result.stdout
    for step in steps:
        action = step.get('uses', '').split('@')[0]
        if action in ('actions/checkout', 'peter-evans/create-pull-request',
                                                     'DeterminateSystems/update-flake-lock'):
            assert step['with']['token'] == writer, workflow_name
        run = step.get('run', '')
        if 'gh pr ' in run or re.search(r'(select|publish)-pharos-release-candidates\.sh', run):
            assert step['env']['GH_TOKEN'] == writer, workflow_name
            if workflow_name == 'pharos-release-rollout':
                assert step['env']['GIT_CONFIG_COUNT'] == '1'
                assert step['env']['GIT_CONFIG_KEY_0'] == 'credential.https://github.com.helper'
                assert step['env']['GIT_CONFIG_VALUE_0'] == '!gh auth git-credential'
        if 'repos/inspr-at/pharos/' in run:
            assert step['env']['GH_TOKEN'] == reader
    if workflow_name == 'update-flake-lock':
        merge, = [s['run'] for s in steps if 'gh pr merge' in s.get('run', '')]
        assert '--auto' in merge and '--merge' in merge and '--admin' not in merge

# Both updaters must preserve reviewed private/release pins.
for source in (yaml('.github/workflows/update-flake-lock.yml')['jobs']['update-and-merge']['steps'],
               [{'run': Path('scripts/prepare-pharos-system-update.sh').read_text()}]):
    selection, = re.findall(r"jq -r '(\.nodes\[\.root\]\.inputs[^']+)' flake.lock", '\n'.join(s.get('run', '') for s in source))
    selected = subprocess.check_output(['jq', '-r', selection, 'flake.lock'], text=True).split()
    assert selected and not {'hausnetz', 'hausnetz-hsb8', 'aeon'}.intersection(selected)
# The public cache must finish synchronously before any private input is fetched.
public_setup = yaml('.github/actions/pharos-nix/action.yml')
assert public_setup['runs']['steps'][-1]['uses'].startswith('nix-community/cache-nix-action/save@')
assert all('paimos-private-inputs' not in json.dumps(s) for s in public_setup['runs']['steps'])
print('OPS-480 workflow coverage, ordering, secrets and public-cache boundary: OK')

lock = copy.deepcopy(real_lock)
# A synthetic revision proves that the executed action uses the lock, not pins.
lock['nodes']['aeon']['locked']['rev'] = '1' * 40
fixture_key = 'OPS-480 synthetic key'

mock = r'''
import json, os, pathlib, shlex, stat, sys
command = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
lock = json.loads(pathlib.Path('flake.lock').read_text())
locked = lock['nodes'][lock['nodes'][lock['root']]['inputs']['aeon']]['locked']
if command == 'timeout':
    assert args[:3] == ['--kill-after=10', '240', 'nix'], args
    log = pathlib.Path(os.environ['FIXTURE_LOG'])
    over = log.read_text().count('limit') if log.exists() else 0
    if over < {'slow once': 1, 'slow': 9}.get(os.environ['FIXTURE_FAULT'], 0):
        with log.open('a') as output:
            output.write('limit\n')
        sys.exit(124)
    if os.environ['FIXTURE_FAULT'] == 'killed':
        with log.open('a') as output:
            output.write('killed\n')
        sys.exit(137)
    os.execvp(args[2], args[2:])
if command == 'curl':
    assert '--head' in args and '--fail' in args and '--location' in args
    assert '--max-time' in args and '--output' in args
    assert args[-1] == f"https://github.com/{locked['owner']}/{locked['repo']}/archive/{locked['rev']}.tar.gz"
    record = command
elif args[0] == 'eval':
    assert '--offline' in args and '--raw' in args
    assert not list(pathlib.Path(os.environ['RUNNER_TEMP']).glob('paimos-inputs-ssh.*'))
    assert os.environ['GIT_SSH_COMMAND'] == 'false'
    assert os.environ['GIT_CONFIG_VALUE_0'] == 'never'
    assert os.environ['https_proxy'] == 'http://127.0.0.1:9'
    assert 'PAIMOS_DEPLOY_KEY' not in os.environ
    assert args[args.index('substituters') + 1] == args[args.index('access-tokens') + 1] == ''
    assert '--no-update-lock-file' in args
    assert args[args.index('flake-registry') + 1] == args[args.index('netrc-file') + 1] == ''
    assert args[-1].startswith('path:') and args[-1].endswith('#sourcePath')
    canary = pathlib.Path(args[-1][5:].split('#')[0])
    copied = json.loads((canary / 'flake.lock').read_text())['nodes']['source']
    assert copied['locked'] == locked and copied['flake'] is False
    assert f"github:{locked['owner']}/{locked['repo']}/{locked['rev']}" in (canary / 'flake.nix').read_text()
    record = 'canary'
else:
    assert args[:3] == ['flake', 'prefetch', '--json'] and len(args) == 4
    assert args[-1] == f"git+ssh://git@github.com/{locked['owner']}/{locked['repo']}?rev={locked['rev']}&allRefs=1"
    ssh = shlex.split(os.environ['GIT_SSH_COMMAND'])
    assert ssh[:3] == ['ssh', '-F', '/dev/null']
    assert all(x in ssh for x in ['IdentitiesOnly=yes', 'BatchMode=yes',
                                  'StrictHostKeyChecking=yes', 'GlobalKnownHostsFile=/dev/null', 'ConnectTimeout=15'])
    key = pathlib.Path(ssh[ssh.index('-i') + 1])
    assert key.read_text() == os.environ['FIXTURE_KEY'] + '\n'
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert stat.S_IMODE(key.parent.stat().st_mode) == 0o700
    known_hosts = next(x.split('=', 1)[1] for x in ssh if x.startswith('UserKnownHostsFile='))
    assert pathlib.Path(known_hosts).read_text() == os.environ['FIXTURE_HOST_KEY'] + '\n'
    assert 'PAIMOS_DEPLOY_KEY' not in os.environ
    record = command
with open(os.environ['FIXTURE_LOG'], 'a') as output:
    output.write(record + '\n')
fault = os.environ['FIXTURE_FAULT']
if record == 'canary':
    sys.exit(1 if fault == 'canary' else 0)
if record == 'curl':
    sys.exit(0 if os.environ['FIXTURE_PUBLIC'] == 'true' else 22)
if fault == 'ssh':
    print('Permission denied; ' + os.environ['FIXTURE_KEY'], file=sys.stderr)
    sys.exit(1)
if fault == 'json':
    print('malformed fixture')
    sys.exit(0)
print(json.dumps({'hash': 'sha256-wrong' if fault == 'hash' else locked['narHash']}))
'''


def exercise(label, expected_calls, key=True, public=False, changed=None, fault='', error=None, require_keys=False):
    with tempfile.TemporaryDirectory(prefix='ops480-contract-') as tmp:
        root = Path(tmp)
        (root / 'bin').mkdir()
        for command in ('nix', 'curl', 'timeout'):
            path = root / 'bin' / command
            path.write_text(f'#!{sys.executable}\n' + mock)
            path.chmod(0o700)
        (root / 'flake.lock').write_text(json.dumps(lock if changed is None else changed))
        github_env = root / 'github-env'
        github_env.write_text('unchanged\n')
        github_output = root / 'github-output'
        github_output.write_text('unchanged\n')
        child_env = dict(os.environ, PATH=f"{root / 'bin'}:{os.environ['PATH']}",
                         RUNNER_TEMP=str(root), GITHUB_ENV=str(github_env),
                         GITHUB_OUTPUT=str(github_output),
                         GIT_SSH_COMMAND='existing hausnetz override',
                         PAIMOS_DEPLOY_KEY=fixture_key if key else '',
                         FIXTURE_LOG=str(root / 'calls'), FIXTURE_KEY=fixture_key,
                         FIXTURE_HOST_KEY=host_key, FIXTURE_PUBLIC=str(public).lower(),
                         FIXTURE_FAULT=fault, REQUIRE_KEYS=str(require_keys).lower())
        result = subprocess.run([os.environ['CONTRACT_BASH'], '-c', script], cwd=root,
                                env=child_env, text=True, capture_output=True, timeout=15)
        output = result.stdout + result.stderr
        assert fixture_key not in output, label
        assert github_env.read_text() == github_output.read_text() == 'unchanged\n', label
        if error:
            assert result.returncode != 0 and '::error::' in output and error in output, (label, output)
        else:
            assert result.returncode == 0, (label, output)
            assert output.count('::notice::') == expected_calls.count('curl'), (label, output)
        log = root / 'calls'
        calls = log.read_text().splitlines() if log.exists() else []
        assert calls == expected_calls, (label, calls)
        # Success and every failure path remove the key before any later step.
        assert not list(root.glob('paimos-inputs-ssh.*')), label
        assert not list(root.glob('paimos-inputs-canary.*')), label
        print(f'OPS-480 {label}: OK')


exercise('isolated key and lock-driven revision', ['nix', 'canary'])
exercise('no secret while public', ['curl'], key=False, public=True)
exercise('missing key after privacy flip', ['curl'], key=False, error='PAIMOS_DEPLOY_KEY is required')
exercise('trusted key present', ['nix', 'canary'], require_keys=True)
exercise('trusted missing key fails even while public', [], key=False, public=True,
         require_keys=True, error='PAIMOS_DEPLOY_KEY is required on trusted runs')
exercise('hash mismatch fails closed', ['nix'], fault='hash', error='hash does not match')
exercise('malformed prefetch JSON fails closed', ['nix'], fault='json', error='hash does not match')
exercise('SSH failure names its secret and redacts diagnostics', ['nix'], fault='ssh',
         error='(authentication_denied); check PAIMOS_DEPLOY_KEY')
exercise('a silent download is tried once more', ['limit', 'nix', 'canary'], fault='slow once')
exercise('a killed download is not tried again', ['killed'], fault='killed', error='(fetch_failed)')
exercise('two silent downloads fail closed', ['limit', 'limit'], fault='slow', error='(time_limit)')
exercise('offline github reuse fails closed', ['nix', 'canary'], fault='canary',
         error='Offline github source reuse failed')
for field, value in (('rev', 'main'), ('owner', 'unexpected-owner'), ('repo', 'unexpected-repo'),
                     ('narHash', None), ('rev', 'a' * 40 + '\n'), ('type', 'git'),
                     ('narHash', lock['nodes']['aeon']['locked']['narHash'] + '\n')):
    changed = copy.deepcopy(lock)
    changed['nodes']['aeon']['locked'][field] = value
    exercise(f'invalid locked {field} rejected before its fetch', [], changed=changed,
             error='Invalid locked Paimos input')
for mapping in (None, [], 'missing-node'):
    changed = copy.deepcopy(lock)
    changed['nodes'][changed['root']]['inputs']['aeon'] = mapping
    exercise('invalid root mapping rejected', [], changed=changed, error='Invalid locked Paimos input')
renamed = copy.deepcopy(lock)
renamed['nodes']['aeon_2'] = renamed['nodes'].pop('aeon')
renamed['nodes'][renamed['root']]['inputs']['aeon'] = 'aeon_2'
exercise('renamed lock node follows root mapping', ['nix', 'canary'], changed=renamed)
# Exercise the SSH verifier with real local Git objects, never a network request.
subprocess.run([sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tests',
                '-p', 'test_aeon_pin_gate.py', '-k', 'GitTransportFixtures', '-v'], check=True)
# If Nix is installed, run the actual composite shell against local Git and an
# isolated store/cache. Only its remote URL is redirected; canary evaluations
# use real Nix and the original github lock type. No NixOS config is built.
real_nix = shutil.which('nix')
if real_nix:
    with tempfile.TemporaryDirectory(prefix='ops480-real-nix-') as tmp:
        root = Path(tmp).resolve()  # macOS /var symlinks are invalid store roots.
        source = root / 'source'
        source.mkdir()
        (source / 'fixture.txt').write_text('OPS-480 real Nix source fixture\n')
        author = subprocess.check_output(['git', 'log', '-1', '--format=%an%n%ae'], text=True).splitlines()
        child = dict(os.environ, GIT_AUTHOR_NAME=author[0], GIT_COMMITTER_NAME=author[0],
                     GIT_AUTHOR_EMAIL=author[1], GIT_COMMITTER_EMAIL=author[1],
                     XDG_CACHE_HOME=str(root / 'cache'),
                     http_proxy='http://127.0.0.1:9', https_proxy='http://127.0.0.1:9',
                     all_proxy='http://127.0.0.1:9', HTTP_PROXY='http://127.0.0.1:9',
                     HTTPS_PROXY='http://127.0.0.1:9', ALL_PROXY='http://127.0.0.1:9',
                     no_proxy='', NO_PROXY='')

        def run(args, cwd=None):
            return subprocess.check_output(args, cwd=cwd, env=child, stderr=subprocess.PIPE,
                                           text=True, timeout=30).strip()

        nar_hash = run([real_nix, '--offline', 'hash', 'path', str(source)])
        run(['git', 'init', '-q', str(source)])
        run(['git', '-C', str(source), 'add', 'fixture.txt'])
        run(['git', '-C', str(source), 'commit', '-qm', 'source reuse fixture'])
        revision = run(['git', '-C', str(source), 'rev-parse', 'HEAD'])
        modified = int(run(['git', '-C', str(source), 'log', '-1', '--format=%ct']))
        actual_lock = copy.deepcopy(lock)
        actual_lock['nodes']['aeon']['locked'].update(rev=revision, narHash=nar_hash, lastModified=modified)
        (root / 'flake.lock').write_text(json.dumps(actual_lock))
        binary = root / 'bin'
        binary.mkdir()
        wrapper = binary / 'nix'
        wrapper.write_text(f'#!{sys.executable}\n' + r'''
import json, os, pathlib, subprocess, sys
args = sys.argv[1:]
prefix = [os.environ['FIXTURE_REAL_NIX'], '--offline', '--store', os.environ['FIXTURE_STORE'],
          '--option', 'substituters', '', '--option', 'access-tokens', '',
          '--option', 'flake-registry', '']
if args[:3] == ['flake', 'prefetch', '--json']:
    # Redirect only the fixed remote. Everything else uses real Nix.
    assert args[-1].startswith('git+ssh://git@github.com/inspr-at/')
    args[-1] = 'git+file://' + os.environ['FIXTURE_SOURCE'] + '?' + args[-1].split('?', 1)[1]
else:
    assert args[0] == 'eval' and '--offline' in args
    assert not list(pathlib.Path(os.environ['RUNNER_TEMP']).glob('paimos-inputs-ssh.*'))
    assert os.environ['GIT_SSH_COMMAND'] == 'false'
    args += ['--eval-store', os.environ['FIXTURE_STORE']]
result = subprocess.run(prefix + args, capture_output=True)
if result.returncode:
    # All fixture inputs are synthetic, but still keep diagnostics value-free.
    print('real Nix fixture subprocess failed', file=sys.stderr)
sys.stdout.buffer.write(result.stdout)
sys.exit(result.returncode)
''')
        wrapper.chmod(0o700)
        child.update(PATH=str(binary) + os.pathsep + child['PATH'], RUNNER_TEMP=str(root),
                     PAIMOS_DEPLOY_KEY=fixture_key, REQUIRE_KEYS='true',
                     FIXTURE_REAL_NIX=real_nix, FIXTURE_STORE=str(root / 'store'),
                     FIXTURE_SOURCE=str(source))
        try:
            output = run([os.environ['CONTRACT_BASH'], '-c', script], cwd=root)
        except subprocess.CalledProcessError as error:
            raise AssertionError('real Nix composite/canary fixture failed: ' + error.stderr) from None
        assert output.count('Verified offline github source reuse') == 1
        assert fixture_key not in output
        assert not list(root.glob('paimos-inputs-ssh.*'))
        assert not list(root.glob('paimos-inputs-canary.*'))
        print('OPS-480 real Nix Git prefetch + locked github reuse: OK (isolated store/cache; no network)')
else:
    print('OPS-480 real Nix fixture: SKIP (Nix unavailable; composite action runs the canary on every Nix pin)')
print('OPS-480 private Paimos input contracts: PASS (offline; synthetic keys)')
PY
