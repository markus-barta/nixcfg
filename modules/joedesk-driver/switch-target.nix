# csb0 side of the JoeDesk switch hook (DRAFT, disabled).
#
# Lets ONE forced command run on csb0 over ssh: bring the nixcfg checkout of the
# deploy user forward to an exact, already-merged main commit and run "just switch".
# The caller (hsb0 driver) cannot choose any other command, path or revision.
#
#   * Dedicated account (default jd-deploy), key restricted with
#     restrict,from="<hsb0>",command="<script>": no pty, no forwarding, no agent.
#   * sudo rule: that account may run exactly the one store script as the checkout owner.
#   * Script: argument must be a 40-hex SHA. Refuses a dirty tree, a SHA that is not on
#     origin/main, a SHA that is not a fast-forward of HEAD, and (default) a range that
#     touches files outside the JoeDesk pin paths. Then ff-only, doctrine submodule
#     refresh as in AGENTS-NIXCFG.md, NIXCFG_ALLOW_STALE=1 just switch.
#
# Exit codes: 0 switched; 2 bad request; 3 dirty tree; 4 SHA not a fast-forward on
# origin/main; 5 range outside the pin paths (needs a human switch); other = just switch.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixcfg.joedeskSwitchTarget;

  pathPattern = lib.concatStringsSep "|" (map lib.escapeRegex cfg.allowedPaths);

  script = pkgs.writeShellApplication {
    name = "jd-csb0-switch";
    runtimeInputs = with pkgs; [
      coreutils
      git
      gnugrep
      just
      openssh
      util-linux
    ];
    text = ''
      repo=${lib.escapeShellArg cfg.repoDir}
      request=''${1:-}
      if [[ ! $request =~ ^[0-9a-f]{40}$ ]]; then
        echo "jd-csb0-switch: expected one 40-hex commit SHA" >&2
        exit 2
      fi
      sha=$request
      export PATH="$PATH:/run/wrappers/bin:/run/current-system/sw/bin"
      cd "$repo"
      exec 9>"$(git rev-parse --git-dir)/jd-csb0-switch.lock"
      flock -n 9 || {
        echo "jd-csb0-switch: another switch is running" >&2
        exit 75
      }
      logger -t jd-csb0-switch "request $sha"
      if [[ -n $(git status --porcelain --ignore-submodules=all) ]]; then
        echo "jd-csb0-switch: dirty working tree, refusing" >&2
        exit 3
      fi
      git fetch --quiet origin main
      if ! git merge-base --is-ancestor "$sha" origin/main ||
        ! git merge-base --is-ancestor HEAD "$sha"; then
        echo "jd-csb0-switch: $sha is not a fast-forward of HEAD on origin/main" >&2
        exit 4
      fi
      if [[ ${lib.boolToString cfg.restrictToPinPaths} == true ]]; then
        outside=$(git diff --name-only HEAD "$sha" | grep -Ev '^(${pathPattern})$' || true)
        if [[ -n $outside ]]; then
          echo "jd-csb0-switch: range HEAD..$sha touches files outside the JoeDesk pin paths:" >&2
          printf '%s\n' "$outside" | head -20 >&2
          exit 5
        fi
      fi
      git merge --ff-only "$sha"
      git submodule update --init doctrine
      logger -t jd-csb0-switch "switching to $sha"
      NIXCFG_ALLOW_STALE=1 just switch
      logger -t jd-csb0-switch "switched to $sha"
    '';
  };
in
{
  options.nixcfg.joedeskSwitchTarget = {
    enable = lib.mkEnableOption "the forced-command account that lets the hsb0 JoeDesk driver switch this host to a merged main commit";

    user = lib.mkOption {
      type = lib.types.str;
      default = "jd-deploy";
      description = "Account the hsb0 driver logs in as. It has no shell access beyond the forced command.";
    };
    checkoutOwner = lib.mkOption {
      type = lib.types.str;
      default = "mba";
      description = "Owner of repoDir. The script runs as this user through sudo.";
    };
    repoDir = lib.mkOption {
      type = lib.types.str;
      default = "/home/mba/Code/nixcfg";
      description = "nixcfg checkout that just switch builds from.";
    };
    authorizedKey = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      example = "ssh-ed25519 AAAA... jd-driver@hsb0";
      description = "PUBLIC key of the driver. Null renders no access. The private half is an agenix secret on hsb0.";
    };
    allowedFrom = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ "100.64.0.6" ];
      description = "from= patterns for the key (hsb0's tailnet address).";
    };
    restrictToPinPaths = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = ''
        Refuse (exit 5) when the commits between HEAD and the target change anything
        outside allowedPaths. The driver then stops and a human switches. Set false
        to deploy everything that landed on main up to the pin commit.
      '';
    };
    allowedPaths = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [
        "flake.lock"
        "flake.nix"
        "hosts/csb0/joedesk-release.json"
        "hosts/csb0/docker/joe-board/README.md"
        "hosts/csb0/docs/RUNBOOK.md"
        "scripts/rehearse-joedesk.mjs"
        "tests/T100-joedesk-release.py"
      ];
      description = "The seven files a jd-pin PR changes.";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = cfg.authorizedKey != null;
        message = "nixcfg.joedeskSwitchTarget: set authorizedKey (public key of the hsb0 driver).";
      }
    ];

    users.groups.${cfg.user} = { };
    users.users.${cfg.user} = {
      isSystemUser = true;
      group = cfg.user;
      description = "JoeDesk driver switch trigger (forced command only)";
      home = "/var/empty";
      shell = pkgs.bashInteractive;
      openssh.authorizedKeys.keys = lib.optional (cfg.authorizedKey != null) (
        ''restrict,from="${lib.concatStringsSep "," cfg.allowedFrom}",command="sudo -n -u ${cfg.checkoutOwner} ${lib.getExe script} \"$SSH_ORIGINAL_COMMAND\"" ${cfg.authorizedKey}''
      );
    };

    security.sudo-rs.extraRules = [
      {
        users = [ cfg.user ];
        runAs = cfg.checkoutOwner;
        commands = [
          {
            command = lib.getExe script;
            options = [ "NOPASSWD" ];
          }
        ];
      }
    ];
  };
}
