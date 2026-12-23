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
#   * nixpkgs derives PAM's unixAuth for sshd from the GLOBAL PasswordAuthentication. With "no" the
#     PAM stack is only pam_deny, so a Match block alone refuses every password. The block names a PAM
#     service of its own; that of sshd stays as it is. Otherwise the old sshd would accept passwords
#     from everywhere in the moment of the first switch, between the new PAM file and its restart.
#   * keyboard-interactive would be a second door for the same password, and a Match on
#     PasswordAuthentication does not close it. It has to be off globally.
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
# The quarterly test of the provider's console uses an account of its own, `sostest`: a twin of `sos`
# with a throwaway password, at the console only, locked except during a test. So a test never touches
# the real password, and every login of `sostest` belongs to a test. One unit is the whole test:
# however it ends (time, drill-end, switch, rollback, shutdown), the account is locked and everything
# in its logins is killed. What holds in any case is its shell: it opens only while a test is open, and
# that mark is in memory, so it is gone after a power cut and can be removed from a full disk.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nixcfg.emergencyLogin;
  user = "sos";
  testUser = "sostest"; # for the console test
  testOpen = "/run/emergency-login-test-open"; # there while a console test is open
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

  testShell = pkgs.writeTextFile {
    name = "emergency-test-shell";
    executable = true;
    destination = "/bin/emergency-test-shell";
    # In its own slice, or the end of the test could not find everything started in it.
    text = ''
      #!${pkgs.bashNonInteractive}/bin/bash
      [[ -e ${testOpen} && $(</proc/self/cgroup) == *"/user-$UID.slice/"* ]] || { echo "no console test is open"; exit 1; }
      exec ${shell}/bin/emergency-shell "$@"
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
  throwawayFile = "/run/emergency-login-throwaway"; # only between `drill` and the start of its unit
  # One at a time: whoever changes a password or starts and ends a test.
  lock = ''
    exec 9>/run/emergency-login.lock
    flock -w 60 9 || { echo "another change of the emergency login hangs" >&2; exit 1; }
  '';
  # Nothing confirmed yet, or exactly this file.
  confirmed = ''{ [ ! -e ${dir}/copy-ok ] || { [ -e ${passwordFile} ] && [ "$(sha256sum < ${passwordFile})" = "$(cat ${dir}/copy-ok)" ]; }; }'';
  lockTestUser = "chpasswd -e <<< '${testUser}:!'";
  # Asks systemd, not logind: the slice holds the logins with everything started in them, root shells too.
  endDrill = ''
    rm -f ${testOpen} ${throwawayFile}
    uid=$(id -u ${testUser})
    quiet=0
    for _ in {1..30}; do
      [ "$(getent shadow ${testUser} | cut -d: -f2)" = '!' ] || ${lockTestUser} || true
      if [ "$(getent shadow ${testUser} | cut -d: -f2)" = '!' ] && ! pgrep -u ${testUser} >/dev/null &&
        ! grep -qs 'populated 1' "/sys/fs/cgroup/user.slice/user-$uid.slice/cgroup.events"; then
        # Three times in a row, for a login that was just under way.
        quiet=$((quiet + 1))
        if [ "$quiet" -ge 3 ]; then
          # Its user manager was killed below and would stay behind as a failed unit, which raises alerts.
          systemctl reset-failed "user@$uid.service" 2>/dev/null || true
          exit 0
        fi
      else
        quiet=0
        systemctl kill -s KILL "user-$uid.slice" 2>/dev/null || true
        pkill -KILL -u ${testUser} || true
      fi
      sleep 1
    done
    echo "${testUser} is not locked or still logged in" >&2
    exit 1
  '';
  tools = [
    pkgs.coreutils
    pkgs.getent
    pkgs.gnugrep
    pkgs.procps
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
        echo "usage: emergency-login drill | drill-end [complete] | copy-ok | new-password" >&2
        exit 2
      }
      [ "$(id -u)" = 0 ] || { echo "run it with sudo" >&2; exit 1; }
      case "''${1:-}" in
        # Starts a console test of 20 minutes. The throwaway password comes on stdin. Exit code 3 tells the
        # console script that the open test belongs to somebody else.
        drill)
          ${lock}
          [[ $(systemctl show -P ActiveState emergency-login-drill.service) =~ ^(inactive|failed)$ ]] ||
            { echo "a console test is still open: emergency-login drill-end" >&2; exit 3; }
          IFS= read -r throwaway
          [[ $throwaway =~ ${format} ]] || { echo "the throwaway password has the wrong format" >&2; exit 1; }
          printf '${testUser}:%s\n' "$throwaway" > ${throwawayFile}
          systemctl start emergency-login-drill.service
          systemctl is-active --quiet emergency-login-drill.service
          echo "${testUser} has the throwaway password for 20 minutes at most"
          ;;
        # Waits for a test that is just starting. "complete" records the test.
        drill-end)
          [[ ''${2:-} =~ ^(complete)?$ ]] || usage
          ${lock}
          systemctl stop emergency-login-drill.service
          # Once more by itself, in case the unit could not finish.
          ( ${endDrill} )
          systemctl reset-failed emergency-login-drill.service 2>/dev/null || true
          if [ "''${2:-}" = complete ]; then
            touch ${dir}/console-ok
            echo "${testUser} locked, console test recorded"
          else
            echo "${testUser} locked"
          fi
          ;;
        # Compares the copy from 1Password (stdin) with the password of this server, and remembers for
        # which password that was.
        copy-ok)
          ${lock}
          password=$(cat ${passwordFile})
          copy=$(cat)
          if [ "$copy" = "$password" ]; then
            # A damaged file must not become the confirmed password.
            [[ $password =~ ${format} ]] || { echo "the password file has the wrong format" >&2; exit 1; }
            ${confirmed} || { echo "the password file changed since its copy was confirmed; on purpose: emergency-login new-password" >&2; exit 1; }
            systemctl start emergency-login-test.service ||
              { echo "this server itself does not accept the password in its file" >&2; exit 1; }
            sha256sum < ${passwordFile} > ${dir}/copy-ok
            echo identical
          else
            # Unconfirmed from now on. The digest stays: it guards the known password after a rollback.
            [ ! -e ${dir}/copy-ok ] || touch -d @0 ${dir}/copy-ok
            echo different
            exit 1
          fi
          ;;
        # Makes a new password on purpose. The copy in 1Password has to be saved again.
        new-password)
          (
            ${lock}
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
        assertion = lib.elem user cfg.passwordUsers && !lib.elem testUser cfg.passwordUsers;
        message = "nixcfg.emergencyLogin: ${user} must stay in passwordUsers, ${testUser} out of it (console only).";
      }
    ];

    users.users = lib.genAttrs [ user testUser ] (name: {
      isNormalUser = true;
      description = "Emergency login${lib.optionalString (name == testUser) ", console test"} (OPS-1090)";
      extraGroups = [ "wheel" ];
      # Root-owned and not writable: no start files, and nobody can plant a key.
      home = "/var/empty";
      createHome = false;
      shell =
        if name == testUser then
          "${testShell}/bin/emergency-test-shell"
        else
          "${shell}/bin/emergency-shell";
      # First creation only (mutableUsers); emergency-login-password opens ${user}, a test ${testUser}.
      hashedPassword = "!";
    });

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
          PAMServiceName emergency-login-sshd
        Match all
      '';
    };
    security.pam.services.emergency-login-sshd = {
      inherit (config.security.pam.services.sshd) startSession showMotd;
      unixAuth = true;
    };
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
          if ! ${confirmed}; then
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

      # The console test: `emergency-login drill` starts it, its end locks the account again.
      emergency-login-drill = {
        description = "A console test is open (OPS-1090)";
        path = tools;
        # A switch leaves an open test alone; one that removes this module ends it.
        restartIfChanged = false;
        unitConfig.ConditionPathExists = throwawayFile;
        onFailure = [ "emergency-login-lock-test.service" ];
        serviceConfig = {
          Type = "exec";
          UMask = "0077";
          ExecStart = "${pkgs.coreutils}/bin/sleep 20m";
          TimeoutStopSec = 90;
        };
        preStart = ''
          chpasswd < ${throwawayFile}
          rm ${throwawayFile}
          install -m 0644 /dev/null ${testOpen}
        '';
        postStop = endDrill;
      };

      # Locks the account again after a power cut or a failed end, and keeps trying. Nothing waits for it:
      # without an open test the shell of the account does not open anyway.
      emergency-login-lock-test = {
        description = "Lock the account of the console test (OPS-1090)";
        wantedBy = [ "multi-user.target" ];
        path = tools;
        unitConfig = {
          ConditionPathExists = "!${testOpen}";
          StartLimitIntervalSec = 0;
        };
        serviceConfig = {
          Type = "oneshot";
          Restart = "on-failure";
          RestartSec = 60;
        };
        script = ''
          ${lock}
          [ ! -e ${testOpen} ] || exit 0 # a new test has started meanwhile
          ${endDrill}
        '';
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
          InaccessiblePaths = "-${passwordFile}";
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
