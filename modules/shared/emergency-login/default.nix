# Emergency login: user `sos` with its own password — OPS-1090.
#
# WHY THIS EXISTS
# ===============
# Servers that only take SSH keys have locked their owner out more than once.
# Every server keeps one more way in: user `sos`, a password, root with sudo.
# It does not depend on fish, Home Manager, `mba`, /home or any SSH key.
# The design and its review are on OPS-1090; the procedure is in hosts/csb0/docs/RUNBOOK.md.
#
# WHERE A PASSWORD WORKS
# ======================
# SSH from the tailnet and (home servers) the house's own LAN, and the console.
# Never from the open internet. Keys keep working from everywhere.
#
# Three sshd facts decide the shape of the rule below (proven in tests/emergency-login-vm.nix):
#   * nixpkgs derives PAM's unixAuth for sshd from the GLOBAL PasswordAuthentication.
#     With "no" the PAM stack is only pam_deny, so a Match block alone refuses every password.
#   * With unixAuth on, keyboard-interactive is a second door for the same password, and a
#     Match on PasswordAuthentication does not close it. It has to be off globally.
#   * sshd itself refuses an address for up to ten minutes after a few wrong passwords
#     (PerSourcePenalties), keys included. fail2ban does the same. Both must spare our networks.
#
# THE PASSWORD
# ============
# The server makes it once and keeps it in /var/emergency-login (root only), which is in no
# backup source and in no regular ZFS snapshot (tests/T140-emergency-login.sh guards that).
# The copy for people is in 1Password. To take the password from a secret store instead, set
# `passwordFile`; nothing else changes.
#
# Once a password is set, neither boot nor switch touches it. A damaged or lost file therefore
# makes the self-test fail (alert) instead of silently replacing the password people know.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixcfg.emergencyLogin;
  user = "sos";
  dir = "/var/emergency-login";
  localFile = "${dir}/password";
  tailnet = [
    "100.64.0.0/10"
    "fd7a:115c:a1e0::/48"
  ];
  networks = tailnet ++ cfg.lanNetworks;
  networkList = lib.concatStringsSep "," networks;
  port = toString (lib.head config.services.openssh.ports);

  # No start files: on our hosts even plain bash loads completion, television and 120 aliases.
  shell = pkgs.writeTextFile {
    name = "emergency-shell";
    executable = true;
    destination = "/bin/emergency-shell";
    text = ''
      #!${pkgs.bashNonInteractive}/bin/bash
      exec ${pkgs.bashInteractive}/bin/bash --noprofile --norc "$@"
    '';
  };

  # Seven words of EFF's large list (CC BY 3.0), cut to a..x (y and z swap places between German
  # and US keyboards) and at most 7 letters: 3668 words, 7 x 11.84 = 82.9 bits.
  words = pkgs.runCommand "emergency-login-words" { } ''
    grep -xE '[a-x]{1,7}' ${./words.txt} | sort -u > $out
    [ "$(wc -l < $out)" = 3668 ]
  '';
  format = "^[a-x]+(\\.[a-x]+){6}$";

  # ── storage ──────────────────────────────────────────────────────────────────────────────
  # The only part that knows where the password comes from.
  providePassword =
    if cfg.passwordFile == localFile then
      ''
        if [ ! -e ${localFile} ]; then
          rm -f ${dir}/copy-ok
          shuf -r -n 7 --random-source=/dev/urandom ${words} | paste -sd. > ${localFile}.new
          sync ${localFile}.new
          mv ${localFile}.new ${localFile}
        fi
      ''
    else
      ''
        [ -s ${lib.escapeShellArg cfg.passwordFile} ] || { echo "the password file is missing" >&2; exit 1; }
      '';

  # ── self-test ────────────────────────────────────────────────────────────────────────────
  tryLogin = ''
    echo "* $(cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub)" > "$RUNTIME_DIRECTORY/known_hosts"
    run() {
      ssh -F none -p ${port} -o UserKnownHostsFile="$RUNTIME_DIRECTORY/known_hosts" \
        -o HostKeyAlgorithms=ssh-ed25519 -o StrictHostKeyChecking=yes -o PubkeyAuthentication=no \
        -o NumberOfPasswordPrompts=1 -o ConnectTimeout=20 "$@"
    }
    try() {
      # 127.0.0.1 is outside the allowed networks: sshd must offer keys only. No password is sent.
      refused=$(run -o PreferredAuthentications=none ${user}@127.0.0.1 true 2>&1) || true
      [[ $refused == *"Permission denied (publickey)."* ]] || {
        echo "a password is accepted outside the allowed networks: $refused" >&2
        return 1
      }
      [ "$(run -o PreferredAuthentications=password ${user}@${cfg.tailnetAddress} 'sudo -n id -u')" = 0 ] || {
        echo "no root by password" >&2
        return 1
      }
      echo "emergency login ok"
    }
  '';
  selfTest =
    extra:
    lib.mkMerge [
      {
        description = "Log in as ${user} by password and prove root (OPS-1090)";
        # Order only: the test must never start or repair what it tests.
        after = [
          "emergency-login-password.service"
          "emergency-login-restore.service"
          "sshd.service"
          "tailscaled.service"
        ];
        path = [ config.services.openssh.package ];
        environment = {
          SSH_ASKPASS = pkgs.writeShellScript "emergency-login-askpass" ''
            cat "$CREDENTIALS_DIRECTORY/password"
          '';
          SSH_ASKPASS_REQUIRE = "force";
        };
        serviceConfig = {
          Type = "oneshot";
          DynamicUser = true;
          RuntimeDirectory = "%N";
          LoadCredential = "password:${cfg.passwordFile}";
          TimeoutStartSec = 90;
        };
        script = tryLogin + "\ntry\n";
      }
      extra
    ];

  tool = pkgs.writeShellApplication {
    name = "emergency-login";
    runtimeInputs = [
      pkgs.coreutils
      pkgs.gawk
      pkgs.getent
      pkgs.shadow
      config.systemd.package
    ];
    text = ''
      umask 077
      usage() {
        echo "usage: emergency-login drill [MINUTES] | console-ok | copy-ok | new-password" >&2
        exit 2
      }
      [ "$(id -u)" = 0 ] || { echo "run it with sudo" >&2; exit 1; }
      no_drill() {
        [ ! -e ${dir}/verifier ] || { echo "a console test is still open: systemctl start emergency-login-restore" >&2; exit 1; }
      }
      case "''${1:-}" in
        # Starts a console test. The throwaway password comes on stdin. The real hash is saved and the
        # way back is armed before anything changes.
        drill)
          minutes=''${2:-20}
          [[ $minutes =~ ^([1-9]|[1-5][0-9]|60)$ ]] || usage
          no_drill
          systemctl start emergency-login-test.service
          IFS= read -r throwaway
          [[ $throwaway =~ ${format} ]] || { echo "the throwaway password has the wrong format" >&2; exit 1; }
          getent shadow ${user} | cut -d: -f1,2 > ${dir}/verifier.new
          sync ${dir}/verifier.new
          mv ${dir}/verifier.new ${dir}/verifier
          systemd-run --quiet --collect --on-active="''${minutes}min" --timer-property=AccuracySec=1s \
            --unit=emergency-login-drill-end systemctl start emergency-login-restore.service
          systemctl is-active --quiet emergency-login-drill-end.timer
          printf '${user}:%s\n' "$throwaway" | chpasswd
          echo "throwaway password set, the real one comes back in $minutes minutes at the latest"
          ;;
        # After a complete console test: the real password must be back and working.
        console-ok)
          no_drill
          systemctl start emergency-login-test.service
          touch ${dir}/console-ok
          echo "console test recorded"
          ;;
        # Compares the copy from 1Password (stdin) with the password of this server.
        copy-ok)
          IFS= read -r copy || [ -n "$copy" ]
          if [ "$copy" = "$(cat ${lib.escapeShellArg cfg.passwordFile})" ]; then
            touch ${dir}/copy-ok
            echo identical
          else
            rm -f ${dir}/copy-ok
            echo different
            exit 1
          fi
          ;;
        # Makes a new password on purpose. The copy in 1Password has to be saved again.
        new-password)
          ${
            if cfg.passwordFile == localFile then
              ''
                no_drill
                rm -f ${localFile} ${dir}/copy-ok
                echo '${user}:!' | chpasswd -e
                systemctl restart emergency-login-password.service
                systemctl start emergency-login-test.service
                echo "new password set and tested; save the copy in 1Password again"
              ''
            else
              ''
                echo "the password comes from ${cfg.passwordFile}; change it there" >&2
                exit 1
              ''
          }
          ;;
        *) usage ;;
      esac
    '';
  };
in
{
  options.nixcfg.emergencyLogin = {
    enable = lib.mkEnableOption "the emergency user `sos` with a tested password login (OPS-1090)";

    tailnetAddress = lib.mkOption {
      type = lib.types.str;
      example = "100.64.0.7";
      description = "This host's own tailnet IPv4 address: the self-test logs in there and the status port binds to it.";
    };

    lanNetworks = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      description = "The LAN of the house this server stands in. Leave empty for a public server.";
    };

    passwordUsers = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ user ];
      description = "Users who may log in over SSH by password from the allowed networks.";
    };

    passwordFile = lib.mkOption {
      type = lib.types.str;
      default = localFile;
      description = ''
        File with the password in plain text, readable by root only. With the default the server
        makes its own password. Any other path must be provided from outside (for example agenix).
      '';
    };

    retrySeconds = lib.mkOption {
      type = lib.types.int;
      default = 600;
      internal = true;
      description = "Pause between the three tries of the scheduled self-test.";
    };

    statusPort = lib.mkOption {
      type = lib.types.port;
      default = 9108;
      description = "Tailnet-only port that answers with three time stamps (see ops-alerts on csb0).";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = lib.elem user cfg.passwordUsers;
        message = "nixcfg.emergencyLogin: ${user} must stay in passwordUsers.";
      }
    ];

    users.users.${user} = {
      isNormalUser = true;
      description = "Emergency login (OPS-1090)";
      extraGroups = [ "wheel" ];
      # Root-owned and not writable: no start files, and nobody can plant a key.
      home = "/var/empty";
      createHome = false;
      shell = "${shell}/bin/emergency-shell";
      # First creation only (mutableUsers); emergency-login-password opens the account.
      hashedPassword = "!";
    };

    services.openssh = {
      settings = {
        PasswordAuthentication = lib.mkForce false;
        KbdInteractiveAuthentication = lib.mkForce false;
        PerSourcePenaltyExemptList = networkList;
      };
      # "Match all" keeps later lines out of this block.
      extraConfig = lib.mkAfter ''
        Match User ${lib.concatStringsSep "," cfg.passwordUsers} Address ${networkList}
          PasswordAuthentication yes
        Match all
      '';
    };
    security.pam.services.sshd.unixAuth = lib.mkForce true;
    services.fail2ban.ignoreIP = networks;

    environment.systemPackages = [ tool ];

    systemd.services = {
      # Acts only while the account is locked by "!", that is when the user is new (or new-password ran).
      emergency-login-password = {
        description = "Give the new emergency user its password (OPS-1090)";
        wantedBy = [ "multi-user.target" ];
        path = [
          pkgs.getent
          pkgs.shadow
        ];
        serviceConfig = {
          Type = "oneshot";
          UMask = "0077";
        };
        script = ''
          install -d -m 0700 -o root -g root ${dir}
          case "$(getent shadow ${user} | cut -d: -f2)" in
            '!') ;;
            '!'*) echo "${user} was locked by hand; nothing changed" >&2; exit 1 ;;
            *) exit 0 ;;
          esac
          ${providePassword}
          password=$(< ${lib.escapeShellArg cfg.passwordFile})
          format='${format}'
          [[ $password =~ $format ]] || { echo "the password file has the wrong format; ${user} stays locked" >&2; exit 1; }
          printf '${user}:%s\n' "$password" | chpasswd
        '';
      };

      # Ends a console test: at once, by the timer of `emergency-login drill`, at boot or at a switch.
      # Needs only the saved hash: no password file, secret store or network.
      emergency-login-restore = {
        description = "End a console test: real password back, sessions closed (OPS-1090)";
        wantedBy = [ "multi-user.target" ];
        path = [
          pkgs.gawk
          pkgs.shadow
        ];
        unitConfig = {
          ConditionPathExists = "${dir}/verifier";
          StartLimitIntervalSec = 0;
        };
        serviceConfig = {
          Type = "oneshot";
          Restart = "on-failure";
          RestartSec = 30;
        };
        script = ''
          chpasswd -e < ${dir}/verifier
          loginctl terminate-user ${user} 2>/dev/null || true
          for _ in 1 2 3 4 5 6 7 8 9 10; do
            # A list that cannot be read counts as "still open".
            if sessions=$(loginctl list-sessions --no-legend) &&
              ! awk '$3 == "${user}" { found = 1 } END { exit !found }' <<< "$sessions"; then
              rm ${dir}/verifier
              systemctl stop emergency-login-drill-end.timer 2>/dev/null || true
              exit 0
            fi
            sleep 1
          done
          echo "a session of ${user} is still open" >&2
          exit 1
        '';
      };

      # By hand, after a switch and around a console test: one try, the result is the exit code.
      emergency-login-test = selfTest { };

      # By its timer only. last-ok is the 09:00 this run belongs to, so a success by hand or a late
      # catch-up can never hide a failed or skipped run from ops-alerts.
      emergency-login-daily = selfTest {
        serviceConfig = {
          StateDirectory = "emergency-login";
          TimeoutStartSec = lib.mkForce "30min";
        };
        script = lib.mkForce ''
          ${tryLogin}
          due=$(date -d 'today 09:00' +%s)
          [ "$due" -le "$(date +%s)" ] || due=$(date -d 'yesterday 09:00' +%s)
          try || { sleep ${toString cfg.retrySeconds}; try; } || { sleep ${toString cfg.retrySeconds}; try; }
          touch -d "@$due" "$STATE_DIRECTORY/last-ok"
        '';
      };

      # One line per connection, three epoch seconds (0 = never): last scheduled self-test that
      # passed, last complete console test, last time the copy in 1Password was compared.
      "emergency-login-status@" = {
        description = "Report the emergency login time stamps (OPS-1090)";
        serviceConfig = {
          StandardOutput = "socket";
          ExecStart = pkgs.writeShellScript "emergency-login-status" ''
            stamp() { ${pkgs.coreutils}/bin/stat -L -c %Y "$1" 2>/dev/null || echo 0; }
            echo "$(stamp /var/lib/emergency-login/last-ok) $(stamp ${dir}/console-ok) $(stamp ${dir}/copy-ok)"
          '';
          InaccessiblePaths = [
            "-${cfg.passwordFile}"
            "-${dir}/verifier"
          ];
          ProtectSystem = "strict";
          ProtectHome = true;
          PrivateDevices = true;
          NoNewPrivileges = true;
          RestrictAddressFamilies = [
            "AF_UNIX"
            "AF_INET"
            "AF_INET6"
          ];
        };
      };
    };

    systemd.timers.emergency-login-daily = {
      description = "Daily emergency login self-test (OPS-1090)";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = "*-*-* 09:00";
        Persistent = true;
        AccuracySec = "1s";
      };
    };

    systemd.sockets.emergency-login-status = {
      description = "Emergency login status, tailnet only (OPS-1090)";
      wantedBy = [ "sockets.target" ];
      socketConfig = {
        ListenStream = "${cfg.tailnetAddress}:${toString cfg.statusPort}";
        # tailscale0 may not exist yet when sockets.target is reached.
        FreeBind = true;
        Accept = true;
      };
    };
    networking.firewall.interfaces."tailscale0".allowedTCPPorts = [ cfg.statusPort ];
  };
}
