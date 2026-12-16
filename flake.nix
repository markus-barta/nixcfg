{
  description = "pbek's machines";

  inputs = {
    # Using unstable because pbek's hokage requires unstable-only features
    # (environment.corePackages doesn't exist in stable)
    nixpkgs.url = "github:nixos/nixpkgs/nixos-unstable";
    # OPS-652: the nixos-25.05 `nixpkgs-stable` input (out of support) and its unused
    # `pkgs.stable` overlay attribute were removed; no module used them.
    # OPS-617 / OPS-1077: kernel-only package source. Used ONLY for
    # boot.kernelPackages / boot.zfs.package on hosts that enable modules/kernel-pin.nix,
    # so the fixed LTS kernel lands without moving the rest of the OS. nixos-unstable (2026-12-15) at this
    # rev carries linuxPackages_6_18 = 6.18.68 and zfs 2.4.5, fixing CVE-2026-99288 (NoisyTCP),
    # CVE-2026-139281 (IPv6 conntrack), CVE-2026-143150 and CVE-2026-143152 (TCP). OPS-1077: no unstable rev
    # has both a fixed kernel and the main pin's zfs 2.4.4, so modules/kernel-pin.nix also moves ZFS userland
    # to this rev's 2.4.5 (module, initrd and sanoid/syncoid match);
    # drop the pin once the host passes fleet.kernelCveGuard without it.
    nixpkgs-kernel.url = "github:nixos/nixpkgs/0e38b80e89954d74990f056730ca713b6d95cdd6";
    home-manager.url = "github:nix-community/home-manager";
    home-manager.inputs.nixpkgs.follows = "nixpkgs";
    agenix.url = "github:ryantm/agenix";
    agenix.inputs.nixpkgs.follows = "nixpkgs";
    pia.url = "github:pia-foss/manual-connections";
    pia.flake = false;
    # Catppuccin: Required by hokage, we use Tokyo Night instead
    # Follow-up tracking lives in PPM (`pm.barta.cm`)
    catppuccin.follows = "nixcfg/catppuccin";
    disko.url = "github:nix-community/disko";
    disko.inputs.nixpkgs.follows = "nixpkgs";
    nixos-anywhere = {
      url = "github:nix-community/nixos-anywhere";
      inputs.nixpkgs.follows = "nixpkgs";
      inputs.disko.follows = "disko";
    };
    nixos-hardware.url = "github:NixOS/nixos-hardware/master";
    nixcfg.url = "github:pbek/nixcfg";
    # nixcfg.inputs.nixpkgs.follows = "nixpkgs"; # Do not follow pbek's nixpkgs, use our own
    # pbek's hokage module unconditionally imports inputs.nixhostforge via
    # modules/hokage/nixhostforge.nix. Follow pbek's own locked input so CI does
    # not need a mutable relative-path stub in flake.lock; the service remains
    # disabled unless a host explicitly enables it.
    nixhostforge.follows = "nixcfg/nixhostforge";
    # NCPS - Nix binary Cache Proxy Service
    ncps.url = "github:kalbasit/ncps/ff083aff";
    ncps.inputs.nixpkgs.follows = "nixpkgs";
    # git-hooks — explicit top-level input so devenv uses a current version
    # (ncps pins an old transitive git-hooks-nix without modules/all-modules.nix)
    git-hooks.url = "github:cachix/git-hooks.nix";
    git-hooks.inputs.nixpkgs.follows = "nixpkgs";
    # Helium browser
    helium-nix = {
      url = "github:AlvaroParker/helium-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    # OPUS SmartHome Stream to MQTT Bridge
    opus-stream = {
      url = "github:markus-barta/opus-stream-to-mqtt";
      flake = false;
    };
    # NIX-457: JoeDesk owns the application; HostDash owns service navigation.
    joedesk = {
      url = "github:markus-barta/joedesk/3d5448ce41b933767939da410408754896c93ec3";
      flake = false;
    };
    # HOSTD-97: bounded service-snapshot exporter package for Pharos beacons (#42; NIX-612).
    # Before: HOSTD-95 push relay and Joe stager cards (#40), HOSTD-96 hsb1 Farbspiel card (#39), HOSTD-93 sign-in expired and cs1 probes (#38), HOSTD-92 hsb0 bookmark forward (#37), HOSTD-91 hsb1 Nachtlicht card (#35), HOSTD-90 csb1 pause-page card (#36),
    # HOSTD-89 (#34), HOSTD-85/86/87 (#31-#33), HOSTD-83 glass-LED board (#30).
    hostdash = {
      url = "github:markus-barta/hostdash/57f58aa0ad2274984f11e39078a0fe10df2ed780";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    # OPS-859: tailscale >= 1.106 (post-quantum WireGuard handshakes) needs Go >= 1.27.4, which the
    # main pin lacks. modules/shared/tailscale-pq.nix takes ONLY `tailscale` from this nixpkgs master
    # commit (1.106.3 + Go 1.27.4, cached) and bumps it to 1.106.4. Drop once the main pin has >= 1.106.4.
    nixpkgs-tailscale.url = "github:NixOS/nixpkgs/39ed3f560f09ea292ebab16e447c5d3b4ff3b8f5";
    # OPS-846: agenix ciphertexts + recipient rules live in this private repo (nixcfg stays public).
    # Consumers get it as the module arguments `secretPath` / `secretsDir` (commonArgs below).
    # Bump: commit in nixcfg-secrets, then pin + lock here.
    nixcfg-secrets = {
      url = "git+ssh://git@github.com/markus-barta/nixcfg-secrets?rev=a6aea16a3d35a66e6965efe585f2c65ca3cb225a";
      flake = false;
    };
    # HNET pin 126: v261216180001.0.0 (sequence 197; hausnetz main 7e5338a0 = merge of release PR #684). Since 125,
    # visible: add a room on an existing floor from the Inbox's Simple view (HNET-862) and immediate feedback for
    # device pictures and response-time resets (HNET-863). Production Go changes in internal/{history,identityfile,
    # live,probe,server,site}: write-timing instrumentation on the existing atomic store paths, an optional new_room on
    # the existing POST /api/inbox/accept (validated, same guards), /api/icons Cache-Control; no new route, outbound
    # call, exec, flag or file, and no stored-format change; one capabilities.json listener sentence. go.mod/go.sum
    # and *.nix unchanged. Capability-free per MAC-LEAD's review (OPS-1080). No hsb0 config change (lights.farbspiel,
    # lights.farbspielLabel and allowedHosts as before; hostCheck = enforce since HNET-735 step 2).
    # Manual switch by MAC-LEAD under standing approval (Desk 45df1430; OPS-1080). Rollback: previous generation
    # (pin 125); the floor is pin 114.
    # A re-pin below 104 must drop lights.farbspielLabel first, below 99 also lights.farbspiel and allowedHosts, below
    # 65 also homeAssistant.
    hausnetz = {
      url = "git+ssh://git@github.com/inspr-at/hausnetz?rev=7e5338a07bf381b9410aa9c61a0bd1d37a8f377a";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    janus = {
      url = "github:inspr-at/janus/rust-engine-v0.1.17";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    # NIX-381 — a SECOND, deliberately separate Janus pin.
    #
    # JANUS-441's static dependency reporter and JANUS-461's managed-completion
    # reporter are built from reviewed rust-engine-v0.1.36 source. The
    # release container image copies eleven engine binaries, not either
    # reporter; these root-only units therefore use the separate Nix package.
    # Host producer-image rollout and explicit activation remain separate gates.
    #
    # It is a separate input rather than a bump of `janus` above because that
    # attribute feeds two live csb1 paths — modules/pharos-guarded-deploy
    # (`janusd`) and modules/janus-host-secrets. Keep reporter package upgrades
    # isolated from those consumers. Retire this input once `janus` itself
    # contains both reporters from v0.1.35 or later.
    janus-paimos-reporter = {
      url = "github:inspr-at/janus/rust-engine-v0.1.36";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    # NIX-584: kept only for pma until it moves to Aeon (evening 2026-09-28); remove in the follow-up
    paimos = {
      url = "github:inspr-at/paimos-legacy/v260922071824.0.0";
      flake = false;
    };
    # Aeon — PAIMOS successor (AEON-43 cutover, NIX-584). Pinned release
    # tag; upstream flake with a pinned vendorHash. Its own nixpkgs is kept
    # (not followed) so that hash is built with the Go it was pinned against.
    # NIX-583: reviewed recovery, lifetime fences and managed Codex usage (AEON-233).
    # NIX-588/589: release 12 (stable107) brings `aeon-agentd pair`; its signed
    # darwin agentd asset is pinned in pkgs/aeon-agentd-signed (same tag).
    aeon.url = "github:inspr-at/paimos/v261202170510.0.0"; # b066f925d2ab923f04bb7614fbf5e68b8ed05eb8 (R158, AEON-2686)
    # INSPR atelier — public Home Manager + NixOS modules (atelier-pattern
    # graduation; INSPR-27/28). The shared atelier (this library) holds the
    # workstation-side primitives that used to live in modules/shared/ here.
    # Studios (this nixcfg + former-employer studio + future family/paid-product
    # context flakes) provide identity-specific values; the atelier stays
    # opinionated only about mechanics. (Older docs: "Pattern β".)
    #
    # INSPR-299: v261009132555.0.0 is the first release of the clean public successor
    # (fresh history); earlier commits live only in the archived repository.
    # The inspr CLI's checkout paths come from inspr.cli.fleet (NIX-607).
    # INSPR-483: keep this input synchronized with the doctrine gitlink.
    # Rollback: previous pair 9eedb7f8 (v261008075622.0.0) resolves only while
    # the archive is reachable under this name (INSPR-299 runbook).
    # Bump the agm-nixcfg agent-kernel pin (its inspr-modules flake input) in the
    # same change window; its gate-time check compares the two pins (OPS-759).
    inspr-modules.url = "github:inspr-at/inspr-modules/4b3c7ef3bba1c45055a7a31a21121d6dbef1216f"; # v261009132555.0.0
    inspr-modules.inputs.nixpkgs.follows = "nixpkgs";
  };

  outputs =
    {
      self,
      home-manager,
      nixpkgs,
      agenix,
      disko,
      ...
    }@inputs:

    let
      linuxSystem = "x86_64-linux";
      nixDeploymentEvidence = import ./lib/pharos-deployment-evidence.nix {
        inherit self;
        nixpkgs = inputs.nixpkgs;
        lockFile = ./flake.lock;
      };
      # Overlay providing the pkgs.unstable attribute
      overlays-nixpkgs = _final: _prev: {
        unstable = import nixpkgs {
          localSystem = {
            system = linuxSystem;
          };
          config.allowUnfree = true;
        };
      };
      # OPS-641: the release-123 vendorHash override is gone; the pinned upstream
      # flake carries the right hash again.
      aeonPackage = system: inputs.aeon.packages.${system}.aeon;
      # OPS-231 / NIX-584: Aeon client. `aeon-cli` is `aeon` only; `aeon-paimos`
      # is the upstream package including bin/paimos (argv0 compat).
      aeonCli =
        p:
        let
          aeon = aeonPackage p.stdenv.hostPlatform.system;
        in
        p.runCommand "aeon-cli-${aeon.version}" { meta.mainProgram = "aeon"; } ''
          mkdir -p $out/bin
          ln -s ${aeon}/bin/aeon $out/bin/aeon
        '';
      # Local packages overlay
      overlays-local = final: prev: {
        pingt = final.callPackage ./pkgs/pingt { };
        tokstat = final.callPackage ./pkgs/tokstat { };
        # NIX-584: kept only for pma until it moves to Aeon (evening 2026-09-28); remove in the follow-up
        paimos-cli = final.callPackage ./pkgs/paimos-cli {
          src = inputs.paimos;
        };
        # OPS-231 / NIX-584: see modules/uzumaki/aeon.nix for PATH ownership.
        aeon-cli = aeonCli final;
        # NIX-584: `paimos` is the Aeon client in paimos mode.
        aeon-paimos = aeonPackage final.stdenv.hostPlatform.system;
        # NIX-588 / AEON-285: macOS runs the Developer ID signed release binary
        # (Touch ID watch approval needs the team signature); Linux keeps the
        # source build.
        aeon-agentd =
          if final.stdenv.hostPlatform.isDarwin then
            final.callPackage ./pkgs/aeon-agentd-signed { }
          else
            inputs.aeon.packages.${final.stdenv.hostPlatform.system}.aeon-agentd;
        claude-agent-sdk = final.callPackage ./pkgs/claude-agent-sdk { };
        higgsfield-cli = final.callPackage ./pkgs/higgsfield-cli { };
        cursor-agent = final.callPackage ./pkgs/cursor-agent { };
        grok-native-agentd = final.callPackage ./pkgs/grok-native-agentd { };
        # Stub: hokage/desktop.nix references sonar but it doesn't exist in nixpkgs
        sonar = final.hello;
        # Compatibility for pbek/nixcfg c0385905: its desktop module still
        # requests the removed cryfs alias. Nixpkgs recommends gocryptfs until
        # CryFS 2.x stabilises; keep the substitution local and explicit.
        cryfs = final.gocryptfs;
        # direnv 2.37.1's upstream test suite hangs in the Nix sandbox on
        # x86_64-darwin (one of the zsh integration tests blocks indefinitely
        # with no CPU). Upstream CI runs the same suite on every release, so
        # skipping here only loses a redundant local re-run.
        direnv = prev.direnv.overrideAttrs (_: {
          doCheck = false;
          doInstallCheck = false;
        });
        # ncps = inputs.ncps.packages.${final.stdenv.hostPlatform.system}.default;
      };
      allOverlays = [
        overlays-nixpkgs
        overlays-local
      ];
      commonServerModules = [
        home-manager.nixosModules.home-manager
        ./modules/common.nix # Shared config for ALL servers (fish, starship, packages, etc.)
        ./modules/hostdash-manifest.nix # Declarative HostDash/Pharos manifest schema
        ./modules/shared/nixcfg-secrets-access.nix # OPS-846: read-only key for the private nixcfg-secrets input
        ./modules/shared/tailscale-pq.nix # OPS-859: tailscale 1.106.4, post-quantum WireGuard handshakes
        { nixpkgs.hostPlatform = linuxSystem; }
        (_: {
          nixpkgs.overlays = allOverlays;
        })
        (_: {
          system.configurationRevision = nixDeploymentEvidence.source_revision;
          environment.etc."pharos-deployment/evidence.json".text = builtins.toJSON nixDeploymentEvidence;
          # OPS-186: /etc/pharos-deployment/evidence.json is a symlink into the active
          # generation. A container that bind-mounts that FILE pins the inode from its
          # start and never sees a later switch. Copy the document into a tmpfs
          # directory at every activation; beacons mount the DIRECTORY.
          system.activationScripts.pharosDeploymentEvidence = {
            deps = [ "etc" ];
            text = ''
              mkdir -p /run/pharos-deployment
              install -m 0644 /etc/pharos-deployment/evidence.json /run/pharos-deployment/.evidence.json.tmp
              mv -f /run/pharos-deployment/.evidence.json.tmp /run/pharos-deployment/evidence.json
            '';
          };
        })
        # We still need the age module for servers, because it needs to evaluate "age" in the services
        agenix.nixosModules.age
      ];
      pkgs = import nixpkgs {
        localSystem = {
          system = linuxSystem;
        };
        config.allowUnfree = true;
        overlays = allOverlays;
      };

      # Shared args for all configurations
      commonArgs = {
        lib-utils = import ./lib/utils.nix { inherit (nixpkgs) lib; };
        # OPS-846: agenix ciphertexts + recipient rules come from the private input. A locked
        # flake input is reused from the Nix store by every user and offline, so a host needs
        # the source copied once per pin, not a key.
        # - secretPath "<name>" copies one file (or directory) into its own content-addressed
        #   store path named <name>: the same path as the old ./secrets/<name>, and a change to
        #   one secret never moves another's path (restart triggers stay per secret).
        # - secretsDir is the source root, for existence checks and importing the rule files.
        secretsDir = inputs.nixcfg-secrets.outPath;
        secretPath =
          rel:
          builtins.path {
            path = "${inputs.nixcfg-secrets}/${rel}";
            name = baseNameOf rel;
          };
      };

      # ════════════════════════════════════════════════════════════════════════
      # macOS Home Manager Helper
      # ════════════════════════════════════════════════════════════════════════
      #
      # Creates a Darwin home-manager config with hostname passed for theming.
      # Flakes use pure evaluation, so env vars like $HOST aren't available.
      # This passes hostname explicitly via extraSpecialArgs.
      #
      # First arg `system` is the Darwin system string ("x86_64-darwin" for
      # Intel, "aarch64-darwin" for Apple Silicon). Previously hard-coded to
      # x86_64-darwin; widened to support Apple Silicon hosts (the M5 portable
      # line is aarch64-darwin).
      #
      # Note: NixOS hosts get hostname from config.networking.hostName (see common.nix)
      #
      # Loads an explicit home module so ONE host can carry SEVERAL users.
      # mbp2606 has two (mba + mailina); Home Manager standalone is per-user, so
      # each gets its own profile and generations (NIX-216).
      mkDarwinHomeModule =
        system: hostname: module:
        home-manager.lib.homeManagerConfiguration {
          pkgs = import nixpkgs {
            localSystem = {
              inherit system;
            };
            config.allowUnfree = true;
            overlays = allOverlays;
          };
          modules = [
            module
          ];
          extraSpecialArgs = commonArgs // {
            inherit inputs hostname;
          };
        };

      # Default: hosts/<hostname>/home.nix
      mkDarwinHome = system: hostname: mkDarwinHomeModule system hostname ./hosts/${hostname}/home.nix;
    in
    {
      inherit commonArgs;

      # ========================================================================
      # macOS Home Manager Configurations
      # ========================================================================
      # Apple Silicon — private M5 Max (was mbp0, now mbp2606). Provisioned
      # 2026-06-15 from the retired work host's config and key material
      # (June 2026 employer exit), so agenix access continues intentionally.
      # Personal-only — the former work push-atelier is disabled in hosts/mbp2606/home.nix.
      # Renamed mbp0 -> mbp2606 (2026-08-07, NIX-216): handed to Mailina, name
      # follows the YYMM commission-month scheme and is immutable thereafter.
      # `mba` stays as Markus's backup/admin account on the machine by design.
      homeConfigurations."mba@mbp2606" = mkDarwinHome "aarch64-darwin" "mbp2606";
      homeConfigurations."mbp2606" = self.homeConfigurations."mba@mbp2606";

      # Second user on the same host — her own identity + tooling, none of
      # Markus's agent/secret plumbing (see hosts/mbp2606/home-mailina.nix).
      homeConfigurations."mailina@mbp2606" =
        mkDarwinHomeModule "aarch64-darwin" "mbp2606"
          ./hosts/mbp2606/home-mailina.nix;

      # Third user: paimos pool / always-on hausnetz runner (NIX-600, OPS-871).
      # No personal identity or agent secrets; hausnetz needs no GH_TOKEN.
      # The paimos GitHub App key stays host-side; see hosts/mbp2606/home-ci.nix.
      homeConfigurations."ci@mbp2606" =
        mkDarwinHomeModule "aarch64-darwin" "mbp2606"
          ./hosts/mbp2606/home-ci.nix;

      # Apple Silicon — MacBook Pro, commissioned 2026-07 (NIX-215). First host
      # on the YYMM naming scheme (PPM KB: NIX/guideline/host-naming-scheme) and
      # first with user `markus` (mba retired for new hosts). Fresh start — no
      # key material or config carried over from mbp0 by design; secret-dependent
      # modules gated off in home.nix until agenix recipient registration.
      homeConfigurations."markus@mbp2607" = mkDarwinHome "aarch64-darwin" "mbp2607";
      homeConfigurations."mbp2607" = self.homeConfigurations."markus@mbp2607";

      # ========================================================================
      # NixOS Configurations
      # ========================================================================
      # Deployment evidence is deliberately strict for the NixOS surface: even
      # selecting a server configuration must fail when self.rev or the primary
      # nixpkgs lock facts cannot be proven.
      nixosConfigurations = builtins.deepSeq nixDeploymentEvidence {
        # Home Automation Server - Home Server Barta 1 (formerly miniserver24)
        # Using external hokage consumer pattern
        hsb1 = nixpkgs.lib.nixosSystem {
          modules = commonServerModules ++ [
            inputs.nixcfg.nixosModules.hokage # External hokage module
            ./hosts/hsb1/configuration.nix
            disko.nixosModules.disko
          ];
          specialArgs = self.commonArgs // {
            inherit inputs;
            # lib-utils already provided by self.commonArgs
          };
        };

        # DNS/DHCP Server (AdGuard Home) - Home Server Barta 0
        # DNS/DHCP Server (AdGuard Home) - Home Server Barta 0
        # Using external hokage consumer pattern
        hsb0 = nixpkgs.lib.nixosSystem {
          modules = commonServerModules ++ [
            inputs.nixcfg.nixosModules.hokage # External hokage module
            ./hosts/hsb0/configuration.nix
            disko.nixosModules.disko
          ];
          specialArgs = self.commonArgs // {
            inherit inputs;
            # lib-utils already provided by self.commonArgs
          };
        };

        # Home Server Barta 8 (Parents' home automation server)
        # Using external hokage consumer pattern
        hsb8 = nixpkgs.lib.nixosSystem {
          modules = commonServerModules ++ [
            inputs.nixcfg.nixosModules.hokage # External hokage module
            ./hosts/hsb8/configuration.nix
            disko.nixosModules.disko
          ];
          specialArgs = self.commonArgs // {
            inherit inputs;
            # lib-utils already provided by self.commonArgs
          };
        };

        # Home Server Barta 9 (Parents-in-law home automation server)
        # Mac mini Late 2009, ext4 (no disko, no ZFS)
        # NIX-138 (2026-05-27): forcedeth-DHCP-race workaround via static IP
        hsb9 = nixpkgs.lib.nixosSystem {
          modules = commonServerModules ++ [
            inputs.nixcfg.nixosModules.hokage # External hokage module
            ./hosts/hsb9/configuration.nix
          ];
          specialArgs = self.commonArgs // {
            inherit inputs;
          };
        };

        # Cloud Server Barta 1 (Netcup VPS - Grafana, InfluxDB, Paperless, Docmost)
        # Hokage Migration: 2025-11-29
        # Using external hokage consumer pattern
        csb1 = nixpkgs.lib.nixosSystem {
          modules = commonServerModules ++ [
            inputs.nixcfg.nixosModules.hokage # External hokage module
            ./hosts/csb1/configuration.nix
            disko.nixosModules.disko
          ];
          specialArgs = self.commonArgs // {
            inherit inputs;
            # lib-utils already provided by self.commonArgs
          };
        };

        # Cloud Server Barta 0 (Netcup VPS - Node-RED, MQTT, Smart Home Hub)
        # Hokage Migration: Planned 2025-11
        # Using external hokage consumer pattern
        csb0 = nixpkgs.lib.nixosSystem {
          modules = commonServerModules ++ [
            inputs.nixcfg.nixosModules.hokage # External hokage module
            ./hosts/csb0/configuration.nix
            disko.nixosModules.disko
          ];
          specialArgs = self.commonArgs // {
            inherit inputs;
            # lib-utils already provided by self.commonArgs
          };
        };

        # miniserver-bp moved out of this repo on 2026-05-02 (INSPR-24
        # atelier-pattern graduation; "Pattern β" in older docs). It was a
        # former-employer internal-ops host, not a personal one — belonged in
        # that studio. (msbp itself was retired 2026-05-05;
        # successor hosts in the former studio carry that context.)

        # hsb2 (Raspberry Pi Zero W) retired 2026-06-14 (NIX-194): its only job —
        # the FLIRC IR→Sony bridge — moved to hsb1; host config removed from repo.
        # Pi-Zero powered off. SSH-fleet aliases + RPi3B fate tracked in NIX-187.
      };

      # Value-free public evaluation surface used by the NIX-348 contract test
      # and by reviewers inspecting a clean revision.
      inherit nixDeploymentEvidence;

      packages.x86_64-linux = {
        # pingt - Timestamped ping with color-coded output
        pingt = pkgs.callPackage ./pkgs/pingt { };

        # NIX-584: kept only for pma until it moves to Aeon (evening 2026-09-28); remove in the follow-up
        paimos-cli = pkgs.callPackage ./pkgs/paimos-cli {
          src = inputs.paimos;
        };
        aeon-cli = aeonCli pkgs;
        inherit (inputs.aeon.packages.x86_64-linux) aeon-agentd;
        claude-agent-sdk = pkgs.callPackage ./pkgs/claude-agent-sdk { };
        higgsfield-cli = pkgs.callPackage ./pkgs/higgsfield-cli { };

        # Generate Markdown docs for hokage module options.
        # NOTE: hokage is consumed as a flake input (`inputs.nixcfg`) — pbek's
        # nixcfg, NOT a local module here. The path used to be `./modules/hokage`
        # back when hokage was vendored locally; that path is stale and would
        # break `nix flake check` (and any direct eval) with "Path does not
        # exist in Git repository". Use the flake-input's source path instead.
        hokage-options-md =
          let
            inherit (nixpkgs) lib;
            makeOptionsDoc = import (nixpkgs + "/nixos/lib/make-options-doc");
            # Minimal utils implementation needed by some modules during evaluation
            utilsStub = {
              removePackagesByName =
                list: excluded:
                lib.filter (
                  p: !(lib.any (q: (q.pname or q.name or "") == (p.pname or p.name or "")) excluded)
                ) list;
            };
            eval = lib.evalModules {
              modules = [
                { _module.check = false; }
                (inputs.nixcfg + "/modules/hokage")
              ];
              # Provide required special arguments used by the modules
              specialArgs = self.commonArgs // {
                inherit inputs pkgs;
                utils = utilsStub;
              };
            };
            # Patch problematic examples that reference removed kernels
            optionsHokagePatched =
              let
                oh = eval.options.hokage;
              in
              oh
              // {
                kernel = (oh.kernel or { }) // {
                  requirements = (oh.kernel.requirements or { }) // {
                    example = [ ];
                  };
                };
              };
            docs = makeOptionsDoc {
              inherit lib pkgs;
              options = optionsHokagePatched;
            };
          in
          docs.optionsCommonMark;
      };

      # Legacy x86_64 macOS package outputs (no active x86_64-darwin host).
      packages.x86_64-darwin =
        let
          pkgsDarwin = import nixpkgs {
            localSystem = {
              system = "x86_64-darwin";
            };
            config.allowUnfree = true;
          };
        in
        {
          pingt = pkgsDarwin.callPackage ./pkgs/pingt { };
          # NIX-584: kept only for pma until it moves to Aeon (evening 2026-09-28); remove in the follow-up
          paimos-cli = pkgsDarwin.callPackage ./pkgs/paimos-cli {
            src = inputs.paimos;
          };
          claude-agent-sdk = pkgsDarwin.callPackage ./pkgs/claude-agent-sdk { };
          higgsfield-cli = pkgsDarwin.callPackage ./pkgs/higgsfield-cli { };
        };

      packages.aarch64-darwin =
        let
          pkgsDarwin = import nixpkgs {
            localSystem = {
              system = "aarch64-darwin";
            };
            config.allowUnfree = true;
          };
        in
        {
          pingt = pkgsDarwin.callPackage ./pkgs/pingt { };
          # NIX-584: kept only for pma until it moves to Aeon (evening 2026-09-28); remove in the follow-up
          paimos-cli = pkgsDarwin.callPackage ./pkgs/paimos-cli {
            src = inputs.paimos;
          };
          aeon-cli = aeonCli pkgsDarwin;
          aeon-agentd = pkgsDarwin.callPackage ./pkgs/aeon-agentd-signed { }; # NIX-588
          claude-agent-sdk = pkgsDarwin.callPackage ./pkgs/claude-agent-sdk { };
          higgsfield-cli = pkgsDarwin.callPackage ./pkgs/higgsfield-cli { };
          # NIX-514: pinned Cursor CLI; `just update-ai-clis` bumps and builds this attr.
          cursor-agent = pkgsDarwin.callPackage ./pkgs/cursor-agent { };
          grok-native-agentd = pkgsDarwin.callPackage ./pkgs/grok-native-agentd { };
        };
    };
}
