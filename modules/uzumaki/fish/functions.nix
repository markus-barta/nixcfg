# ╔══════════════════════════════════════════════════════════════════════════════╗
# ║                   Fish Shell Functions                                       ║
# ╚══════════════════════════════════════════════════════════════════════════════╝
#
# Shared fish function definitions used by the uzumaki module.
# These work on both NixOS and macOS (Home Manager).
#
# Format: Each function is an attribute set with:
#   - description: String shown in `functions -D <name>`
#   - wraps: Optional command whose completions to inherit
#   - body: The function implementation
#
# Used by:
#   - modules/uzumaki/default.nix (imports and applies based on platform)
#
# Note: This file was consolidated from modules/uzumaki/common.nix as part
# of the uzumaki module restructure (Phase 3).
#
{
  just = {
    description = "Run just with a fallback to ~/Code/nixcfg";
    wraps = "just";
    body = ''
      set -l repo ~/Code/nixcfg
      if not test -f "$repo/justfile"; or set -q JUST_JUSTFILE; or set -q JUST_WORKING_DIRECTORY; \
          or set -q JUST_JUSTFILE_NAME; or set -q JUST_CEILING
        command just $argv
        return $status
      end

      # Fish completion calls "just -- just <tokens...>". Inspect the tokens
      # like a normal invocation, preserving the protocol argv for just.
      set -l args $argv
      if set -q JUST_COMPLETE
        if test "$JUST_COMPLETE" != fish; or test "$argv[1]" != --
          command just $argv
          return $status
        end
        set args $argv[3..-1]
      end

      # Respect explicit searches, file operations and standalone commands.
      # Stop at the recipe so its own flags and path arguments pass through.
      set -l skip 0
      for arg in $args
        if test $skip -gt 0
          set skip (math $skip - 1)
          continue
        end
        if string match -qr -- '^(-[nquv]*[fdgcehV]|--(justfile|justfile-name|working-directory|global-justfile|ceiling)(=|$))' "$arg"
          command just $argv
          return $status
        end
        switch "$arg"
          case --init --edit --fmt --command --help --version --completions --man --changelog --clean
            command just $argv
            return $status
          case --set
            set skip 2
          case --alias-style --chooser --color --command-color --cygpath --group --indentation --jobs \
              --list-heading --list-prefix --shell --shell-arg --tempdir --timestamp-format \
              --dump-format --evaluate-format -E -F --dotenv-path --dotenv-filename --dotenv-command
            set skip 1
          case '-*' '*=*'
            continue
          case '*/*'  # just path/to/recipe selects a search directory
            command just $argv
            return $status
          case '*'
            break
        end
      end

      # Only a missing justfile permits fallback. A broken local file must
      # still report its own error, never run a same-named nixcfg recipe.
      set -l diagnostic (JUST_COMPLETE= command just --color never --summary 2>&1 >/dev/null)
      if test "$diagnostic" = "error: no justfile found"
        if set -q JUST_COMPLETE
          JUST_JUSTFILE="$repo/justfile" JUST_WORKING_DIRECTORY="$repo" command just $argv
          return $status
        end
        printf '\e[2mjust: using ~/Code/nixcfg/justfile\e[0m\n' >&2
        command just --justfile "$repo/justfile" --working-directory "$repo" $argv
      else
        command just $argv
      end
    '';
  };

  # ════════════════════════════════════════════════════════════════════════════
  # PINGT - Timestamped ping with color-coded output
  # ════════════════════════════════════════════════════════════════════════════
  pingt = {
    description = "Timestamped ping with color-coded output";
    body = ''
      # Colors (256-color mode)
      set -l color_gray (set_color brblack)
      set -l color_yellow (set_color yellow)
      set -l color_red (set_color red)
      set -l color_reset (set_color normal)
      set -l separator '·'

      # Run ping and process each line
      command ping $argv 2>&1 | while read -l line
        set -l timestamp (date '+%H:%M:%S')

        # Color-code based on content
        if string match -q '*timeout*' -- $line; or string match -q '*Request timeout*' -- $line
          # Timeout messages in yellow
          printf '%s%s %s%s %s%s%s\n' $color_gray $timestamp $separator $color_reset $color_yellow $line $color_reset
        else if string match -q '*sendto:*' -- $line; or string match -q '*No route to host*' -- $line; or string match -q '*Host is down*' -- $line; or string match -q '*Destination Host Unreachable*' -- $line
          # Error messages in red
          printf '%s%s %s%s %s%s%s\n' $color_gray $timestamp $separator $color_reset $color_red $line $color_reset
        else
          # Normal output
          printf '%s%s %s%s %s\n' $color_gray $timestamp $separator $color_reset $line
        end
      end
    '';
  };

  # ════════════════════════════════════════════════════════════════════════════
  # SOURCEFISH - Load env vars from .env file
  # ════════════════════════════════════════════════════════════════════════════
  sourcefish = {
    description = "Load env vars from a .env file into current Fish session";
    body = ''
      set file "$argv[1]"
      if test -z "$file"
        echo "Usage: sourcefish PATH_TO_ENV_FILE"
        return 1
      end
      if test -f "$file"
        for line in (cat "$file" | grep -v '^[[:space:]]*#' | grep .)
          set key (echo $line | cut -d= -f1)
          set val (echo $line | cut -d= -f2-)
          set -gx $key "$val"
        end
      else
        echo "File not found: $file"
        return 1
      end
    '';
  };

  # ════════════════════════════════════════════════════════════════════════════
  # STRESS - CPU stress test
  # ════════════════════════════════════════════════════════════════════════════
  stress = {
    description = "CPU stress test (all cores at 100%)";
    body = ''
      set -l cores (nproc --all 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 4)
      if test (count $argv) -gt 0
        echo "Starting CPU stress test on $cores cores for $argv[1] seconds..."
        stress-ng --cpu $cores --cpu-load 100 --cpu-method matrixprod --timeout "$argv[1]s"
      else
        echo "Starting CPU stress test on $cores cores (Ctrl+C to stop)..."
        stress-ng --cpu $cores --cpu-load 100 --cpu-method matrixprod
      end
    '';
  };

  # ════════════════════════════════════════════════════════════════════════════
  # STASYSMOD - Toggle StaSysMo debug mode
  # ════════════════════════════════════════════════════════════════════════════
  stasysmod = {
    description = "Toggle StaSysMo debug mode (system metrics verbose output)";
    body = ''
      if set -q STASYSMO_DEBUG
        set -e STASYSMO_DEBUG
        echo "StaSysMo debug mode: OFF"
      else
        set -gx STASYSMO_DEBUG 1
        echo "StaSysMo debug mode: ON"
        echo ""
        # Show current debug state immediately
        if command -v stasysmo-reader &>/dev/null
          stasysmo-reader
        else
          echo "(stasysmo-reader not in PATH)"
        end
      end
    '';
  };

  # ════════════════════════════════════════════════════════════════════════════
  # HOSTCOLORS - Show host color palette overview
  # ════════════════════════════════════════════════════════════════════════════
  hostcolors = {
    description = "Show infrastructure hosts with their color-coded themes";
    body = ''
      set -l reset (set_color normal)
      set -l bold (set_color -o)
      set -l dim (set_color brblack)

      # Find nixcfg directory
      set -l nixcfg_dir ""
      for dir in ~/Code/nixcfg ~/nixcfg /etc/nixos
        if test -f "$dir/modules/uzumaki/theme/theme-palettes.nix"
          set nixcfg_dir "$dir"
          break
        end
      end

      if test -z "$nixcfg_dir"
        echo "Error: Could not find nixcfg directory with theme-palettes.nix"
        return 1
      end

      set -l theme_file "$nixcfg_dir/modules/uzumaki/theme/theme-palettes.nix"

      # Get all host data with display order as JSON array
      # Order: server>workstation, cloud>home, home>play>work
      set -l json (nix eval --json --file "$theme_file" --apply \
        'p: builtins.map (host: {
          inherit host;
          color = p.palettes.''${p.hostPalette.''${host}}.gradient.primary;
          name = p.palettes.''${p.hostPalette.''${host}}.name;
          category = p.palettes.''${p.hostPalette.''${host}}.category;
          bullet = p.categoryBullets.''${p.palettes.''${p.hostPalette.''${host}}.category} or "○";
        }) p.hostDisplayOrder' 2>/dev/null)

      if test -z "$json"
        echo "Error: Failed to evaluate theme-palettes.nix"
        return 1
      end

      # Get category bullets
      set -l cat_bullets (nix eval --json --file "$theme_file" --apply 'p: p.categoryBullets' 2>/dev/null)

      echo ""
      echo "$bold╔════════════════════════════════════════════════════════════════════════╗$reset"
      echo "$bold║                    Infrastructure Host Colors                          ║$reset"
      echo "$bold╚════════════════════════════════════════════════════════════════════════╝$reset"
      echo ""

      # Process each category (in order: cloud > home > gaming > workstation)
      for category in cloud home gaming workstation
        # Get category bullet
        set -l cat_bullet (echo $cat_bullets | jq -r ".$category // \"○\"")

        # Get hosts in this category (already in display order from hostDisplayOrder)
        set -l hosts_in_cat (echo $json | jq -r ".[] | select(.category == \"$category\") | \"\(.host)|\(.color)|\(.name)\"")

        if test -n "$hosts_in_cat"
          # Get category color from first host
          set -l cat_hex (echo $json | jq -r "[.[] | select(.category == \"$category\")] | .[0].color")
          set -l cat_color (set_color "$cat_hex")

          # Category header
          set -l cat_upper (string upper $category)
          echo "  $cat_color$cat_bullet $cat_upper$reset $dim────────────────────────────────────────────────────────────$reset"

          # List hosts in category (display order preserved)
          for row in $hosts_in_cat
            set -l parts (string split "|" $row)
            set -l host $parts[1]
            set -l hex $parts[2]
            set -l name $parts[3]
            set -l c (set_color "$hex")
            printf "    $c●$reset  %-14s $c%-12s$reset\n" "$host" "$name"
          end
          echo ""
        end
      end

      echo "  $dim Colors flow through: Starship prompt → Zellij frame → Eza theme$reset"
      echo ""
    '';
  };

  # ════════════════════════════════════════════════════════════════════════════
  # HOSTSECRETS - Show runbook secrets status (wrapper for runbook-secrets.sh)
  # ════════════════════════════════════════════════════════════════════════════
  hostsecrets = {
    description = "Show runbook secrets status for all hosts (plain/encrypted)";
    body = ''
      # Find nixcfg directory - check common locations
      set -l nixcfg_dir ""
      for dir in ~/Code/nixcfg ~/nixcfg /etc/nixos
        if test -f "$dir/scripts/runbook-secrets.sh"
          set nixcfg_dir "$dir"
          break
        end
      end

      if test -z "$nixcfg_dir"
        echo "Error: Could not find nixcfg directory with runbook-secrets.sh"
        echo "Checked: ~/Code/nixcfg, ~/nixcfg, /etc/nixos"
        return 1
      end

      # Run the script with list command
      bash "$nixcfg_dir/scripts/runbook-secrets.sh" list
    '';
  };

  # ════════════════════════════════════════════════════════════════════════════
  # HELPFISH - Show custom functions & abbreviations
  # ════════════════════════════════════════════════════════════════════════════
  helpfish = {
    description = "Show custom functions & abbreviations with descriptions";
    body = ''
      set -l color_heading (set_color -o bryellow)
      set -l color_func (set_color brgreen)
      set -l color_abbr (set_color brcyan)
      set -l color_alias (set_color brmagenta)
      set -l color_dim (set_color brblack)
      set -l color_reset (set_color normal)

      # All boxes are exactly 76 chars wide (74 inside + 2 border)
      echo -e "\n$color_heading╔═══════════════════════════════════════════════════════════════════════╗"
      echo -e "║                 Custom Fish Functions & Abbreviations                 ║"
      echo -e "╚═══════════════════════════════════════════════════════════════════════╝$color_reset\n"

      # ── Functions ──
      echo -e "$color_func┌─ Functions ───────────────────────────────────────────────────────────┐$color_reset"
      @FUNCTION_LIST@
      echo -e "$color_func└───────────────────────────────────────────────────────────────────────┘$color_reset\n"

      # ── Aliases ──
      echo -e "$color_alias┌─ Aliases ─────────────────────────────────────────────────────────────┐$color_reset"
      printf " $color_alias%-10s$color_reset → %-22s $color_dim# %-24s$color_reset\n" "gitc"   "git commit"           "Commit changes"
      printf " $color_alias%-10s$color_reset → %-22s $color_dim# %-24s$color_reset\n" "gitps"  "git push"             "Push to remote"
      printf " $color_alias%-10s$color_reset → %-22s $color_dim# %-24s$color_reset\n" "gitpl"  "git pull + doctrine"  "Fleet-safe doctrine pull"
      printf " $color_alias%-10s$color_reset → %-22s $color_dim# %-24s$color_reset\n" "gitplr" "git pull + doctrine"  "Fleet-safe legacy alias"
      printf " $color_alias%-10s$color_reset → %-22s $color_dim# %-24s$color_reset\n" "gitsub" "doctrine update"       "Fleet-safe doctrine update"
      printf " $color_alias%-10s$color_reset → %-22s $color_dim# %-24s$color_reset\n" "gitpls" "git pull"             "Pull only"
      printf " $color_alias%-10s$color_reset → %-22s $color_dim# %-24s$color_reset\n" "gita"   "git add -A"           "Stage all changes"
      printf " $color_alias%-10s$color_reset → %-22s $color_dim# %-24s$color_reset\n" "gitst"  "git status"           "Show status"
      printf " $color_alias%-10s$color_reset → %-22s $color_dim# %-24s$color_reset\n" "gitd"   "git diff"             "Show diff"
      printf " $color_alias%-10s$color_reset → %-22s $color_dim# %-24s$color_reset\n" "gitds"  "git diff --staged"    "Show staged diff"
      printf " $color_alias%-10s$color_reset → %-22s $color_dim# %-24s$color_reset\n" "gitl"   "git log"              "Show log"
      printf " $color_alias%-10s$color_reset → %-22s $color_dim# %-24s$color_reset\n" "ll"     "eza -hal --icons"     "List files detailed"
      printf " $color_alias%-10s$color_reset → %-22s $color_dim# %-24s$color_reset\n" "lg"     "lazygit"              "Git TUI"
      printf " $color_alias%-10s$color_reset → %-22s $color_dim# %-24s$color_reset\n" "j"      "just"                 "Command runner"
      printf " $color_alias%-10s$color_reset → %-22s $color_dim# %-24s$color_reset\n" "duai"   "dua interactive"      "Disk usage TUI"
      echo -e "$color_alias└────────────────────────────────────────────────────────────────────────┘$color_reset\n"

      # ── Abbreviations ──
      echo -e "$color_abbr┌─ Abbreviations (type & press Space to expand) ─────────────────────────┐$color_reset"
      printf " $color_abbr%-10s$color_reset → %-22s $color_dim# %-28s$color_reset\n" "cl"      "clear"           "Clear screen"
      printf " $color_abbr%-10s$color_reset → %-22s $color_dim# %-28s$color_reset\n" "less"    "bat"             "Better pager with syntax"
      printf " $color_abbr%-10s$color_reset → %-22s $color_dim# %-28s$color_reset\n" "man"     "batman"          "Man pages with bat"
      printf " $color_abbr%-10s$color_reset → %-22s $color_dim# %-28s$color_reset\n" "du"      "dua"             "Modern disk usage"
      printf " $color_abbr%-10s$color_reset → %-22s $color_dim# %-28s$color_reset\n" "ncdu"    "dua interactive" "Disk usage TUI"
      printf " $color_abbr%-10s$color_reset → %-22s $color_dim# %-28s$color_reset\n" "df"      "duf"             "Modern df"
      printf " $color_abbr%-10s$color_reset → %-22s $color_dim# %-28s$color_reset\n" "tree"    "erd"             "Modern tree"
      printf " $color_abbr%-10s$color_reset → %-22s $color_dim# %-28s$color_reset\n" "tmux"    "zellij"          "Modern multiplexer"
      printf " $color_abbr%-10s$color_reset → %-22s $color_dim# %-28s$color_reset\n" "dig"     "dog"             "Modern DNS lookup"
      printf " $color_abbr%-10s$color_reset → %-22s $color_dim# %-28s$color_reset\n" "diff"    "difft"           "Structural diff"
      printf " $color_abbr%-10s$color_reset → %-22s $color_dim# %-28s$color_reset\n" "ping"    "pingt"           "Timestamped ping"
      printf " $color_abbr%-10s$color_reset → %-22s $color_dim# %-28s$color_reset\n" "tar"     "ouch"            "Smart archive tool"
      printf " $color_abbr%-10s$color_reset → %-22s $color_dim# %-28s$color_reset\n" "ps"      "procs"           "Modern ps"
      printf " $color_abbr%-10s$color_reset → %-22s $color_dim# %-28s$color_reset\n" "whois"   "rdap"            "Modern whois"
      printf " $color_abbr%-10s$color_reset → %-22s $color_dim# %-28s$color_reset\n" "vim"     "hx"              "Helix editor"
      printf " $color_abbr%-10s$color_reset → %-22s $color_dim# %-28s$color_reset\n" "killall" "pkill"           "Kill by name"
      printf " $color_abbr%-10s$color_reset → %-22s $color_dim# %-28s$color_reset\n" "docker-upf" "docker compose up -d" "Force recreate containers"
      echo -e "$color_abbr└────────────────────────────────────────────────────────────────────────┘$color_reset\n"

      # ── SSH Shortcuts ──
      echo -e "$color_abbr┌─ SSH Shortcuts (with zellij session) ──────────────────────────────────┐$color_reset"
      printf " $color_abbr%-10s$color_reset → %-30s $color_dim# Auto LAN→TS fallback$color_reset\n" "hsb0" "ssh hsb0 -t 'zellij attach...'"
      printf " $color_dim%-10s   %-30s %s$color_reset\n" "Explicit:" "hsb0-lan (Force LAN)" "hsb0-ts (Force Tailscale)"
      echo ""
      printf " $color_dim%-10s   Nicknames for long hostnames:$color_reset\n" ""
      printf " $color_abbr%-10s$color_reset → %-30s $color_dim# → miniserver-bp$color_reset\n" "msbp" "Office Mac Mini"
      echo -e "$color_abbr└────────────────────────────────────────────────────────────────────────┘$color_reset\n"
    '';
  };

  # ════════════════════════════════════════════════════════════════════════════
  # CCC - Clear Cursor Cache
  # ════════════════════════════════════════════════════════════════════════════
  ccc = {
    description = "Clear Cursor cache directories (macOS)";
    body = ''
      set -l paths \
        "$HOME/Library/Application Support/Cursor/CachedData" \
        "$HOME/Library/Application Support/Cursor/GPUCache" \
        "$HOME/Library/Application Support/Cursor/Service Worker" \
        "$HOME/Library/Application Support/Cursor/User/workspaceStorage"

      for p in $paths
        if test -e "$p"
          rm -rf "$p"
        end
      end

      set_color green
      echo "✅ Success – Cursor caches cleared"
      set_color normal
    '';
  };

}
