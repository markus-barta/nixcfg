# ╔══════════════════════════════════════════════════════════════════════════════╗
# ║   mbp2606 — `ci` user: all CI, agent and test work on this Mac             ║
# ╚══════════════════════════════════════════════════════════════════════════════╝
#
# Third account on this host (NIX-600, OPS-871). Since 2026-12-27 it is the one
# account for all CI, agent and test work here (OPS-1168, Markus); mba is only
# Markus's spare and admin account. It also runs either the Lima job pool or the
# always-on hausnetz Colima runner. No personal git identity, agent
# secrets, GH_TOKEN or fleet ssh config. Its paimos credential is the
# inspr-mbp2606-runner GitHub App
# key in ~/.config/aeon-builder (1Password: "GitHub App inspr-mbp2606-runner
# (inspr-at)"), which never enters a VM.
#
# Admin on purpose (Markus, 2026-09-30): too many tools fail as a Standard user.
# Apply as ci:
#
#   nix run home-manager -- switch --flake <checkout>#ci@mbp2606
#
# Switch the pool: `aeon-builder on|off|status` here, or from nixcfg on another
# Mac `just mbp2606-builder on|off|status`. Markus turns it off when mailina
# needs the machine.
{ pkgs, ... }:

{
  imports = [
    ../../modules/ci-vm # OPS-871: token-free always-on hausnetz Linux runner
    ../../modules/aeon-builder
    ../../modules/aeon-remote-guard # OPS-1168: admission for test and game runs, as mba has it
    ./mem-guard.nix # OPS-1168: memory guard for the test browsers of this account
    ../../modules/uzumaki/free-space.nix
    ../../modules/uzumaki/nix-gc.nix # NIX-603: weekly Nix GC for this Mac's shared store
  ];

  home.username = "ci";
  home.homeDirectory = "/Users/ci";
  home.stateVersion = "24.11";
  home.enableNixpkgsReleaseCheck = false;
  programs.home-manager.enable = true;

  home.packages = [
    pkgs.just
    pkgs.jq
    # OPS-1168: what the agents' scripts call by name, the same versions as in mba
    pkgs.nodejs
    pkgs.python3
    pkgs.git
    pkgs.git-lfs
    pkgs.ripgrep
    pkgs.fd
    pkgs.rsync
    pkgs.tree
    pkgs.wget
    pkgs.watch
  ];

  # OPS-1168: the login shell of ci is zsh. `ssh ci@mbp2606 <command>` reads only
  # .zshenv, without it the profile is not in PATH and node would not be found.
  home.file.".zshenv".text = ''
    export PATH="$HOME/.nix-profile/bin:$HOME/.local/bin:$PATH"
  '';

  # OPS-1168: same limits as in home.nix (reasons there). Leases are counted per
  # account, so while both accounts still run something the limits apply twice;
  # mba's guard goes when its last run has moved.
  services.aeonRemoteGuard = {
    enable = true;
    browserMax = 2;
    aitNewMax = 6;
    opsNewMax = 3;
    unitsNewMax = 6;
    unitsTotal = 7;
  };

  services.ciVm = {
    enable = true;
    mode = "always-on";
    hostName = "mbp2606";
    # OPS-1082: this is a personal workstation. New CI jobs wait until nobody
    # has used it for 20 minutes (Markus 2026-12-16).
    pauseUntilInputIdleSeconds = 1200;
    repositories.hausnetz.repository = "inspr-at/hausnetz";
    # OPS-1025 (HNET-828): hausnetz-browser routes browser-heavy hausnetz jobs
    # here (Markus 2026-12-10). Added live via the runner-labels API on
    # 2026-12-10; this keeps it on re-enrollment. Since 2026-12-22 mbp2607
    # carries it too.
    repositories.hausnetz.labels = [
      "mbp2606"
      "hausnetz"
      "kvm"
      "hausnetz-browser"
    ];
  };

  # OPS-871: on this 36 GiB host, NEVER run ci-vm and aeon-builder together.
  # Keep the paimos pool OFF (aeon-builder off) while hausnetz uses ci-vm;
  # ci-vm disable drains/stops Colima before turning the pool on; both CLIs
  # enforce this under the dispatcher lock. enable installs the controller,
  # not its operator-controlled runtime mode.
  services.aeonBuilder = {
    enable = true;
    events = [
      "push"
      "workflow_dispatch"
      "pull_request"
      "merge_group"
    ];
    cacheWriteEvents = [ "push" ];
    slots = 4;
    slotCpus = 4;
    slotMemoryGiB = 6; # Leave host RAM for remote-test.
    # AEON-2428: stop taking jobs above a 1-minute load of 28 instead of the
    # module's 12; 28 matches the maxload of MAC-LEAD's console brake while
    # mailina is logged in. Resume below 22: a job VM adds up to about
    # slotCpus = 4 to the load, so a slot claimed right after the gate opens
    # stays under 28 instead of closing it again (6 = one slot plus margin).
    # The memory gate keeps its defaults (35 % / 45 % free); both must clear.
    loadHigh = 28;
    loadLow = 22;
    # Markus 2026-10-06 (via LEAD): "make it work, remove the security stuff for now".
    # The network-block proof paused the pool (Lima host gateway 192.168.5.2:22 reachable).
    # Re-enable with the proper isolated design (OPS-268).
    requireNetworkBlock = false;
  };

  # NIX-603: collect this Mac's Nix store (shared by mba, mailina and ci; 47k
  # dead paths on 2026-10-01). ci owns the console session, which user launchd
  # agents need; mba has none, so the agents cannot live there. One account per
  # Mac only.
  uzumaki.nixGc.enable = true;
  uzumaki.freeSpace.enable = true; # OPS-284, for the same reason here
}
