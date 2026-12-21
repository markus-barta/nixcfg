# Linux/KVM, with NIX_PATH pointing at the locked nixpkgs:
# nix-build tests/joedesk-chain-vm.nix
{
  pkgs ? import <nixpkgs> { system = "x86_64-linux"; },
}:
let
  disk = import ../hosts/hsb0/disk-config.zfs.nix { inherit (pkgs) lib; };
  dataset = disk.disko.devices.zpool.zroot.datasets.joedesk-chain;
  # Inspect the running shell, not the readlink subprocess. The descriptor
  # Bash used to expand the glob may already be closed.
  checkFds = ''
    [[ -L /proc/$$/fd/0 ]]
    for fd in /proc/$$/fd/*; do
      [[ -L $fd ]] || continue
      target=$(readlink "$fd")
      [[ $target != /var/lib/joedesk-chain ]]
    done
  '';
  # The first preflight call is the only fake. Exercise the production
  # template, lock, driver, manifest reader, credential wrapper and build_step
  # without GitHub access. Refuse preflight after the offline probe succeeds.
  fixtureGh = pkgs.writeShellScriptBin "gh" ''
    set -euo pipefail
    [[ $* == "api user" && $GH_TOKEN == fixture ]]
    [[ -r $CREDENTIALS_DIRECTORY/github-token ]]
    [[ ! -e $JD_TMP_ROOT/jd-bin-scratch-Prev1234 ]]
    [[ $PWD == "$HOME/jobs" ]]
    check_lock() {
      local status=0
      flock --nonblock --conflict-exit-code 42 "$HOME" true || status=$?
      [[ $status == 42 ]]
    }
    check_lock
    ${checkFds}
    jobs=$PWD
    source ${../modules/joedesk-chain/bin}/lib/common.sh
    tempdir
    git init -q "$JOE"
    git init -q "$NIX"
    git -C "$JOE" worktree add --quiet --orphan -b probe "$scratch/joe"
    cd "$scratch/joe"
    mkdir test
    echo '{}' > test/package.json
    build_step bash -euc '
      [[ -z ''${CREDENTIALS_DIRECTORY:-}''${GH_TOKEN:-}''${GITHUB_TOKEN:-} ]]
      [[ -z ''${JD_GH:-}''${JD_GIT_CREDENTIAL_HELPER:-} ]]
      [[ ! -e /run/credentials && ! -e /proc/1/root/run/credentials ]]
      [[ ! -e /nix/var/nix/daemon-socket/socket ]]
      [[ $(readlink /proc/self/ns/pid) != "$1" ]]
      [[ $(readlink /proc/self/ns/net) != "$2" ]]
      ${checkFds}
      [[ $(git rev-parse --is-inside-work-tree) == true && ! -w .git ]]
      [[ $npm_config_offline == true && $NIX_REMOTE == local?root=/tmp/nix-test ]]
      [[ ! -v NIX_PATH ]]
      [[ $(nix eval --offline --json --expr "1 + 1") == 2 ]]
      npm install --prefix test --offline --ignore-scripts --no-save --no-audit --no-fund "$3"
      node -e "require(\"./test/node_modules/yaml\").parse(\"paper: true\")"
    ' probe "$(readlink /proc/self/ns/pid)" "$(readlink /proc/self/ns/net)" "$JD_YAML_TARBALL"
    check_lock
    # Leave an unregistered store for ExecStopPost, outside the builder trap.
    orphan=$JD_TMP_ROOT/jd-bin-scratch-Post1234
    mkdir -p "$orphan/prefetch/nix/store"
    touch "$orphan/source.tar.gz" "$orphan/prefetch/nix/store/data"
    chmod -R a-w "$orphan/prefetch"
    touch "$jobs/sandbox-passed"
    exit 1
  '';
in
pkgs.testers.runNixOSTest {
  name = "joedesk-chain-sandbox";
  globalTimeout = 300;
  nodes.machine = {
    imports = [ ../modules/joedesk-chain ];
    virtualisation.restrictNetwork = true;
    virtualisation.memorySize = 2048;
    virtualisation.emptyDiskImages = [ 65536 ];
    boot.zfs.forceImportRoot = false;
    networking.hostId = "00000001";
    virtualisation.fileSystems.${dataset.mountpoint} = {
      device = "zroot/joedesk-chain";
      fsType = "zfs";
      options = dataset.mountOptions;
    };
    system.stateVersion = "26.05";
    nixcfg.joedeskChain = {
      enable = true;
      githubTokenFile = "/run/jd-fixture";
      ghPackage = fixtureGh;
    };
  };
  testScript = ''
    machine.start()
    machine.wait_for_unit("multi-user.target")
    machine.succeed("umask 077; echo fixture > /run/jd-fixture")
    machine.succeed(
        """echo '{"release":70,"prevRelease":69,"mergeSha":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","summary":"Paper"}' """
        "| install -m 0640 -g joedesk-chain /dev/stdin /etc/joedesk-chain/r70.json"
    )
    # ReadWritePaths alone must not satisfy the host mount assertion.
    state = "/var/lib/joedesk-chain"
    machine.succeed("zpool create -O mountpoint=none zroot /dev/vdb")
    machine.fail(f"mountpoint -q {state}")
    machine.fail("systemctl start jd-chain@70.service")
    machine.fail("journalctl -u jd-chain@70.service | grep -F NAMESPACE")
    machine.succeed(f"mkdir -p {state}")
    empty_root = f'test "$(stat -c %u:%g {state})" = 0:0 && test -z "$(ls -A {state})"'
    machine.succeed(empty_root)

    # A real ZFS mount with the wrong source must survive even ExecStopPost.
    machine.succeed("zfs create -o mountpoint=legacy zroot/other")
    machine.succeed(f"mount -t zfs zroot/other {state}")
    machine.succeed(f"chmod 0755 {state}")
    machine.fail("systemctl start jd-chain@70.service")
    machine.succeed("journalctl -u jd-chain@70.service | grep -F 'must be the root of ZFS dataset zroot/joedesk-chain'")
    machine.succeed(empty_root)
    machine.succeed(f'test "$(stat -c %a {state})" = 755')
    machine.succeed(f"umount {state}")

    machine.succeed("zfs create -o quota=20G -o mountpoint=legacy zroot/joedesk-chain")
    machine.succeed(f"mount {state}")
    machine.succeed(f"install -d -o joedesk-chain -g joedesk-chain -m 0700 {state}/tmp {state}/tmp/jd-bin-scratch-Prev1234")
    # A manual start must pull in the noauto mount before storage preflight.
    machine.succeed(f"umount {state}")
    machine.succeed(empty_root)
    machine.fail("systemctl start jd-chain@70.service")
    machine.succeed(f"mountpoint -q {state}")
    for subdir in (".", "repos", "state", "tmp", "jobs"):
        machine.succeed(f'test "$(stat -c %U:%G:%a {state}/{subdir})" = joedesk-chain:joedesk-chain:700')
    machine.succeed("journalctl -u jd-chain@70.service | grep -F 'GitHub authentication, main protection or Actions read preflight failed'")
    machine.succeed("test -f /var/lib/joedesk-chain/jobs/sandbox-passed")
    machine.succeed(f"flock --nonblock {state} true")
    machine.succeed("test ! -e /var/lib/joedesk-chain/jobs/r70-chain.status")
    machine.succeed("test -z \"$(ls -A /var/lib/joedesk-chain/tmp)\"")
  '';
}
