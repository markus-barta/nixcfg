# ╔══════════════════════════════════════════════════════════════════════════════╗
# ║                   mbp2607 — MacBook Pro (Markus, commissioned 2026-07)       ║
# ╚══════════════════════════════════════════════════════════════════════════════╝
#
# First host on the YYMM naming scheme (PPM KB: NIX/guideline/host-naming-scheme)
# and first with user `markus` (mba retired for new hosts). Commissioning: NIX-215.
#
# FRESH START by design: no key material or config carried over from mbp0.
# Secret-dependent modules below are gated OFF until the host's SSH keys exist
# and are registered as agenix recipients (NIX-215 checklist) — flip them on
# in a follow-up commit once `just rekey` ran with the mbp2607 recipient.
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
  # NIX-514: the one pinned Cursor CLI (pkgs/cursor-agent, bumped by
  # `just update-ai-clis`). Guard shims, agentd and Pi's CURSOR_AGENT_PATH
  # (modules/uzumaki/ai-clis-npm.nix) all run this store path.
  cursorAgent = lib.getExe pkgs.cursor-agent;
  # NIX-522: the `agent` name execs the package's own bin/agent, so the vendor
  # launcher reports CURSOR_INVOKED_AS=agent instead of cursor-agent.
  cursorAgentAlias = "${pkgs.cursor-agent}/bin/agent";
  codexCommand =
    name: pkgs.writers.writePython3Bin name { } (builtins.readFile ./files/codex-accounts.py);
in
{
  # ============================================================================
  # Module Imports
  # ============================================================================
  imports = [
    ./pi-local.nix
    ./omw2kg.nix # OPS-855: `omw2kg` acknowledges the Kinderzimmer-groß call button
    ./mbp2606-trash-purge.nix # OPS-489: weekly purge of mbp2606's /Users/mba/.Trash (> 3 days, Sun 04:30)
    ./night-levels.nix # OPS-595: OPS-300 policy loop as a launchd agent (KeepAlive) + stale alert
    ./hausnetz-cd.nix # OPS-705: disabled two-minute hausnetz CD orchestrator
    ./workshop-answers.nix # SPELD-610: brings the workshop's level builder ideas from a short Codex run
    ../../modules/ci-vm # OPS-669: on-demand, memory-capped Linux runner for private CI
    ./yue2-comfyui # NIX-518: `yue2` command + stack tooling (runtime stays in ~/Code/yue2-comfyui)
    ../../modules/uzumaki/home-manager.nix
    ../../modules/uzumaki/aeon-mcp.nix # OPS-794: personal MCP registration on mbp2607 only
    ../../modules/shared/ssh-fleet.nix # Declarative SSH config for fleet hosts (LAN → Tailscale fallback, nicknames)
    # markus-defaults bundles the INSPR public modules + Markus's values
    # (identities, contexts, instances, encrypted-secrets root)
    ../../modules/shared/markus-defaults.nix
  ];

  # ============================================================================
  # INSPR — secret-dependent modules (GATED — see header; NIX-215)
  # ============================================================================
  # Enabled 2026-07-03 (NIX-215): markus@mbp2607 user key in the markus
  # aggregate + host key on agents/shared/* — rekeyed in c1c34ef3.
  inspr.secrets.agents.enable = true;
  nixcfg.homePqAgeIdentity.enable = true; # OPS-905: hybrid age identity next to the SSH key
  # OPS-754: Cowork regular file + existing Codex homes; pi/grok agreements.
  inspr.doctrineCopies.enable = true;
  # OPS-794: admin, agentone and markus Codex homes are worker homes and stay out.
  inspr.aeonMcp.enable = true;
  # OPS-737 / AEON-2624: this is an operator Mac; a customer-labelled aeon MCP
  # launch needs its own OS identity. Marker only (owner decision 2026-11-30);
  # inspr.aeonOperatorMac would add the kernel inventory and imports as well.
  home.file.".config/aeon/operator-macs" = lib.mkIf (!config.inspr.aeonOperatorMac.enable) {
    text = "";
  };
  # OPS-231 / NIX-584: ppm routing is Aeon. `paimos` is the Aeon client.
  inspr.cli.fleet.paimosUrl = lib.mkForce "https://aeon.barta.cm";

  uzumaki.aeon = {
    # NIX-583: dedicated Cursor/Codex enrollment and one-run estimates approved.
    # Account allowance windows remain person-managed in Aeon.
    agentd = {
      # Markus, 2026-09-29: agentd on mbp2607 moves to the Homebrew tap path
      # (`brew install inspr-at/tap/aeon-agentd` + `aeon-agentd pair`, AEON-339);
      # the aeon CLI stays in Nix. Brew's service (cm.aeon.agentd) refuses to
      # install while at.inspr.aeon-agentd is loaded, so the Nix daemon is off.
      # The settings below stay for a fallback to the Nix-managed daemon.
      enable = false;
      daemonId = "aeon-6f4608dd-775c-4184-83a7-e2cc448bfd62";
      workspace = "${config.home.homeDirectory}/Code";
      agentKeyFile = "${config.home.homeDirectory}/Library/Application Support/aeon/agentd/agent.key";
      accountsFile = "${config.home.homeDirectory}/Library/Application Support/aeon/agentd/accounts.json";
      cursorPath = cursorAgent;
      codexPath = lib.getExe pkgs.codex;
      # Markus approved one short test per account; windows are enrolled externally.
      estimates.requests = 1;
      # NIX-589: paired mode is not used here (the brew path pairs instead).
      paired.enable = false;
    };
    cli = {
      enable = true;
      # NIX-584: Aeon owns `paimos` (paimosAlias defaults true).
      instanceKeys.ppm = "workstation-agents";
    };
    consumerKeys = {
      enable = true;
      names = [ "workstation-agents" ];
    };
  };
  # Public fleet endpoints only; renders ~/.config/inspr/fleet.conf.
  inspr.cli.enable = true;
  # OPS-752 / OPS-705 point 4: LEAD go 2026-11-27, host-inert pins only.
  # Effective after the reviewed merge + switch; first three live runs attended.
  # OPS-1184: off. Releases come with hausnetz-version on hsb0; two ways at once would get in each other's way.
  inspr.hausnetzCdOrchestrator.enable = false;
  inspr.hausnetzCdOrchestrator.mode = "live";
  inspr.hausnetzCdOrchestrator.acceptanceCommand = [
    "${config.inspr.hausnetzCdOrchestrator.acceptancePackage}/bin/hausnetz-cd-acceptance"
    "{trusted_rev}"
    "{url}"
    "{version}"
    "{caps_sha256}"
  ];
  inspr.hausnetzCdOrchestrator.acceptanceUrl = "http://hausnetz.lan/";
  inspr.hausnetzCdOrchestrator.releaseTicket = "HNET-570";
  inspr.hausnetzCdOrchestrator.alarmTicket = "OPS-705";
  # mbp2607-personal-userkey minted 2026-07-03, registered on markus-barta
  # GitHub account; privkey in nixcfg-secrets agents/host/mbp2607/.
  inspr.git.atelier.personal.enable = true;

  # Git identity is pure config (no secret material) — safe from day 1.
  inspr.git-identity.enable = true;

  # ============================================================================
  # UZUMAKI MODULE - Fish functions, theming, monitoring
  # ============================================================================
  uzumaki = {
    enable = true;
    role = "workstation";
    codex.exitAlias.enable = false; # NIX-605: explicit off; the option defaults to isDarwin
    fish.editor = "nano"; # Options: nano, vim, code, etc.
    stasysmo.enable = true; # System metrics in Starship prompt
    # NIX-603: nothing ever collected this Mac's store (362 GB, 85% dead on
    # 2026-10-01). One user per Mac only: the store is shared by all accounts.
    nixGc.enable = true;
    freeSpace.enable = true; # OPS-284: csb0 reports a full disk
    # NIX-578: native headless Chrome is supported outside Codex. Keep Codex's
    # refusal and the strict opt-in tools; preserve the NIX-288 export below.
    agentBrowserGuard = {
      enable = true;
      agentdCodex.enable = true; # OPS-778: separate store-pinned Codex for agentd.
      # Chromium PWA shims launch the real Chrome binary from a second location.
      extraDenyPaths = [ "${config.home.homeDirectory}/Applications/Chromium Apps.localized" ];
      # Same-name launchers placed ahead of ~/.npm-global/bin and
      # /opt/homebrew/bin, so today's callers — bare `claude`, the `cla`/`clar`
      # aliases, `grok` from either resolution, `cursor-agent`/`agent` — pick
      # them up without being renamed. Each execs the absolute vendor path, so
      # CLI self-updates still apply. Coverage is fish plus zsh (via .zshenv,
      # which even `zsh -c` reads); bash and sh scripts are NOT covered by PATH.
      #
      # Default launchers preserve the native browser environment. Strict
      # Seatbelt remains explicit (`claude-guarded`), never a default.
      shadowedPrograms = { };
      nativePrograms = {
        claude = "${config.home.homeDirectory}/.npm-global/bin/claude";
        grok = "${config.home.homeDirectory}/.npm-global/bin/grok";
        pi = "${config.home.homeDirectory}/.npm-global/bin/pi";
        # Cursor: `cursor-agent` and `agent` are the same pinned vendor binary
        # (NIX-514 store package, so no self-update applies here); both keep
        # their own sandbox, auth and owned lifecycle without browser hints
        # or preload injection. Composer and Grok share this harness.
        cursor-agent = cursorAgent;
        agent = cursorAgentAlias;
      };
      # Codex cannot inherit a guard from native controllers anymore. Apply
      # hints/preload at its own entry points, without nesting Seatbelt.
      envOnlyPrograms = {
        codex = "${config.home.homeDirectory}/.npm-global/bin/codex";
        codex-agentone = "${config.home.homeDirectory}/.local/share/inspr/codex/bin/codex-agentone";
        codex-admin = "${config.home.homeDirectory}/.local/share/inspr/codex/bin/codex-admin";
        codex-markus = "${config.home.homeDirectory}/.local/share/inspr/codex/bin/codex-markus";
      };
      # Explicit target for the operator-owned imperative shims that call an
      # absolute path (the named Codex launchers' Claude equivalents, and any
      # migration snippet in the checklist).
      guardedPrograms = {
        claude-guarded = "${config.home.homeDirectory}/.npm-global/bin/claude";
      };
    };
  };

  # ============================================================================
  # THEME - Must match actual hostname
  # ============================================================================
  # Palette entry lives in: modules/uzumaki/theme/theme-palettes.nix
  # (teal — greenish per Markus's pick, deliberately distinct from hsb1's
  # green and mbp0's lightGray so hosts stay visually unmistakable.)
  theme.hostname = "mbp2607";

  # ============================================================================
  # USER SETTINGS
  # ============================================================================
  home.username = "markus";
  home.homeDirectory = "/Users/markus";

  home.stateVersion = "24.11";
  home.enableNixpkgsReleaseCheck = false;
  programs.home-manager.enable = true;

  services.ciVm = {
    enable = true;
    hostName = "mbp2607";
    repositories.hausnetz.repository = "inspr-at/hausnetz";
    # OPS-1025: takes browser-heavy hausnetz jobs too, together with mbp2606
    # (2026-12-22, replaces the rule of 2026-12-10). One job at a time.
    repositories.hausnetz.labels = [
      "mbp2607"
      "hausnetz"
      "kvm"
      "hausnetz-browser"
    ];
    # OPS-911: per-call installation tokens from the inspr-at App
    # inspr-mbp2607-ci-dispatcher (hausnetz only: actions rw, administration r,
    # issues rw). Key: agents/host/mbp2607/CI_DISPATCHER_APP_KEY.age.
    githubApp = {
      enable = true;
      appId = 6182731;
      installationId = 192045690;
    };
  };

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

    loginShellInit = lib.concatMapStringsSep "\n" (
      path: "fish_add_path --prepend --move ${lib.escapeShellArg path}"
    ) (lib.reverseList (macosCommon.loginPath config.home.homeDirectory));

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
  # Terminal: Ghostty (Homebrew-installed, Nix-config-managed).
  # Config SSOT is `ghosttyConfig` in macos-common.nix — shared across hosts.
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

  # ============================================================================
  # Brewfile — declarative cask manifest (apply with `just bundle`)
  # ============================================================================
  # Fresh start: minimal on purpose — pull casks over from mbp0 only when
  # actually missed (its list: android-studio, crystalfetch, github, raycast,
  # utm, zed). Browser cask: add here once chosen (NIX-215 log).
  home.file.".config/homebrew/Brewfile".text = macosCommon.mkBrewfile {
    # Trust is DECLARED here, never granted with a one-off `brew trust`: brew 6
    # gates loading of non-official taps behind trust, and `just bundle-cleanup`
    # resets the trust store to whatever this Brewfile says — so a manual grant
    # is silently revoked and the next `just bundle` can no longer load the tap.
    # Narrow on purpose (named items, not `trusted: true`). See mkBrewfile.
    extraTaps = [
      {
        name = "darrylmorley/whatcable"; # whatcable's tap
        trusted.casks = [ "whatcable" ];
      }
      {
        name = "steipete/tap"; # codexbar + birdclaw's tap (tapped != trusted)
        trusted.casks = [ "codexbar" ];
        trusted.formulae = [ "birdclaw" ];
      }
      {
        name = "openclaw/tap"; # gogcli's tap (agent-facing YouTube/Google CLI)
        trusted.formulae = [ "gogcli" ];
      }
    ];
    extraBrews = [
      "steipete/tap/birdclaw" # local-first X workspace (CLI/web/read-only MCP) — agent-facing X access for Codex+Claude (2026-08-06); formula ships its own Node 26.x dep, hence brew not ai-clis-npm
      "openclaw/tap/gogcli" # agent-facing Google/YouTube CLI (OAuth) — parallel to birdclaw for X (2026-09-25); formula ships its own deps
    ];
    extraCasks = [
      "bettertouchtool" # trackpad/gestures — settings + license migrated from mbp0 (NIX-215); config stays BTT-managed, not Nix
      "cmux" # was hand-installed pre-Brewfile; adopted into the manifest so bundle-cleanup keeps it
      "steipete/tap/codexbar" # menu-bar Codex/Claude status app; fully-qualified — tap ships codexbar as BOTH formula and cask, bare name triggers "Treating codexbar as a cask" ambiguity warning
      "crystalfetch" # from mbp0's list (pulled on demand 2026-07-04, NIX-215)
      "github" # GitHub Desktop — from mbp0's list (2026-07-04)
      "helium-browser" # daily-driver browser; profile rsynced from mbp0 2026-07-03 (NIX-215) — hand-installed there, cask-managed here
      "orcaslicer" # slicer for 3D prints (kig beamer mount, OPS-978); hand-installed 2026-12-07, adopted so bundle-cleanup keeps it
      "raycast" # launcher — from mbp0's list (2026-07-04)
      "tailscale-app" # GUI variant (standalone, not App Store) — fleet convention for Markus's portables
      "utm" # VMs — from mbp0's list (2026-07-04)
      "whatcable" # cable identifier tool (darrylmorley/whatcable tap)
      "zed" # editor — from mbp0's list (2026-07-04)
    ];
  };

  # ============================================================================
  # bird (X CLI) — cookie transport for birdclaw agent X access (2026-08-06)
  # ============================================================================
  # Cookies read live from stock Chrome profile "Profile 2" (the x.com login);
  # Helium (daily driver) is unreadable — sweet-cookie hardcodes Chrome's
  # keychain service name. Keychain ACL pre-authorized once via
  # `security find-generic-password -w -s "Chrome Safe Storage" >/dev/null`.
  home.file.".config/bird/config.json5".text = ''
    {
      cookieSource: "chrome",
      chromeProfile: "Profile 2",
    }
  '';

  # ============================================================================
  # gogcli (YouTube/Google CLI) — one-time OAuth setup for agent access (2026-09-25)
  # ============================================================================
  # The `gog` CLI from openclaw/tap/gogcli provides YouTube playlist access
  # for all local agents (Codex, Claude, Pi, Einstein, Grok), parallel to how
  # bird provides X access. After `just bundle` installs the formula, OAuth
  # tokens are stored in the macOS keychain (never committed to nix).
  #
  # Account: markus.barta@gmail.com (YouTube playlists / gog OAuth)
  #
  # One-time setup (operator-owned):
  #   1. Obtain Google OAuth desktop-client JSON from Google Cloud Console
  #      (store securely, e.g. 1Password; never commit to this repo).
  #   2. Publish OAuth app to Production (NOT Testing) in GCP Console to avoid
  #      7-day refresh token expiry. Testing mode expires grants every 7 days.
  #   3. gog auth credentials set <path-to-desktop-client.json>
  #   4. gog auth add markus.barta@gmail.com --services youtube
  #      (opens browser for OAuth consent; token saved to keychain)
  #
  # Agent usage (read-only default):
  #   gog --readonly --json youtube playlists list
  #
  # No declarative config drop-in: auth lives in the keychain, not ~/.config.

  # ============================================================================
  # CodexBar — Grok Bot weekly usage provider plugin (2026-08-28, OPS)
  # ============================================================================
  # Grok Bot's "Weekly usage" meter is NOT served by xAI: the app is a rebranded
  # Cursor client, so the number comes from Cursor's dashboard API and is keyed
  # to the cursor.com browser session. CodexBar's built-in `grok` provider talks
  # to xAI billing instead and therefore reports no percentage at all; its
  # `cursor` provider does fetch this window, but only as a dropdown row that
  # cannot be pinned to the menu bar. This plugin promotes that one window to a
  # first-class provider so it can drive a menu-bar item.
  #
  # CodexBar mandates this path (it is the only plugins directory it scans) even
  # though it lives under Caches. Plugins requesting network + cookie access must
  # be approved once by hand in Settings > Provider Plugins; the approval is
  # recorded in "Application Support/CodexBar/plugin-approvals.json" and is NOT
  # managed here.
  home.file."Library/Caches/CodexBar/plugins/grokbot.js".source = ./files/codexbar-grokbot.js;

  # CodexBar does not run the file above. On approval it takes a private COPY
  # into ~/.config/codexbar/providers/<codexbar-hash>-hm_codexbargrokbot.js and
  # keeps executing that copy forever — a later `switch` updates the drop-in
  # while the running plugin stays frozen, and the only documented way to
  # re-import is clicking "Refresh" in Settings > Provider Plugins. That makes
  # every plugin edit a manual step, which defeats managing it declaratively.
  #
  # So: after each switch, push the current source into whatever approved copy
  # exists. The filename prefix is assigned by CodexBar, so match it by glob
  # rather than hardcoding a hash that is not ours to predict. Copy (not
  # symlink) because CodexBar rewrites the file mode and expects a real file.
  #
  # Deliberately does nothing when no approved copy exists: approval is a
  # security gate (network + cookie access) and is the operator's to give.
  home.activation.codexbarGrokbotPlugin = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
    src="${./files/codexbar-grokbot.js}"
    providers="$HOME/.config/codexbar/providers"

    if [ ! -d "$providers" ]; then
      echo "codexbar: no providers dir — approve the Grok Bot plugin once in Settings > Provider Plugins"
    else
      found=0
      for approved in "$providers"/*hm_codexbargrokbot.js; do
        [ -e "$approved" ] || continue
        found=1
        if ${pkgs.diffutils}/bin/cmp -s "$src" "$approved"; then
          echo "codexbar: Grok Bot plugin already current"
        else
          chmod u+w "$approved"
          cat "$src" >"$approved"
          chmod 444 "$approved"
          echo "codexbar: refreshed approved Grok Bot plugin ($(basename "$approved"))"
          echo "codexbar: restart CodexBar to pick it up"
        fi
      done
      if [ "$found" = 0 ]; then
        echo "codexbar: Grok Bot plugin not approved yet — approve it once in Settings > Provider Plugins"
      fi
    fi
  '';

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
      # Per-host: GitHub goes through `gh` (token via `gh auth login` until
      # the atelier userkey lands — see gated modules above).
      "https://github.com".helper = "!gh auth git-credential";
      "https://gist.github.com".helper = "!gh auth git-credential";
    };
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
  # `macosCommon.commonPackages` is the single source of truth for the default
  # macOS dev toolkit. Per-host extras below — keep this list lean; if ALL
  # macOS hosts need it, add to commonPackages in macos-common.nix instead.
  home.packages = macosCommon.commonPackages ++ [
    (codexCommand "codex-accounts")
    (codexCommand "codex-pick")

    # OPS-796: agentd's Grok harness; the guard gates keep the npm grok.
    pkgs.grok-native-agentd

    # System Tools (per-arch — agenix pkg comes from `inputs`, not `pkgs`)
    inputs.agenix.packages.aarch64-darwin.default

    # INSPR CLI — agent-ready operating layer (check / heal / onboard)
    inputs.inspr-modules.packages.aarch64-darwin.inspr

    # Media / hardware CLI — adopted from stray brew formulae (drift found
    # 2026-07-19; brew copies removed via `just bundle-cleanup` after switch)
    pkgs.f3 # Fight Flash Fraud — flash-drive capacity tester
    pkgs.ffmpeg # transcoding CLI (brew install pulled 14 dep formulae; Nix build is self-contained)

    # Container stack — ported from mbp0 (2026-07-20; local containers now
    # needed for Janus Docker smoke). Colima owns the VM at host level;
    # devenv/direnv do not manage the daemon. OPS-665 (Markus 2026-11-24): no
    # start at login any more (the NIX-469 launch agent is gone), so a reboot
    # leaves the VM off. Start it on demand with `colima start` and stop it
    # after with `colima stop`; the saved default profile keeps cpu 4,
    # memory 8 GiB, vz and virtiofs.
    pkgs.docker-client # Docker CLI only; engine provided by Colima on macOS
    pkgs.docker-compose # Compose v2 standalone binary; linked as Docker CLI plugin
    pkgs.colima # Lightweight Docker engine VM for macOS, no Docker Desktop
    pkgs.lima # Colima's VM substrate; useful for limactl diagnostics

    pkgs.cacert # OPS-424: root certificates for NIX_SSL_CERT_FILE below
  ];

  # Enable fontconfig
  fonts.fontconfig.enable = true;

  # OPS-305: left out of Time Machine, like the runner VMs on mbp2606 (OPS-303): package caches,
  # agent worktrees and Codex's own state (Markus, 2026-10-11) change all day. The commits of a
  # worktree are in its main checkout, which stays in the backup; changes not yet committed in a
  # worktree are not saved. ~/.aeon stays in the backup.
  # OPS-539 (Markus, 2026-12-26: no temporary agent data in the backup): also container VMs, local AI
  # models with their session cache (MTPLX) and runtime (LM Studio), which can be loaded again, chats
  # of review runs, and Codex's search databases and caches. The Codex
  # sessions of the account folders stay in the backup. A mark is lost when its folder or file is made
  # new; each switch sets it again.
  home.activation.timeMachineExclusions = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
    for dir in ${
      lib.escapeShellArgs (
        map (dir: "${config.home.homeDirectory}/${dir}") [
          ".codex"
          ".config/colima"
          ".config/cursor/chats"
          ".grok/sessions"
          ".lmstudio/extensions"
          ".local/share/inspr/codex/admin/cache"
          ".local/share/inspr/codex/admin/thread_history_1.sqlite"
          ".local/share/inspr/codex/agentone/cache"
          ".local/share/inspr/codex/agentone/thread_history_1.sqlite"
          ".local/share/inspr/codex/markus/cache"
          ".local/share/inspr/codex/markus/thread_history_1.sqlite"
          ".mtplx/models"
          ".mtplx/session-bank"
          ".npm"
          "Code/.worktrees"
          "Code/aeon-worktrees"
          "Code/nixcfg-worktrees"
          "Code/yue2-comfyui/ComfyUI/models"
          "go"
        ]
      )
    }; do
      [ -e "$dir" ] || continue
      run /usr/bin/tmutil addexclusion "$dir" \
        || echo "time-machine: could not leave out $dir (continuing)"
    done
  '';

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
  # Additional Settings
  # ============================================================================
  xdg.enable = true;

  home.sessionVariables = {
    EDITOR = "nano";
    # OPS-424: without this, git, wget, nix and python3 from Nix use the bundle of the default
    # profile, an old one that still trusts the withdrawn emSign roots (G3, C1, C3). The profile
    # path instead of a store path, so that long-running shells follow an update and never point to
    # a collected file. Launchd agents and the Nix daemon do not read this.
    NIX_SSL_CERT_FILE = "${config.home.profileDirectory}/etc/ssl/certs/ca-bundle.crt";
  }
  # NIX-288: PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH → Chromium cask binary, so
  # agents get a stable declarative browser path for headless Playwright QA.
  // macosCommon.playwrightSessionVars;
}
