# OPS-1184: which hausnetz runs is not a matter of the server's configuration. The configuration keeps everything around the
# program (unit, rights, keys, options, firewall) and one pinned release. `hausnetz-version put vVERSION` brings another release
# without a change here and without a switch, as long as it fits the frame of the pinned one; else it comes through the pin.
{
  config,
  lib,
  pkgs,
  utils,
  ...
}:
let
  cfg = config.nixcfg.hausnetzVersion;
  pinned = cfg.source.packages.${pkgs.stdenv.hostPlatform.system}.default;
  # One of each per pinned release: with another pin the units start another link, and with the pin from before, for example
  # after a rollback of the host, again the program that ran with it.
  name = "hausnetz-${builtins.substring 0 12 cfg.source.rev}";
  profile = "/nix/var/nix/profiles/${name}";
  link = "/run/hausnetz-version/${name}";
  home = "/var/lib/hausnetz-version";
  # HNET-842: only manage companion units the host starts with Hausnetz.
  hausnetz = config.services.hausnetz;
  leases = hausnetz.discovery.leasesFile != null;
  radio = hausnetz.shellyHeal.interface != null && hausnetz.shellyHeal.mode != "off";
  localRepository = lib.hasPrefix "/" cfg.repository;
  substitutions = {
    "@radioReady@" = lib.optionalString radio (
      " &&\n      "
      + ''{ [ "$radio" != active ] || systemctl is-active -q hausnetz-shelly-radio.service; }''
    );
    "@leasesReady@" = lib.optionalString leases (
      " &&\n      " + ''[ "$(systemctl show hausnetz-leases.service -P Result)" = success ]''
    );
    "@radioState@" =
      lib.optionalString radio "$(systemctl is-active hausnetz-shelly-radio.service || true)";
    "@leasesStop@" = lib.optionalString leases " hausnetz-leases.service";
    "@buildFlags@" = lib.optionalString localRepository " --offline";
  };
  # What the module takes for its package. The link leads out of the store on purpose.
  follow = pkgs.runCommandLocal "hausnetz-link" { meta.mainProgram = "hausnetz"; } ''
    mkdir -p "$out/bin"
    ln -s ${link}/bin/hausnetz "$out/bin/hausnetz"
  '';
  settings = pkgs.writeText "hausnetz-version.json" (
    builtins.toJSON {
      inherit home profile link;
      program = lib.getExe follow;
      inherit (cfg) repository deployLock address;
      pinned = {
        path = "${pinned}";
        revision = cfg.source.rev;
      };
      # What has to be the same as in the pinned release: what the program may do here, and what it is built from.
      frame = [
        "nix/module.nix"
        "internal/hostcaps/capabilities.json"
        "flake.nix"
        "flake.lock"
        "go.mod"
        "go.sum"
        # The invoice reader stays at the pin, so both sides of their talk have to.
        "cmd/hausnetz/invoice_reader.go"
        "internal/invoicereader"
        "internal/invoicepoppler"
        "internal/invoicewire"
        "internal/energy/invoice.go"
      ];
      # The same tools as for the pinned program, so a release that becomes the pin later is the same store path.
      nixpkgs = "${cfg.nixpkgs}";
    }
  );
  command = pkgs.writeShellApplication {
    name = "hausnetz-version";
    runtimeInputs = [
      config.nix.package
      config.systemd.package
      pkgs.coreutils
      pkgs.curl
      pkgs.findutils
      pkgs.git
      pkgs.gnugrep
      pkgs.gnused
      pkgs.jq
    ]
    ++ lib.optional (!localRepository) pkgs.openssh
    ++ [ pkgs.util-linux ];
    text =
      "settings=${settings}\n"
      + lib.replaceStrings (builtins.attrNames substitutions) (builtins.attrValues substitutions) (
        builtins.readFile ./hausnetz-version.sh
      );
  };
in
{
  options.nixcfg.hausnetzVersion = {
    enable = lib.mkEnableOption "hausnetz from a link whose version `hausnetz-version` sets (OPS-1184)";
    source = lib.mkOption {
      type = lib.types.raw;
      description = "The pinned hausnetz flake input: its module must be the one that is imported.";
    };
    nixpkgs = lib.mkOption {
      type = lib.types.raw;
      description = "The nixpkgs flake input that the pinned program is built with.";
    };
    repository = lib.mkOption {
      type = lib.types.str;
      default = "ssh://git@github.com/inspr-at/hausnetz";
      description = "Git remote URL or absolute path to a local bundle. Root needs read access.";
    };
    address = lib.mkOption {
      type = lib.types.str;
      default = "http://127.0.0.1:8377";
      description = "Where the program answers on this host.";
    };
    deployLock = lib.mkOption {
      type = lib.types.str;
      default = "/run/hausnetz-deploy.lock";
      description = "Lock shared with host deployments, if configured. The default uses a dedicated lock in /run.";
    };
  };

  config = lib.mkIf cfg.enable {
    services.hausnetz.package = follow;
    environment.systemPackages = [ command ];
    # Before any unit is started or restarted, at the start of the host and at a switch: what counts. The host never stays
    # without a program: if the profile can't be read, it is the pinned one, and the check below reports the difference.
    system.activationScripts.hausnetz-version = ''
      mkdir -p /run/hausnetz-version
      ln -sfn "$(readlink -e ${profile} || echo ${pinned})" ${link}
      if [ -d ${home} ]; then ${pkgs.findutils}/bin/find ${home} -maxdepth 1 -name 'back-*' ! -name back-${name} -delete; fi
    '';
    systemd.services.hausnetz = {
      # The unit itself no longer names the program.
      restartTriggers = [ pinned ];
      # Nothing starts it while its data is copied.
      unitConfig.ConditionPathExists = "!${link}.hold";
    };
    # Asked for together with hausnetz, so the same: a copy by the program before must not pass for one by the next.
    systemd.services.hausnetz-leases = lib.mkIf leases {
      unitConfig.ConditionPathExists = "!${link}.hold";
    };
    # Whether what runs is what counts. A failed unit is what the daily look at the hosts reports.
    systemd.services.hausnetz-version-check = {
      description = "Look whether the hausnetz that runs is the one that counts (OPS-1184)";
      serviceConfig = {
        Type = "oneshot";
        ExecStart = "${lib.getExe command} check";
      };
    };
    systemd.timers.hausnetz-version-check = {
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = "*:09/15";
        RandomizedDelaySec = "1m";
      };
    };
    # The reader's root only holds its own closure, so it can't follow the link. It keeps the pinned program; hausnetz asks it
    # over a protocol with a version number. tests/hausnetz-version-eval.nix compares its line with the module's own.
    systemd.services."hausnetz-invoice-reader@" = lib.mkIf config.services.hausnetz.energy.enable {
      serviceConfig.ExecStart = lib.mkForce (
        utils.escapeSystemdExecArgs [
          (lib.getExe pinned)
          "invoice-reader"
          "/tools/pdfinfo"
          "/tools/pdftotext"
          "/tools/pdftocairo"
        ]
      );
    };
  };
}
