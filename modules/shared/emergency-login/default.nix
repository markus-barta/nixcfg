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
# The only other copy is in 1Password (decided by Markus, 2026-12-17): no secret store, no other
# server. So a server counts as done only after `emergency-login copy-ok` compared that copy.
#
# Once a password is set, neither boot nor switch touches it. A damaged or lost file therefore
# makes the self-test fail (alert) instead of silently replacing the password people know.
#
# THE CONSOLE TEST
# ================
# `emergency-login drill` sets a throwaway password for the quarterly test of the provider's console.
# The real hash is saved first (verifier) and comes back by `drill-end`, by a timer, at a switch or
# rollback, or at boot before anybody can log in. Everything that changes the password runs under one
# lock. Between the two passwords the account is locked for two seconds, so every login belongs
# clearly to one of them, and only those of the test are closed.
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
  passwordFile = "${dir}/password";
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
          "emergency-login-cleanup.service"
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
          LoadCredential = "password:${passwordFile}";
          TimeoutStartSec = 90;
        };
        script = tryLogin + "\ntry\n";
      }
      extra
    ];

  # ── console test ─────────────────────────────────────────────────────────────────────────
  verifier = "${dir}/verifier"; # the real hash while a console test is open
  endSessions = "/run/emergency-login-end-sessions"; # logins older than this moment belonged to the test
  # One at a time: whoever changes the password or the verifier.
  lock = ''
    exec 9>/run/emergency-login.lock
    flock -w 60 9 || { echo "another change of the emergency password hangs" >&2; exit 1; }
  '';
  # No password works. Who was just logging in with the old one is through after two seconds.
  closeDoor = ''
    echo '${user}:!' | chpasswd -e
    sleep 2
  '';
  # Puts the real hash back. Needs no password file, network or logind.
  putBack = ''
    if [ -s ${verifier} ]; then
      # Logins from before this moment belonged to the test.
      awk '{ printf "%d\n", $1 * 1000000 }' /proc/uptime > ${endSessions}
      chpasswd -e < ${verifier}
      rm ${verifier}
      sync ${dir}
    fi
  '';
  # Prints the logins of the user, one per line; fails if logind does not answer in time.
  listLogins = ''
    set -o pipefail
    logins() {
      timeout 5 loginctl list-sessions --json=short |
        jq -r '.[] | select(.user == "${user}" and .class != "manager") | .session'
    }
  '';
  cleanup = ''
    ${lock}
    if [ -s ${verifier} ]; then
      ${closeDoor}
    fi
    ${putBack}
    [ -e ${endSessions} ] || exit 0
    ${listLogins}
    moment=$(cat ${endSessions})
    for _ in {1..10}; do
      open=0
      # A list that cannot be read, or not in time, counts as "still open".
      list=$(logins) || open=1
      for session in $list; do
        since=$(timeout 5 loginctl show-session "$session" -P TimestampMonotonic) || { open=1; continue; }
        [ "$since" -lt "$moment" ] || continue
        open=1
        timeout 5 loginctl terminate-session "$session" || true
      done
      if [ "$open" = 0 ]; then
        rm ${endSessions}
        exit 0
      fi
      sleep 1
    done
    echo "a login of the console test is still open" >&2
    exit 1
  '';
  tools = [
    pkgs.coreutils
    pkgs.gawk
    pkgs.getent
    pkgs.jq
    pkgs.shadow
    pkgs.util-linux
    config.systemd.package
  ];

  tool = pkgs.writeShellApplication {
    name = "emergency-login";
    runtimeInputs = tools;
    text = ''
      umask 077
      usage() {
        echo "usage: emergency-login drill [MINUTES] | drill-end [complete] | copy-ok | new-password" >&2
        exit 2
      }
      [ "$(id -u)" = 0 ] || { echo "run it with sudo" >&2; exit 1; }
      ${listLogins}
      # Exit code 3 tells the console script that the open test belongs to somebody else.
      no_drill() {
        [ ! -e ${verifier} ] && [ ! -e ${endSessions} ] ||
          { echo "a console test is still open: emergency-login drill-end" >&2; exit 3; }
      }
      nobody() {
        local left
        for _ in {1..15}; do
          if left=$(logins) && [ -z "$left" ]; then return 0; fi
          sleep 1
        done
        echo "somebody is logged in as ${user}, or logind does not answer; no test now" >&2
        return 1
      }
      case "''${1:-}" in
        # Starts a console test. The throwaway password comes on stdin. The real hash is saved and the
        # way back is armed before anything changes.
        drill)
          minutes=''${2:-20}
          [[ $minutes =~ ^([1-9]|[1-5][0-9]|60)$ ]] || usage
          ${lock}
          no_drill
          systemctl start emergency-login-test.service
          IFS= read -r throwaway
          [[ $throwaway =~ ${format} ]] || { echo "the throwaway password has the wrong format" >&2; exit 1; }
          nobody
          # An old timer of an ended test is in the way.
          systemctl stop emergency-login-drill-end.timer 2>/dev/null || true
          systemd-run --quiet --collect --on-active="''${minutes}min" --timer-property=AccuracySec=1s \
            --unit=emergency-login-drill-end systemctl start emergency-login-cleanup.service
          systemctl is-active --quiet emergency-login-drill-end.timer
          getent shadow ${user} | cut -d: -f1,2 > ${verifier}.new
          sync ${verifier}.new
          mv ${verifier}.new ${verifier}
          sync ${dir}
          systemctl start emergency-login-drill.service
          ${closeDoor}
          if ! left=$(logins) || [ -n "$left" ]; then
            ${putBack}
            rm -f ${endSessions}
            echo "somebody just logged in as ${user}; no test now" >&2
            exit 1
          fi
          printf '${user}:%s\n' "$throwaway" | chpasswd
          echo "throwaway password set, the real one comes back in $minutes minutes at the latest"
          ;;
        # Waits for a test that is just starting. "complete" records the test.
        drill-end)
          [[ ''${2:-} =~ ^(complete)?$ ]] || usage
          systemctl start emergency-login-cleanup.service
          no_drill
          # Its timer may stay: without an open test it does nothing, and the next one replaces it.
          systemctl start emergency-login-test.service
          if [ "''${2:-}" = complete ]; then
            touch ${dir}/console-ok
            echo "real password back and tested, console test recorded"
          else
            echo "real password back and tested"
          fi
          ;;
        # Compares the copy from 1Password (stdin) with the password of this server, and remembers for
        # which password that was.
        copy-ok)
          ${lock}
          password=$(cat ${passwordFile})
          copy=$(cat)
          if [ -n "$password" ] && [ "$copy" = "$password" ]; then
            sha256sum < ${passwordFile} > ${dir}/copy-ok
            echo identical
          else
            rm -f ${dir}/copy-ok
            echo different
            exit 1
          fi
          ;;
        # Makes a new password on purpose. The copy in 1Password has to be saved again.
        new-password)
          (
            ${lock}
            no_drill
            rm -f ${passwordFile} ${dir}/copy-ok
            echo '${user}:!' | chpasswd -e
          )
          systemctl restart emergency-login-password.service
          systemctl start emergency-login-test.service
          echo "new password set and tested; save the copy in 1Password again"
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
        path = tools;
        serviceConfig = {
          Type = "oneshot";
          UMask = "0077";
        };
        script = ''
          ${lock}
          install -d -m 0700 -o root -g root ${dir}
          case "$(getent shadow ${user} | cut -d: -f2)" in
            '!') ;;
            '!'*) echo "${user} was locked by hand; nothing changed" >&2; exit 1 ;;
            *) exit 0 ;;
          esac
          # The user comes back after a rollback: 1Password must not end up with another password.
          if [ -e ${dir}/copy-ok ] && { [ ! -e ${passwordFile} ] || [ "$(sha256sum < ${passwordFile})" != "$(cat ${dir}/copy-ok)" ]; }; then
            echo "the password file is gone or changed since its copy was confirmed; ${user} stays locked" >&2
            echo "bring the file back from 1Password, or: emergency-login new-password" >&2
            exit 1
          fi
          if [ ! -e ${passwordFile} ]; then
            shuf -r -n 7 --random-source=/dev/urandom ${words} | paste -sd. > ${passwordFile}.new
            sync ${passwordFile}.new
            mv ${passwordFile}.new ${passwordFile}
          fi
          password=$(< ${passwordFile})
          format='${format}'
          [[ $password =~ $format ]] || { echo "the password file has the wrong format; ${user} stays locked" >&2; exit 1; }
          printf '${user}:%s\n' "$password" | chpasswd
        '';
      };

      # A crash or power cut in the middle of a console test (a clean shutdown ends it through -drill):
      # the real password is back before anybody can log in.
      emergency-login-restore = {
        description = "Put the real emergency password back (OPS-1090)";
        wantedBy = [ "multi-user.target" ];
        before = [
          "emergency-login-password.service"
          "getty.target"
          "sshd.service"
          "systemd-user-sessions.service"
        ];
        path = tools;
        unitConfig.ConditionPathExists = verifier;
        serviceConfig = {
          Type = "oneshot";
          UMask = "0077";
          TimeoutStartSec = 90;
        };
        script = lock + putBack;
      };

      # Active while a console test is open. A switch to a generation without this module stops it first,
      # and that ends the test while the user still exists.
      emergency-login-drill = {
        description = "A console test is open (OPS-1090)";
        path = tools;
        serviceConfig = {
          Type = "oneshot";
          RemainAfterExit = true;
          UMask = "0077";
          ExecStart = "${pkgs.coreutils}/bin/true";
          TimeoutStopSec = "5min";
        };
        preStop = ''
          [ -e ${verifier} ] || [ -e ${endSessions} ] || exit 0
          ${cleanup}
        '';
      };

      # Ends a console test: real password back, then its logins closed with everything started in them.
      # Logins made after that moment used the real password and are left alone.
      emergency-login-cleanup = {
        description = "End a console test (OPS-1090)";
        wantedBy = [ "multi-user.target" ];
        after = [ "emergency-login-restore.service" ];
        path = tools;
        unitConfig = {
          # No condition on the two files: a test that is just starting holds the lock and has none yet.
          StartLimitIntervalSec = 0;
        };
        serviceConfig = {
          Type = "oneshot";
          UMask = "0077";
          Restart = "on-failure";
          RestartSec = 30;
          ExecStartPost = "${config.systemd.package}/bin/systemctl stop --no-block emergency-login-drill.service";
        };
        script = cleanup;
      };

      # By hand, after a switch and around a console test: one try, the result is the exit code.
      emergency-login-test = selfTest { };

      # By its timer only. last-ok is the 09:00 this run belongs to, so a success by hand or a late
      # catch-up can never hide a failed or skipped run from ops-alerts.
      emergency-login-daily = selfTest {
        # By hand it would hide a scheduled run that never came.
        unitConfig.RefuseManualStart = true;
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
            "-${passwordFile}"
            "-${verifier}"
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
        # hsb1 has no host firewall, so the port refuses everybody else by itself.
        IPAddressAllow = tailnet;
        IPAddressDeny = "any";
      };
    };
    networking.firewall.interfaces."tailscale0".allowedTCPPorts = [ cfg.statusPort ];
  };
}
