# nixcfg

Personal NixOS configuration managing home servers, cloud infrastructure, and development workstations—all from a single Git repository.

> Built on the excellent [🍥 Hokage module system](https://github.com/pbek/nixcfg) by [Patrizio Bekerle](https://github.com/pbek), extended with custom tooling and Tokyo Night theming.
>
> **Fleet management?** NixFleet has been decommissioned. Its successor, **FleetCom**, is in development (DSC26-52).

![StaSysMo and Tokyo Night+ Theme Demo](./assets/shell.png)

## What This Does

**Manages 7 NixOS hosts + 1 macOS workstation:**

| Host        | Role                                                                     | Location      |
| ----------- | ------------------------------------------------------------------------ | ------------- |
| **hsb0**    | DNS/DHCP (AdGuard Home)                                                  | Home          |
| **hsb1**    | Smart Home Hub (Node-RED, MQTT, HomeKit)                                 | Home          |
| **hsb8**    | Home Automation                                                          | Parents' Home |
| **hsb9**    | Home Automation                                                          | In-laws' Home |
| **csb0**    | IoT Hub (MQTT, Telegram Bot)                                             | Cloud         |
| **csb1**    | Monitoring (Grafana, InfluxDB, Paperless)                                | Cloud         |
| **mbp2606** | MacBook Pro (Apple Silicon M5 Max) — Mailina; `mba` kept as backup admin | macOS (Home)  |

**Key Capabilities:**

- 🏗️ **Declarative Everything** — Systems defined in code, reproducible anywhere
- 🔐 **Encrypted Secrets** — Passwords, keys, and tokens secured with [agenix](https://github.com/ryantm/agenix)
- 💾 **ZFS Storage** — Declarative disk layouts with [disko](https://github.com/nix-community/disko)
- 🎨 **Tokyo Night Theme** — Consistent look across all terminals and tools
- 📦 **Custom Packages** — QOwnNotes, NixBit, and other in-house software
- ⚡ **One-Command Deploys** — `just switch` and you're done

## Architecture

```text
┌─────────────────────────────────────────────────────────────────┐
│                    Host Configuration                           │
│              (hsb0, hsb1, csb0, etc.)                     │
└──────────────────────────┬──────────────────────────────────────┘
                           │
        ┌──────────────────┼─────────────────────┐
        ▼                  ▼                     ▼
┌───────────────┐  ┌───────────────┐  ┌───────────────────────┐
│  🌀 Uzumaki   │  │ 🤝 common.nix │  │   🍥 External Hokage  │
│  (Personal)   │  │   (Shared)    │  │  github:pbek/nixcfg   │
│               │  │               │  │                       │
│ Fish functions│  │ Overrides &   │  │ Roles, users, core    │
│ Tokyo Night   │  │ customization │  │ programs, ZFS, SSH    │
│ StaSysMo, ... │  │               │  │                       │
└───────────────┘  └───────────────┘  └───────────────────────┘
```

**Hokage** provides the foundation. **Uzumaki** adds the personal touch.

### Architecture Details

The configuration uses different module loading patterns for NixOS and macOS:

<details>
<summary><strong>🐧 NixOS Host Load Order</strong> (hsb0, hsb1, hsb8, csb0, csb1)</summary>

```
flake.nix
│
├─▶ commonServerModules (for servers)
│   ├── home-manager.nixosModules.home-manager
│   ├── modules/common.nix ─────────────────────────┐
│   │   ├── Shared fish config (aliases, abbrs)     │
│   │   ├── System packages (git, htop, etc.)       │
│   │   └── home-manager.users.* ───────────────────┼─┐
│   │       └── modules/uzumaki/theme/theme-hm.nix  │ │
│   │           ├── Starship prompt (per-host colors)
│   │           ├── Zellij config (Tokyo Night)     │ │
│   │           └── Eza theme                       │ │
│   ├── nixpkgs.overlays (unstable, local)          │ │
│   └── agenix.nixosModules.age                     │ │
│                                                   │ │
├─▶ inputs.nixcfg.nixosModules.hokage  ◀────────────┘ │
│   └── User mgmt, SSH, ZFS, core programs            │
│                                                     │
└─▶ hosts/<hostname>/configuration.nix                │
    ├── hardware-configuration.nix                    │
    ├── disk-config.zfs.nix                           │
    └── modules/uzumaki (NixOS entry) ◀───────────────┘
        ├── options.nix
        └── stasysmo/nixos.nix
            └── System metrics daemon
```

**File paths loaded for a NixOS server (e.g., hsb1):**

| Path                                       | Purpose                                      |
| ------------------------------------------ | -------------------------------------------- |
| `flake.nix`                                | Entry point, defines inputs and outputs      |
| `modules/common.nix`                       | Shared NixOS config (fish, packages, locale) |
| `modules/uzumaki/default.nix`              | Uzumaki NixOS module                         |
| `modules/uzumaki/options.nix`              | Shared uzumaki options                       |
| `modules/uzumaki/fish/config.nix`          | Fish aliases & abbreviations                 |
| `modules/uzumaki/fish/functions.nix`       | Fish functions (pingt, stress, etc.)         |
| `modules/uzumaki/theme/theme-hm.nix`       | Home Manager theming                         |
| `modules/uzumaki/theme/theme-palettes.nix` | Per-host color palettes                      |
| `modules/uzumaki/stasysmo/nixos.nix`       | System monitoring (systemd)                  |
| `hosts/hsb1/configuration.nix`             | Host-specific services & network             |
| `hosts/hsb1/hardware-configuration.nix`    | Hardware detection                           |
| `hosts/hsb1/disk-config.zfs.nix`           | ZFS pool layout                              |
| `lib/utils.nix`                            | Utility functions                            |

</details>

<details>
<summary><strong>🍎 macOS Host Load Order</strong> (mbp2606)</summary>

```
flake.nix
│
└─▶ mkDarwinHome("<hostname>")
    │
    └─▶ home-manager.lib.homeManagerConfiguration
        ├── pkgs (x86_64-darwin)
        ├── extraSpecialArgs: { inputs, hostname }
        │
        └─▶ hosts/<hostname>/home.nix
            ├── User-level packages (git, jq, zellij, etc.)
            ├── programs.fish (shell config)
            ├── programs.git (dual identity)
            ├── (terminal: Ghostty, managed outside Nix — Homebrew)
            │
            └── modules/uzumaki/home-manager.nix
                ├── options.nix
                ├── Fish functions (pingt, stress, etc.)
                ├── Shell aliases & abbreviations
                │
                ├── stasysmo/home-manager.nix
                │   └── System metrics (launchd)
                │
                └── theme/theme-hm.nix
                    ├── Starship prompt (per-host colors)
                    ├── Zellij config (Tokyo Night)
                    ├── Eza theme
                    ├── bat, fzf, lazygit theming
                    └── theme-palettes.nix
```

**File paths loaded for the macOS workstation (mbp2606):**

| Path                                                            | Purpose                                  |
| --------------------------------------------------------------- | ---------------------------------------- |
| `flake.nix`                                                     | Entry point with `mkDarwinHome` helper   |
| `hosts/mbp2606/home.nix`                                        | `mba` user config (packages, shell, git) |
| `hosts/mbp2606/home-mailina.nix`                                | `mailina` user config (second user)      |
| `modules/config/karabiner.json`                                 | Shared macOS Karabiner keyboard config   |
| `modules/uzumaki/home-manager.nix`                              | Uzumaki HM module                        |
| `modules/uzumaki/options.nix`                                   | Shared uzumaki options                   |
| `modules/uzumaki/fish/config.nix`                               | Fish aliases & abbreviations             |
| `modules/uzumaki/fish/functions.nix`                            | Fish functions                           |
| `modules/uzumaki/theme/theme-hm.nix`                            | Per-host theming                         |
| `modules/uzumaki/theme/theme-palettes.nix`                      | Color palette definitions                |
| `modules/uzumaki/theme/starship-themes/tokyonight-uzumaki.toml` | Starship config template                 |
| `modules/uzumaki/theme/zellij-themes/tokyonight-uzumaki.kdl`    | Zellij config template                   |
| `modules/uzumaki/theme/eza-themes/sysop.yml`                    | Eza color theme                          |
| `modules/uzumaki/stasysmo/home-manager.nix`                     | System monitoring (launchd)              |
| `lib/utils.nix`                                                 | Utility functions                        |

</details>

<details>
<summary><strong>🎨 Module Responsibilities</strong></summary>

| Module                         | NixOS | macOS | Purpose                                            |
| ------------------------------ | :---: | :---: | -------------------------------------------------- |
| **hokage** (external)          |  ✅   |  ❌   | User management, SSH keys, ZFS, core packages      |
| **common.nix**                 |  ✅   |  ❌   | Fish config, locale, system packages, nix settings |
| **uzumaki/default.nix**        |  ✅   |  ❌   | NixOS fish functions, stasysmo daemon              |
| **uzumaki/home-manager.nix**   |  ❌   |  ✅   | macOS fish functions, theming, launchd             |
| **uzumaki/theme/theme-hm.nix** |  ✅   |  ✅   | Starship, zellij, eza per-host colors              |
| **uzumaki/stasysmo/**          |  ✅   |  ✅   | System metrics in prompt (systemd/launchd)         |
| **uzumaki/fish/**              |  ✅   |  ✅   | Shared aliases, abbreviations, functions           |

</details>

## Quick Start

```bash
# Clone
git clone https://github.com/markus-barta/nixcfg.git && cd nixcfg

# Validate configuration
just check

# Deploy to current machine
just switch

# Deploy to remote host
just hsb1-switch
```

## Essential Commands

In Uzumaki Fish shells, `just` and `j` use the nearest justfile. When there
is none, they announce and use `~/Code/nixcfg/justfile` if it exists. Explicit
paths and file operations such as `just --init` keep their usual behavior.
Tab completion follows the same search without printing the notice.
Use `command just` to bypass the fallback.

`just update-ai-clis` and Home Manager switches check the latest Claude Code,
Codex, Grok, and pi versions, while bird and gog stay exactly pinned. Working CLIs at
those versions are not reinstalled. Changed or broken packages are installed
in private directories under `~/.npm-global/.ai-cli-updates`, with the shared
install-script allowlist, and must pass a package identity and `--version`
check before publication. Grok's install-time home is also staged, so its
postinstall cannot change the live Grok installation early.

Each `~/.npm-global/bin` link is replaced atomically. Running processes keep
access to the old package files. Pruning keeps every live generation, at most
one previous generation per declared CLI for rollback, and generations in use
by processes. It directly deletes obsolete updater staging directories,
including failed stages; legacy prefix packages are untouched. Installed versions
follow the launch links, not `npm list -g` against the legacy prefix. Use
`python3 scripts/update-ai-clis.py --check` to inspect version drift without
installing. Both update entry points share a process lock; an interrupted
update leaves each CLI on a complete old or new version. A host that keeps its
CLIs under another npm prefix passes it as an absolute path, for example
`just update-ai-clis ~/.local`; the default stays `~/.npm-global`.

Before publication, the updater prints a rollback receipt path. From this
checkout, `python3 scripts/update-ai-clis.py --prefix ~/.npm-global --rollback RECEIPT`
atomically restores the previous launch links, refusing if another update changed them.
`--prefix` must be the prefix of that update, for example `~/.local`; the receipt lies
below it. `--check` takes the same option.
Rollback works per receipt and requires a previous installation for every affected CLI.
A receipt covering several CLIs is refused once any of them has moved on, so another
CLI's kept previous version must then be restored by hand by pointing its link at the kept generation.
It makes no registry calls. To hold a rollback across switches, pin the affected version
in `modules/uzumaki/ai-clis-npm-packages.json` through the normal reviewed
configuration change. Restore CLI receipts before activating a pre-NIX-524
Home Manager generation, whose updater still writes into the legacy prefix.
Do not delete old package directories while any
process may use them, or run a plain `npm install -g` over these managed CLIs.
Failed staging directories remain until the next successful update prunes them.
Both `lsof` and `ps` must pass their canaries before pruning. Literal argument
paths under the state directory (or its resolved form) keep that generation.
When `lsof` attributes no state-directory file to a PID, it holds all generations
of a CLI if an argument contains its literal launch-link path, or its first
argument equals the bare link name (for example, `pi`).
Unknown stages are also kept while a CLI is held. Attributed PIDs keep their
in-use generations. Argument aliases are not resolved on disk.
A JS process whose title is not a link name, that holds no file in state, and
whose arguments carry neither the launch-link path nor a state path is not
detected. This accepted fail-unsafe case is known for pi's `rpc-entry` export,
which nothing on this fleet uses.
A wrapper such as `timeout`, `nohup` or `bash -c` carrying a launch-link path also holds that CLI until a later run.
A skipped or incomplete prune warns with the remaining
generation count and total size. Unrelated global commands are preserved. Unsupported
packages are skipped on that platform;
other failures keep the prior files and are reported (Home Manager continues,
whereas `just update-ai-clis` fails).

If the Codex app-server daemon or its package is older than the CLI, the doctor
runs `codex app-server daemon update --from-cli` to copy and pin the CLI package.
When only the models cache is stale, it runs `codex debug models` without
restarting the daemon. Installation and repair failures fail the update command.

An open Codex TUI, an SSH `app-server proxy` or enabled remote control defers
repair without failing the npm update. Finish queued work before disconnecting.
The doctor checks for attached clients and cannot rule out work left behind
after a disconnect. Independent `codex exec …` workers can keep running.

On macOS, the Home Manager LaunchAgent uses the same Codex launcher as Fish.
It checks `~/.local/state/codex-doctor/repair-pending` every 15 minutes.
The first retry is due after 15 minutes, then once an hour. Each attempt counts,
including deferrals. After six unsuccessful attempts the marker records
`failed` and the reason. The latest attempt stays in `retry.log` beside it.
`just update-ai-clis` and the read-only `just codex-doctor --check` show the
failure. Close clients, disable remote control if enabled, and run
`just codex-doctor --fix` to retry manually. A verified repair clears the marker.

| Command         | Description                     |
| --------------- | ------------------------------- |
| `just check`    | Validate all configurations     |
| `just switch`   | Build and deploy locally        |
| `just upgrade`  | Update flake inputs and rebuild |
| `just rollback` | Revert to previous generation   |
| `just cleanup`  | Free disk space                 |

**Secrets:** the agenix ciphertexts and recipient rules live in the private repository
`markus-barta/nixcfg-secrets`, pinned here as the flake input `nixcfg-secrets` (modules use
`secretPath "<name>.age"`). Servers read it with a per-host read-only deploy key; CI with its own.

```bash
just edit-secret NAME.age   # agenix -e in the nixcfg-secrets checkout (classic files only)
just rekey                  # rekey classic files after adding hosts
just secrets-pin            # pin nixcfg to the pushed nixcfg-secrets HEAD
```

## Documentation

- **[How It Works](docs/how-it-works.md)** — Architecture overview, module system explained
- **[Hokage Options](docs/hokage-options.md)** — Complete configuration reference
- **[Host READMEs](hosts/)** — Per-host documentation and runbooks

## Repository Structure

```
nixcfg/
├── flake.nix              # Entry point, all host definitions
├── hosts/                 # Per-machine configurations
│   ├── hsb0/             # DNS/DHCP server
│   ├── hsb1/             # Smart home hub
│   └── ...
├── modules/
│   ├── common.nix        # Shared NixOS config
│   └── uzumaki/          # Personal tooling & theming
├── pkgs/                  # Custom packages
└── docs/                  # Documentation
```

## Why NixOS?

- **Reproducibility** — Same config = same system, every time
- **Atomic Updates** — Changes apply completely or not at all
- **Rollbacks** — Boot any previous generation from the menu
- **Infrastructure as Code** — Your config _is_ the documentation

---

_One repo to rule them all, one flake to find them, one switch to bring them all, and in the Nix store bind them._ 💍
test
