# ╔══════════════════════════════════════════════════════════════════════════════╗
# ║        mbp2606 — `mba` user (Markus's backup/admin account)                 ║
# ╚══════════════════════════════════════════════════════════════════════════════╝
#
# Was hosts/mbp0/ until 2026-08-07 (NIX-216). The machine is now Mailina's; her
# config is the sibling ./home-mailina.nix. `mba` is retained deliberately as a
# backup/admin account — that is wanted, not a leftover, and is NOT a security
# item to "clean up".
#
# Legacy template notes below still describe how to spin up a new macOS host:
#
# Then customize:
#   1. Update theme.hostname below
#   2. Update home.username and home.homeDirectory
#   3. Update Git identity
#   4. Fix architecture in home.packages (x86_64 vs aarch64)
#   5. Add host to theme-palettes.nix
#   6. Add host to flake.nix
#
# See docs/MACOS-SETUP.md for detailed instructions.
#
{
  config,
  pkgs,
  lib,
  inputs,
  ...
}:

let
  macosCommon = import ../../modules/uzumaki/macos-common.nix { inherit pkgs lib; };
in
{
  # ============================================================================
  # Module Imports
  # ============================================================================
  imports = [
    ../../modules/uzumaki/home-manager.nix
    ../../modules/aeon-remote-guard
    ../../modules/shared/ssh-fleet.nix # Declarative SSH config for fleet hosts (LAN → Tailscale fallback, nicknames)
    ./mem-guard.nix # OPS-341: memory guard for the aithema browser-test lane, started by mba's crontab
    # markus-defaults bundles all 3 INSPR public modules + Markus's values
    # (identities, contexts, instances, encrypted-secrets root)
    ../../modules/shared/markus-defaults.nix
    # Inbound SSH trust — declarative ~/.ssh/authorized_keys from the shared
    # keyring (NIX-215: admit markus@mbp2607; additive, mba@mbp0 stays).
    inputs.inspr-modules.homeManagerModules.ssh-authorized
    ../../modules/shared/ssh-authorized.nix
  ];

  # ============================================================================
  # Inbound SSH trust (HM owns ~/.ssh/authorized_keys from here on)
  # ============================================================================
  inspr.ssh.authorized = {
    enable = true;
    trust = config._inspr.trustPresets.personalHosts;
  };

  # ============================================================================
  # INSPR — Agent-exception secrets materialization
  # ============================================================================
  # See modules/shared/agent-secrets.nix for the full architecture.
  # Materializes encrypted secrets in nixcfg-secrets agents/host/<this-host>/ to
  # /Users/mba/.inspr/secrets/agents/<NAME>.env at HM activation (INSPR-164 canonical).
  inspr.secrets.agents.enable = true;
  nixcfg.homePqAgeIdentity.enable = true; # OPS-905: hybrid age identity next to the SSH key

  # ============================================================================
  # INSPR — Git identity (personal only)
  # ============================================================================
  # See modules/shared/git-identity.nix for the full architecture.
  # Default = Markus Barta <markus@barta.com>. Former-work overrides are retired.
  inspr.git-identity.enable = true;
  # Public fleet endpoints and checkout paths; renders ~/.config/inspr/fleet.conf
  # (NIX-607: the inspr CLI has no built-in workspace defaults since INSPR-548).
  inspr.cli.enable = true;

  # ============================================================================
  # INSPR-170 — atelier Strategy B: per-host user SSH keys for fleet-wide
  # federated git push/pull. The personal key was registered on the
  # markus-barta GitHub account; all former-work routing is retired.
  # ============================================================================
  # NIX-216: disabled 2026-07-03 — m5-personal-userkey retired (minted on
  # former work hardware; mbp2607 took over SSH pushes). Disabling also drops
  # the module's HTTPS→alias insteadOf rewrite, which would otherwise route
  # repos onto the dead key. The alias→HTTPS rewrite below (programs.git)
  # keeps existing git-personal remotes working via GH_TOKEN.
  inspr.git.atelier.personal.enable = false;

  # ============================================================================
  # UZUMAKI MODULE - Fish functions, theming, monitoring
  # ============================================================================
  uzumaki = {
    enable = true;
    role = "workstation";
    fish.editor = "nano"; # Options: nano, vim, code, etc.
    stasysmo.enable = true; # System metrics in Starship prompt
    # NIX-603: this Mac's Nix GC agents run under ci (home-ci.nix), the account
    # that owns the console session. mba has no graphical session, so user
    # launchd agents installed here would never load.
  };

  # ============================================================================
  # THEME - Must match actual hostname
  # ============================================================================
  # Also add entry to: modules/uzumaki/theme/theme-palettes.nix
  theme.hostname = "mbp2606";

  # ============================================================================
  # USER SETTINGS
  # ============================================================================
  home.username = "mba";
  home.homeDirectory = "/Users/mba";

  home.stateVersion = "24.11";
  services.aeonRemoteGuard = {
    enable = true;
    browserMax = 2; # OPS-409: two browsers share the existing two-new-unit cap.
    aitNewMax = 6; # OPS-599: Desk 7e63f179 confirmed (use mbp2606 fully); admit up to 6 new AIT units.
    opsNewMax = 3; # OPS-1025: upper limit of the ops lane; the coordinator lowers it by budget file. Shared ceiling and memory guard unchanged.
    unitsNewMax = 6; # OPS-599: Desk 7e63f179 confirmed (use mbp2606 fully); raise the shared new-unit ceiling to 6.
    unitsTotal = 7; # OPS-599: Desk 7e63f179 confirmed (use mbp2606 fully); = unitsNewMax + 1 finishing slot.
  };
  home.enableNixpkgsReleaseCheck = false;
  programs.home-manager.enable = true;

  # ============================================================================
  # Fish Shell Configuration
  # ============================================================================
  programs.fish = {
    enable = true;

    shellInit = ''
      # Environment variables
      set -gx TERM xterm-256color
      set -gx EDITOR nano

      # zoxide integration
      set -gx ZOXIDE_CMD z

      # Add Nix profile completions
      if test -d ~/.nix-profile/share/fish/vendor_completions.d
        set -p fish_complete_path ~/.nix-profile/share/fish/vendor_completions.d
      end
    '';

    loginShellInit = ''
      # Ensure Nix paths are prioritized
      fish_add_path --prepend --move ~/.nix-profile/bin
      fish_add_path --prepend --move /nix/var/nix/profiles/default/bin
      # Homebrew (Apple Silicon) before system /usr/bin — brew-doctor compliance
      fish_add_path --prepend --move /opt/homebrew/bin
    '';

    interactiveShellInit = ''
      # Custom greeting
      function fish_greeting
          set_color cyan
          echo -n "Welcome to fish, the friendly interactive shell "
          set_color green
          echo -n (whoami)"@"(hostname -s)
          set_color yellow
          echo -n " · "(date "+%Y-%m-%d %H:%M")
          set_color normal
      end

      # Initialize zoxide
      zoxide init fish | source
    '';

    # Additional functions (pingt, sourcefish, etc. from uzumaki)
    functions = {
      # Custom cd using zoxide
      cd = ''
        if set -q ZOXIDE_CMD
            z $argv
        else
            builtin cd $argv
        end
      '';

      # Sudo with !! support
      sudo = {
        description = "Sudo with !! support";
        body = ''
          if test "$argv" = "!!"
              eval command sudo $history[1]
          else
              command sudo $argv
          end
        '';
      };

      # Homebrew maintenance (macOS-specific)
      brewall = ''
        brew update
        brew upgrade
        brew cleanup
        brew doctor
      '';
    };

    # macOS-specific aliases
    shellAliases = {
      mc = "env LANG=en_US.UTF-8 mc";
      # Force macOS native ping (inetutils has bugs on Darwin)
      ping = "/sbin/ping";
      traceroute = "/usr/sbin/traceroute";
      netstat = "/usr/sbin/netstat";
      # OPS-1036: run the nixcfg recipe from any folder (just runs it inside nixcfg)
      update-ai-clis = "just --justfile ~/Code/nixcfg/justfile update-ai-clis";
    };

    # macOS-specific abbreviations
    shellAbbrs = {
      flushdns = "sudo killall -HUP mDNSResponder && echo macOS DNS Cache Reset";
    };
  };

  # ============================================================================
  # Starship Prompt (config generated by theme-hm.nix)
  # ============================================================================
  programs.starship = {
    enable = true;
    enableFishIntegration = true;
    enableBashIntegration = true;
  };

  # ============================================================================
  # Terminal: Ghostty (Homebrew-installed, Nix-config-managed since 2026-05-10).
  # WezTerm was purged 2026-05-05; Ghostty config is the SSOT in macos-common.nix.
  # Edit `ghosttyConfig` there + `just safe-switch` to apply across all macOS hosts.
  # ============================================================================
  home.file."Library/Application Support/com.mitchellh.ghostty/config".text =
    macosCommon.ghosttyConfig;
  # Sanity check: warn at activation if Ghostty.app is missing OR doubled.
  home.activation.checkGhosttyInstall = macosCommon.ghosttyCheckActivation;
  # NIX-103: warn if macOS DirectoryService login shell doesn't match HM's fish.
  home.activation.checkLoginShell = macosCommon.loginShellCheckActivation "${config.home.homeDirectory}/.nix-profile/bin/fish";

  # macOS `defaults` (SSOT: macos-common.nix). Stops Finder writing .DS_Store to
  # network shares + USB drives — see the comment there for why.
  targets.darwin.defaults = macosCommon.darwinDefaults;

  # Compose v2 is packaged as `docker-compose`, while Docker CLI discovers
  # subcommands through ~/.docker/cli-plugins/docker-compose.
  home.file.".docker/cli-plugins/docker-compose".source = "${pkgs.docker-compose}/bin/docker-compose";

  # ============================================================================
  # Brewfile — declarative cask manifest (NIX-107 Path A; apply with `just bundle`)
  # M5 extras inventoried 2026-05-10; trim/add as your toolkit evolves.
  # ============================================================================
  home.file.".config/homebrew/Brewfile".text = macosCommon.mkBrewfile {
    extraTaps = [ "ddev/ddev" ];
    extraBrews = [
      "ansible"
      "cocoapods"
      "ddev/ddev/ddev"
      "openjdk@17"
      "python-setuptools"
      # NB: `gh` formerly here; now provided by Nix commonPackages (no double-install).
    ];
    extraCasks = [
      "android-studio"
      # Menu-bar calendar. Hand-installed 2026-05-28, undeclared until NIX-216
      # found it as the host's only untracked cask — which made it the one app
      # `bundle-cleanup` would have silently uninstalled from either account.
      "calendr"
      "crystalfetch" # Win11 ARM ISO builder (UUP dump) — feeds the UTM VM below (NIX-209/OPS-3)
      "github" # GitHub Desktop
      "raycast"
      "tailscale-app" # M5 uses GUI; other hosts use CLI/system Tailscale
      "utm" # Windows VM for OPUS Config Tool + EnOcean USB-dongle passthrough (NIX-209/OPS-3)
      "zed"
    ];
  };

  # ============================================================================
  # Git Configuration
  # ============================================================================
  # Identity is managed by modules/shared/git-identity.nix (see above).
  # This block owns host-specific bits only: ignores + credential helpers.
  programs.git = {
    ignores = [
      "*~"
      ".DS_Store"
    ];

    # OPS-1146: large files of the Unreal project (SPELD-579); installs git-lfs and its filter
    lfs.enable = true;

    settings.credential = {
      # Generic fallback (osxkeychain stores user/password for any HTTPS host)
      helper = "osxkeychain";
      # Per-host: GitHub goes through `gh` so the materialized GH_TOKEN
      # (and any keychain-stored gh auth) is the source of truth for
      # github.com and gist.github.com pushes.
      "https://github.com".helper = "!gh auth git-credential";
      "https://gist.github.com".helper = "!gh auth git-credential";
    };

    # NIX-216 prep (2026-07-03): m5-personal-userkey retired from GitHub —
    # it was minted on former work hardware (INSPR-170 carry-forward) and
    # mbp2607 took over SSH pushes. Rewrite all git-personal alias remotes
    # to HTTPS so this host keeps fetch+push (via GH_TOKEN helper above)
    # for its remaining life, without touching 31 repos' remote URLs.
    settings.url."https://github.com/markus-barta/".insteadOf = [
      "git@git-personal:markus-barta/"
      "git-personal:markus-barta/"
    ];
  };

  # ============================================================================
  # Zsh (System Shell Fallback)
  # ============================================================================
  programs.zsh = {
    enable = true;
    dotDir = "${config.xdg.configHome}/zsh"; # XDG-compliant (keeps home directory clean)
    initContent = ''
      export PATH="$HOME/.nix-profile/bin:/nix/var/nix/profiles/default/bin:$PATH"
    '';
  };

  # ============================================================================
  # Direnv (Project Environment Loading)
  # ============================================================================
  programs.direnv = {
    enable = true;
    nix-direnv.enable = true;
  };

  # ============================================================================
  # Packages
  # ============================================================================
  # Refactored 2026-05-05 (NIX-104): use `macosCommon.commonPackages` as the
  # base — single source of truth for the default macOS dev toolkit. Anything
  # added to commonPackages auto-reaches mbp0. Per-host extras
  # listed below; if you add something
  # that ALL macOS hosts should have, prefer adding it to commonPackages
  # in modules/uzumaki/macos-common.nix instead.
  home.packages = macosCommon.commonPackages ++ [
    # System Tools (per-arch — can't live in commonPackages because agenix
    # pkg comes from `inputs`, not `pkgs`)
    inputs.agenix.packages.aarch64-darwin.default

    # INSPR CLI — agent-ready operating layer for builders (INSPR-196).
    # Run `inspr --help` for sub-commands (check / heal / onboard) and
    # `inspr --vision` for the mission. Replaces inspr-doctor.sh (which
    # remains as a deprecation shim until 2026-05-30).
    inputs.inspr-modules.packages.aarch64-darwin.inspr

    # Per-host extras (NOT in commonPackages)
    pkgs.docker-client # Docker CLI only; engine is provided by Colima on macOS
    pkgs.docker-compose # Compose v2 standalone binary; linked above as Docker CLI plugin
    pkgs.colima # Lightweight Docker engine VM for macOS, no Docker Desktop
    pkgs.lima # Colima's VM substrate; useful for limactl diagnostics
    pkgs.git-lfs-transfer # OPS-1146: large files over ssh into a bare repository on this Mac
    # (speedtest-go promoted to commonPackages 2026-05-12)
  ];

  # Enable fontconfig
  fonts.fontconfig.enable = true;

  # Install Hack Nerd Font for macOS
  home.activation.installMacOSFonts = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
    echo "Installing Hack Nerd Font for macOS..."
    mkdir -p "$HOME/Library/Fonts"

    FONT_PATH="${pkgs.nerd-fonts.hack}/share/fonts/truetype/NerdFonts/Hack"

    if [ -d "$FONT_PATH" ]; then
      for font in "$FONT_PATH"/*.ttf; do
        if [ -f "$font" ]; then
          font_name=$(basename "$font")
          target="$HOME/Library/Fonts/$font_name"
          if [ -L "$target" ]; then rm "$target"; fi
          if [ ! -e "$target" ]; then
            ln -sf "$font" "$target"
            echo "  Linked: $font_name"
          fi
        fi
      done
      echo "✅ Hack Nerd Font installed for macOS"
    fi
  '';

  # Link macOS GUI Applications. List currently empty after the WezTerm purge
  # (2026-05-05 — Ghostty replaces WezTerm; Ghostty installed via Homebrew, not
  # Nix). One-shot cleanup also removes the lingering pre-purge alias.
  home.activation.linkMacOSApps = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
    echo "Linking macOS GUI applications..."
    mkdir -p "$HOME/Applications"

    apps=()

    for app in "''${apps[@]}"; do
      source="$HOME/Applications/Home Manager Apps/$app"
      target="$HOME/Applications/$app"
      if [ -e "$source" ]; then
        if [ -L "$target" ] || [ -e "$target" ]; then rm -rf "$target"; fi
        ln -sf "$source" "$target"
        echo "  Linked $app"
      fi
    done

    # One-shot cleanup of pre-2026-05-05 WezTerm alias. Drop in a few weeks.
    if [ -e "$HOME/Applications/WezTerm.app" ] || [ -L "$HOME/Applications/WezTerm.app" ]; then
      echo "  Removing lingering WezTerm.app (post-2026-05-05 cleanup)"
      rm -rf "$HOME/Applications/WezTerm.app"
    fi

    echo "✅ macOS GUI applications linked"
  '';

  # ============================================================================
  # Nano Configuration
  # ============================================================================
  home.file.".nanorc".text = ''
    include ${pkgs.nano}/share/nano/*.nanorc
    set autoindent
    set tabstospaces
    set tabsize 2
    set linenumbers
    set mouse
    set constantshow
  '';

  # ============================================================================
  # Scripts Directory (Optional)
  # ============================================================================
  # Uncomment to link custom scripts from ./scripts/host-user/
  # home.file."Scripts" = {
  #   source = ./scripts/host-user;
  #   recursive = true;
  # };

  # ============================================================================
  # Additional Settings
  # ============================================================================
  xdg.enable = true;

  home.sessionVariables = {
    EDITOR = "nano";
  }
  # NIX-288: PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH → Chromium cask binary, so
  # agents get a stable declarative browser path for headless Playwright QA.
  // macosCommon.playwrightSessionVars;
}
