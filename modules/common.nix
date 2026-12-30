{
  config,
  pkgs,
  lib,
  utils,
  ...
}:
let
  inherit (config) hokage;
  inherit (hokage) userLogin;
  inherit (hokage) userNameLong;
  inherit (hokage) useInternalInfrastructure;
  inherit (hokage) excludePackages;

  inherit (lib)
    mkDefault
    ;

  # Import shared fish configuration
  sharedFishConfig = import ./uzumaki/fish/config.nix;
  fleetSafeGitAliasNames = [
    "gitpl"
    "gitplr"
    "gitsub"
  ];
  defaultFishAliases = lib.mapAttrs (_: v: mkDefault v) (
    builtins.removeAttrs sharedFishConfig.fishAliases fleetSafeGitAliasNames
  );
  forcedFleetSafeGitAliases = lib.mapAttrs (_: v: lib.mkForce v) (
    lib.getAttrs fleetSafeGitAliasNames sharedFishConfig.fishAliases
  );
in
{
  # NIX-348 makes the NixOS flake surface fail closed before this module can be
  # evaluated without an exact source revision. The legacy single-value file
  # below remains for switch kits and checks by hand; the richer evidence document
  # lives at /etc/pharos-deployment/evidence.json in the same active generation.
  environment.etc."pharos/host-preferences.json".source = ./pharos-host-preferences.json;
  # NIX-399: /etc/pharos/host-preferences.json is a generation symlink. A
  # container bind-mount of that file pins the old store inode across later
  # switches. Copy it atomically into a stable tmpfs directory instead; beacons
  # mount the directory and reread the file on every report cycle.
  system.activationScripts.pharosHostPreferences = {
    deps = [ "etc" ];
    text = ''
      install -d -m 0755 /run/pharos-preferences
      install -m 0644 /etc/pharos/host-preferences.json /run/pharos-preferences/.host-preferences.json.tmp
      mv -f /run/pharos-preferences/.host-preferences.json.tmp /run/pharos-preferences/host-preferences.json
    '';
  };
  environment.etc."pharos/deployed-revision".text = config.system.configurationRevision;

  # OPS-424's eMudhra distrust (G3, C1, C3) now comes from nixpkgs nss-cacert 3.131.1 itself; the
  # interim caCertificateBlacklist was dropped with that bump (OPS-486), because nixpkgs refuses to
  # blocklist certificates the bundle no longer contains.

  # OPS-430 (eMudhra, Python side): nixpkgs certifi uses its own bundle (which still has
  # "emSign ECC Root CA - G3") unless NIX_SSL_CERT_FILE points elsewhere. Point interactive
  # shells at the system bundle, which no longer carries the distrusted roots. Services that load
  # certifi need the same variable in their own environment (hsb0 uptime-kuma).
  environment.variables.NIX_SSL_CERT_FILE = "/etc/ssl/certs/ca-certificates.crt";

  # ════════════════════════════════════════════════════════════════════════════
  # IMPORTS - Shared modules
  # ════════════════════════════════════════════════════════════════════════════
  imports = [
    ./shared/ssh-fleet-nixos.nix # Fleet SSH config (NixOS system-level)
    ./shared/emergency-login # OPS-1090: user `sos`, password login from tailnet and home LAN only
    ./shared/free-space.nix # OPS-284: free space of every pool and disk, answered to the alerts on csb0
    ./shared/markus-login-nixos.nix # Additive markus login; mba remains primary
    ./shared/nix-store-health.nix # OPS-102: catch a wedged Nix store before a deploy does
    ./shared/static-id-gate.nix # NIX-354: refuse to ship two names on one uid/gid
    ./shared/zfs-arc.nix # OPS-1186: more room for file nodes in the ZFS cache
  ];

  # NIX-354: fish flips on a RUNTIME man-cache service ("Required for man
  # completions", both mkDefault in nixpkgs programs/fish.nix since 26.11).
  # That service brings a dynamically allocated mandb user+group — on csb1 the
  # allocator handed mandb gid 992 three weeks before pharos-container declared
  # the same gid statically, leaving two names on one id (found 2026-08-12).
  # Fleet servers need neither apropos nor fish man-page completion
  # descriptions; with both caches off no mandb user exists at all.
  documentation.man.cache.enable = false;
  documentation.man.cache.generateAtRuntime = false;

  # Add `markus` everywhere without changing hokage.userLogin, /home/mba
  # service paths, or existing recovery users. Hosts can mkForce-disable this
  # during rollout if a host-specific blocker appears.
  nixcfg.markusLogin.enable = mkDefault true;

  # Disable hokage's starship (we configure our own with shared TOML file)
  hokage.programs.starship.enable = false;

  # Disable atuin - causes fish shell to hang on some systems
  hokage.programs.atuin.enable = false;

  # Disable netbird - we use Tailscale/Headscale for mesh networking
  services.netbird.enable = lib.mkForce false;

  # Set some fish config
  # Note: Fish functions (pingt, sourcefish, etc.) are provided by uzumaki modules
  programs = {
    fish = {
      enable = true;
      shellInit = ''
        # Fix: Help messages to be shown in English, instead of German
        set -e LANGUAGE

        # NOTE: Mouse tracking reset removed - was breaking Starship $fill on hsb1
        # Fix tracked historically in PPM
      '';
      shellAliases = defaultFishAliases // forcedFleetSafeGitAliases;
      shellAbbrs = (lib.mapAttrs (_: v: mkDefault v) sharedFishConfig.fishAbbrs) // {
        # Force overrides for abbrs we want to take precedence over hokage
        nano = lib.mkForce "nano"; # hokage sets nano→micro, we want nano
        ping = lib.mkForce "pingt"; # hokage sets ping→gping, we want pingt
      };
      # interactiveShellInit is set by uzumaki/server.nix or uzumaki/desktop.nix
    };

    bash.shellAliases =
      (
        config.programs.fish.shellAliases
        // {
          # ═══════════════════════════════════════════════════════════
          # SSH Shortcuts (zellij auto-attach) - bash compatibility
          # Mirrors fish abbreviations
          # SSH config handles LAN/Tailscale fallback automatically
          # ═══════════════════════════════════════════════════════════

          # Home network
          hsb0 = "ssh hsb0 -t 'zellij attach hsb0 -c'";
          hsb1 = "ssh hsb1 -t 'zellij attach hsb1 -c'";
          hsb8 = "ssh hsb8 -t 'zellij attach hsb8 -c'";

          # Work network (nicknames)
          msbp = "ssh msbp -t 'zellij attach msbp -c'";

          # Cloud
          csb0 = "ssh csb0 -t 'zellij attach csb0 -c'";
          csb1 = "ssh csb1 -t 'zellij attach csb1 -c'";
        }
      )
      // forcedFleetSafeGitAliases;

    # yet-another-nix-helper
    # https://github.com/viperML/nh
    nh = {
      enable = true;
      clean.enable = true;
      clean.extraArgs = "--keep-since 14d --keep 4";
    };

    # fuzzy finder TUI
    # https://github.com/NixOS/nixpkgs/blob/master/nixos/modules/programs/television.nix
    television = {
      enable = true;
      # https://github.com/alexpasmantier/television/wiki/Shell-Autocompletion
      enableFishIntegration = true;
      enableBashIntegration = true;
    };
  };

  # Define a user account. Don't forget to set a password with "passwd".
  users.users = lib.genAttrs hokage.users (_userName: {
    isNormalUser = mkDefault true;
    description = mkDefault userNameLong;
    extraGroups = mkDefault [
      "networkmanager"
      "wheel"
      "docker"
      "dialout"
      "input"
    ];
    shell = mkDefault pkgs.fish;
    packages = mkDefault (
      with pkgs;
      [
      ]
    );
    # Set empty password initially. Don't forget to set a password with "passwd".
    initialHashedPassword = mkDefault null;
  });

  # Set your time zone.
  time.timeZone = "Europe/Vienna";

  # Select internationalisation properties.
  i18n.defaultLocale = "en_US.UTF-8";

  i18n.extraLocaleSettings = {
    # LC_ALL = "de_AT.UTF-8";
    LC_ADDRESS = "de_AT.UTF-8";
    LC_COLLATE = "de_AT.UTF-8";
    LC_CTYPE = "en_US.UTF-8";
    LC_IDENTIFICATION = "de_AT.UTF-8";
    LC_MEASUREMENT = "de_AT.UTF-8";
    LC_MONETARY = "de_AT.UTF-8";
    LC_NAME = "de_AT.UTF-8";
    LC_NUMERIC = "de_AT.UTF-8";
    LC_PAPER = "de_AT.UTF-8";
    LC_TELEPHONE = "de_AT.UTF-8";
    LC_TIME = "de_AT.UTF-8";
    # Use English for messages (e.g. error messages)
    # Although LANGUAGE still needed to be unset in fish shell
    LC_MESSAGES = "en_US.UTF-8";
  };

  # Configure console keymap
  console.keyMap = lib.mkDefault "de-latin1-nodeadkeys";

  networking = {
    networkmanager.enable = mkDefault true;
  };

  nix = {
    settings = {
      # Allow flakes
      experimental-features = [
        "nix-command"
        "flakes"
      ];

      # To do a "nix-build --repair" without sudo
      # We still need that to not get a "lacks a signature by a trusted key" error when building on a remote machine
      # https://wiki.nixos.org/wiki/Nixos-rebuild
      trusted-users = [
        "root"
        "@wheel"
      ];

      # Override hokage's invalid trusted-substituters (non-URL values break newer Nix validation)
      trusted-substituters = lib.mkForce [ ];

      # Allow fallback from local caches
      connect-timeout = 5;
      # Bail on a substituter that opens TCP but then trickles data — caps
      # the worst-case per-narinfo wait at 30s instead of the 300s default.
      # `fallback = true` then sends the request to the next substituter.
      stalled-download-timeout = 30;
      fallback = true;

      # NOTE: substituters and trusted-public-keys are managed exclusively by
      # the uzumaki module (modules/uzumaki/default.nix) via uzumaki.ncps.enable.
      # Do NOT set them here — duplicate mkOverride 0 causes list merges instead
      # of overrides, leaking hsb0.lan into hosts that can't reach it.
    };

    # Use symlink to the latest nixpkgs of the flake as nixpkgs, e.g. for nix-shell
    nixPath = [ "nixpkgs=/run/current-system/nixpkgs" ];

    # Try out the latest nix version
    package = mkDefault pkgs.nixVersions.latest;
  };

  # List packages installed in system profile. To search, run:
  # $ nix search wget

  environment.systemPackages =
    with pkgs;
    let
      requiredPackages = [
      ];
      optionalPackages = [
        # ══════════════════════════════════════════════════════════════════════
        # Core Tools
        # ══════════════════════════════════════════════════════════════════════
        wget # HTTP/FTP file downloader
        fish # Friendly interactive shell
        tmux # Terminal multiplexer (legacy)
        less # Pager for viewing files
        gnumake # Build automation tool

        # Terminfo: lets terminals we SSH IN from render correctly over the wire.
        # Ghostty advertises TERM=xterm-ghostty; without this entry ncurses tools
        # (clear/vim/htop) print "unknown terminal type" and tcell TUIs
        # (lazygit/lazydocker) crash (infocmp exit 1 -> *exec.ExitError).
        ghostty.terminfo # xterm-ghostty terminfo for remote SSH sessions

        # ══════════════════════════════════════════════════════════════════════
        # Git & Version Control
        # ══════════════════════════════════════════════════════════════════════
        gitFull # Git with gitk GUI
        gitflow # Git branching model extensions
        lazygit # Git TUI

        # ══════════════════════════════════════════════════════════════════════
        # System Monitoring
        # ══════════════════════════════════════════════════════════════════════
        htop # Interactive process viewer
        atop # Advanced system monitor
        btop # Beautiful resource monitor
        procs # Modern ps replacement
        lsof # List open files
        stress-ng # CPU/memory/IO stress testing

        # ══════════════════════════════════════════════════════════════════════
        # File Management
        # ══════════════════════════════════════════════════════════════════════
        mc # Midnight Commander file manager
        ranger # Terminal file manager with vim bindings
        broot # Fast directory navigator (br alias)
        erdtree # Modern tree replacement
        ouch # Compress/decompress archives

        # ══════════════════════════════════════════════════════════════════════
        # Modern CLI Replacements
        # ══════════════════════════════════════════════════════════════════════
        ripgrep # Fast grep replacement (rg)
        fd # Fast find replacement
        eza # Modern ls replacement
        bat # Cat with syntax highlighting
        bat-extras.batgrep # Ripgrep + bat integration
        bat-extras.batman # Man pages with bat
        tldr # Simplified man pages
        dust # Disk usage analyzer (du replacement)
        duf # Disk free viewer (df replacement)
        dua # Disk usage interactive (ncdu replacement)
        doggo # Modern dig replacement
        difftastic # Structural diff (syntax-aware)
        rdap # Modern whois replacement

        # ══════════════════════════════════════════════════════════════════════
        # Networking
        # ══════════════════════════════════════════════════════════════════════
        inetutils # Network utilities (ping, telnet, etc.)
        dig # DNS lookup utility
        netcat-openbsd # Netcat with Unix socket support
        nmap # Network scanner
        gping # Graphical ping
        speedtest-go # Internet speed test CLI

        # ══════════════════════════════════════════════════════════════════════
        # Terminal & Multiplexing
        # ══════════════════════════════════════════════════════════════════════
        zellij # Modern terminal multiplexer
        upterm # Secure terminal-session sharing
        starship # Cross-shell prompt (config via theme-hm.nix)
        nano # Simple text editor

        # ══════════════════════════════════════════════════════════════════════
        # Development & Build Tools
        # ══════════════════════════════════════════════════════════════════════
        jq # JSON processor
        just # Modern make alternative
        devenv # Development environments CLI
        bun # JS runtime + package manager (provides bun, bunx)
        nix-tree # Explore Nix store dependencies
        nix-output-monitor # Beautiful nix build output with ETA (nom)

        # ══════════════════════════════════════════════════════════════════════
        # Backup & Security
        # ══════════════════════════════════════════════════════════════════════
        restic # Fast, encrypted backups

        # ══════════════════════════════════════════════════════════════════════
        # System Administration
        # ══════════════════════════════════════════════════════════════════════
        sysz # Systemctl with fzf interface
        neosay # Send messages to Matrix rooms

        # ══════════════════════════════════════════════════════════════════════
        # Disabled packages
        # ══════════════════════════════════════════════════════════════════════
        # neovim              # Replaced by helix
        # pingu               # Colorful ping (prefer gping)
        # television          # Fuzzy finder TUI (broken)
        # isd                 # Systemd TUI (broken in unstable)
      ];
    in
    requiredPackages ++ utils.removePackagesByName optionalPackages excludePackages;

  # `programs.nh.clean` is already enabled weekly by the shared hokage module;
  # do not enable the competing nix.gc timer. Optimisation gets a separate
  # weekly window, with jitter to avoid a fleet-wide I/O spike.
  nix.optimise = {
    automatic = true;
    dates = "Sun *-*-* 06:15:00";
    randomizedDelaySec = "45m";
  };

  # Add Restic Security Wrapper
  # https://wiki.nixos.org/wiki/Restic
  # Use lib.mkForce to prevent capability duplication from external hokage
  security.wrappers.restic = {
    source = "${pkgs.restic.out}/bin/restic";
    owner = userLogin;
    group = "users";
    permissions = "u=rwx,g=,o=";
    capabilities = lib.mkForce "cap_dac_read_search=+ep";
  };

  # Enable memory-safe implementation of the sudo command
  security.sudo-rs.enable = true;
  # sudo-rs needs its OWN NOPASSWD toggle — the classic `security.sudo.
  # wheelNeedsPassword` is a no-op once sudo-rs is the active binary. Without
  # this, passwordless remote `nixos-rebuild` breaks on any host whose users
  # have no password (the hsb9 onboarding catch-22, NIX-138 2026-05-27).
  security.sudo-rs.wheelNeedsPassword = false;

  system = {
    # NOTE: nixpkgs symlink is created by external hokage's common.nix
    # See: https://discourse.nixos.org/t/do-flakes-also-set-the-system-channel/19798/18

    # Careful with this, see https://wiki.nixos.org/wiki/FAQ/When_do_I_update_stateVersion
    # Also see https://mynixos.com/nixpkgs/option/system.stateVersion
    stateVersion = "24.11";
  };

  # https://rycee.gitlab.io/home-manager/options.html
  # https://nix-community.github.io/home-manager/options.html#opt-home.file
  # Backup existing files instead of failing when they would be clobbered.
  # mkForce: pbek's hokage common.nix now sets "backup" at the same priority
  # (NIX-557). Ours stays: `just switch` passes `-b hm-backup` on macOS too,
  # and hosts already carry *.hm-backup files.
  home-manager.backupFileExtension = lib.mkForce "hm-backup";

  home-manager.users = lib.genAttrs hokage.usersWithRoot (_userName: {
    imports = [
      # Themed starship, zellij, and eza (consolidated into uzumaki)
      ./uzumaki/theme/theme-hm.nix
      ./uzumaki/stasysmo/home-manager.nix
    ];

    # Pass hostname explicitly (builtins.getEnv doesn't work during NixOS eval)
    theme.hostname = config.networking.hostName;

    # The home.stateVersion option does not have a default and must be set
    home.stateVersion = "24.11";

    # Forward the default-on system setting to each managed fish account; no launchd on Linux.
    services.stasysmo.enable = lib.mkIf (config.services.stasysmo.enable or false) true;

    # Starship config now managed by theme-hm.nix (per-host colors)
    # Old static config removed: home.file.".config/starship.toml".source = ./shared/starship.toml;

    # Enable fish and bash in home-manager to use enableFishIntegration and enableBashIntegration
    programs = {
      # Starship: Managed by theme-hm.nix (no workaround needed with hokage.catppuccin.enable = false)
      # Enable https://direnv.net/
      direnv = {
        enable = true;
        nix-direnv.enable = true;
      };

      fish = {
        enable = true;
        shellAliases = defaultFishAliases // forcedFleetSafeGitAliases;
        shellAbbrs = (lib.mapAttrs (_: v: mkDefault v) sharedFishConfig.fishAbbrs) // {
          # Force overrides for abbrs we want to take precedence over hokage
          nano = lib.mkForce "nano"; # hokage sets nano→micro, we want nano
          ping = lib.mkForce "pingt"; # hokage sets ping→gping, we want pingt
        };
        # Starship init (since programs.starship is disabled to allow theme-hm.nix config)
        interactiveShellInit = lib.mkAfter ''
          if test "$TERM" != "dumb"
            starship init fish | source
          end
        '';
      };
      bash = {
        enable = true;
        shellAliases = forcedFleetSafeGitAliases;
      };

      # Run nix-shell, etc. in the fish shell instead of bash
      nix-your-shell = {
        enable = true;
        enableFishIntegration = true;
      };

      # Zellij: COMPLETELY disable hokage's programs.zellij
      # We manage config via theme-hm.nix home.file instead
      # Zellij binary is installed via environment.systemPackages
      zellij = {
        enable = lib.mkForce false;
        settings = lib.mkForce { };
        enableFishIntegration = lib.mkForce false;
        enableBashIntegration = lib.mkForce false;
      };

      # A smarter cd command
      # https://github.com/ajeetdsouza/zoxide
      zoxide = {
        enable = true;
        enableFishIntegration = true;
        enableBashIntegration = true;
        # NIX-158: `--cmd cd` conflicted with hokage's own `cd` history function
        # (fish `embedded:functions/cd.fish`) — zoxide aborted its init with an
        # "infinite loop detected" error, leaving NO working `z` and a broken `cd`.
        # Default init instead: `z`/`zi` for zoxide jumps, `cd` stays hokage's
        # dir-history function. mkForce still overrides hokage's own options.
        options = lib.mkForce [ ];
      };

      # Post-modern editor (like vim)
      helix = {
        enable = true;
        defaultEditor = useInternalInfrastructure;
        settings = {
          # Tokyo Night theme (no mkForce needed with hokage.catppuccin.enable = false)
          theme = "tokyonight_storm";
        };
      };

      # Fresh — terminal IDE / text editor (getfresh.dev). Upstream HM module,
      # pkgs.fresh-editor (Hydra-cached). Enable only; helix stays $EDITOR.
      fresh-editor.enable = true;
    };
  });

  # Enable ZRAM swap to get more memory
  # https://search.nixos.org/options?channel=23.11&from=0&size=50&sort=relevance&type=packages&query=zram
  zramSwap = {
    enable = mkDefault true;
  };
}
