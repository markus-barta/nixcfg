#!/usr/bin/env bash
# NIX-514 — the Cursor CLI is one hash-pinned Nix package. Unguarded Home
# Manager harnesses install it; on guarded mbp2607 it reaches PATH only through
# the guard shims, and those, aeon-agentd and Pi's CURSOR_AGENT_PATH all run
# that same store path — no imperative
# ~/.local/share/cursor-agent copy is referenced. `just update-ai-clis` bumps
# the pin through scripts/update-cursor-agent.sh. NIX-516: $out/bin is
# wrapper.sh, which passes --disable-auto-update without moving argv[2], and
# check-auto-update.mjs fails a bump whose bundle no longer guards every
# automatic update behind that option; both are exercised here on fixtures.
set -euo pipefail

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)

fail() {
  printf 'T85 failed: %s\n' "$*" >&2
  exit 1
}

package_file="$repo_root/pkgs/cursor-agent/default.nix"
sources_file="$repo_root/pkgs/cursor-agent/sources.json"
update_script="$repo_root/scripts/update-cursor-agent.sh"
review_script="$repo_root/scripts/review-cursor-agent-bump.sh"

pinned=$(jq -er '.version' "$sources_file") || fail 'sources.json has no version'
grep -Eq '^[0-9]{4}\.[0-9]{2}\.[0-9]{2}-[0-9a-f]{7,40}$' <<<"$pinned" ||
  fail "pinned release has an unexpected format: $pinned"
jq -e '.assets["aarch64-darwin"] | .os == "darwin" and .arch == "arm64" and (.hash | startswith("sha256-"))' \
  "$sources_file" >/dev/null || fail 'aarch64-darwin asset is not pinned by sha256'
# shellcheck disable=SC2016 # Match the literal Nix interpolation contract.
grep -Fq 'https://downloads.cursor.com/lab/${version}/${asset.os}/${asset.arch}/agent-cli-package.tar.gz' "$package_file" ||
  fail 'package does not fetch the official versioned vendor tarball'
grep -Fq 'sourceProvenance = [ lib.sourceTypes.binaryNativeCode ];' "$package_file" || fail 'binary provenance is not declared'
grep -Fq 'dontFixup = true;' "$package_file" || fail 'vendor-signed binaries must stay byte-identical'
wrapper_template="$repo_root/pkgs/cursor-agent/wrapper.sh"
# shellcheck disable=SC2016 # literal Nix and bundle text, not expansions
grep -Fq 'substitute ${./wrapper.sh} "$out/bin/cursor-agent"' "$package_file" ||
  fail 'the package no longer installs wrapper.sh as bin/cursor-agent'
# shellcheck disable=SC2016 # literal Nix and bundle text, not expansions
grep -Fq '(cd "$out/share/cursor-agent" && ./node ${autoUpdateCheck}/check-auto-update.mjs)' "$package_file" ||
  fail 'installCheck no longer checks the bundle against auto-update-review.json'
grep -Fq -- '--disable-auto-update' "$wrapper_template" || fail 'wrapper.sh no longer passes --disable-auto-update'

# No Nix value may point at the imperative vendor install any more (comments
# that explain the migration are fine).
if grep -rnE '\.local/(share/cursor-agent|bin/(cursor-agent|agent)\b)' \
  "$repo_root/hosts" "$repo_root/modules" "$repo_root/lib" --include='*.nix' |
  grep -vE '^[^:]+:[0-9]+:[[:space:]]*#'; then
  fail 'a Nix file still references the imperative Cursor install'
fi

package_version=$(cd "$repo_root" && nix eval --raw '.#packages.aarch64-darwin.cursor-agent.version')
[ "$package_version" = "$pinned" ] || fail "evaluated package version $package_version != pin $pinned"
package_out=$(cd "$repo_root" && nix eval --raw '.#packages.aarch64-darwin.cursor-agent.outPath')
cursor_exe="$package_out/bin/cursor-agent"

# Unguarded hosts get the package on PATH. On a guarded host the shadow-bin
# launchers own `cursor-agent`/`agent`, and the package must stay OUT of the
# profile: a fish login shell resolves ~/.nix-profile/bin ahead of the guard
# directory (the first NIX-514 switch exposed Cursor unguarded exactly so).
for home in 'markus@mbp2607' 'mba@mbp2606' 'mailina@mbp2606'; do
  packages=$(cd "$repo_root" && nix eval --json ".#homeConfigurations.\"$home\".config.home.packages")
  in_profile=$(printf '%s' "$packages" | jq --arg p "$package_out" 'index($p) != null')
  guarded=$(cd "$repo_root" && nix eval --json ".#homeConfigurations.\"$home\".config.uzumaki.agentBrowserGuard.nativePrograms" |
    jq 'has("cursor-agent") or has("agent")')
  if [ "$guarded" = true ]; then
    [ "$in_profile" = false ] || fail "$home installs Cursor into the profile, ahead of its guard launcher"
  else
    [ "$in_profile" = true ] || fail "$home does not install the pinned Cursor package"
  fi
  cursor_env=$(cd "$repo_root" && nix eval --raw ".#homeConfigurations.\"$home\".config.home.sessionVariables.CURSOR_AGENT_PATH")
  [ "$cursor_env" = "$cursor_exe" ] || fail "$home CURSOR_AGENT_PATH is not the pinned package: $cursor_env"
done

guard=$(cd "$repo_root" && nix eval --json '.#homeConfigurations."markus@mbp2607".config.uzumaki.agentBrowserGuard.nativePrograms')
# NIX-522: each name execs its own entry point, so `agent` keeps its name.
for name in cursor-agent agent; do
  target=$(printf '%s' "$guard" | jq -er --arg n "$name" '.[$n]') || fail "guard shim $name is missing"
  [ "$target" = "$package_out/bin/$name" ] || fail "guard shim $name does not exec the pinned package's bin/$name: $target"
done
agentd_cursor=$(cd "$repo_root" && nix eval --raw '.#homeConfigurations."markus@mbp2607".config.uzumaki.aeon.agentd.cursorPath')
[ "$agentd_cursor" = "$cursor_exe" ] || fail "aeon-agentd cursorPath is not the pinned package: $agentd_cursor"
grep -Fq 'fish login shells resolve ahead of the guard launcher' "$repo_root/modules/uzumaki/agent-browser-guard.nix" ||
  fail 'the guard no longer asserts that launcher names stay out of home.packages'

# The update step: offline --check against installer fixtures, never a write.
[ -x "$update_script" ] || fail 'update script is not executable'
grep -Fq -- '-./scripts/update-cursor-agent.sh' "$repo_root/justfile" ||
  fail 'just update-ai-clis does not run the Cursor pin step (error-tolerant)'
fixture_dir=$(mktemp -d "${TMPDIR:-/tmp}/t85.XXXXXX")
trap 'rm -rf "$fixture_dir"' EXIT

# NIX-516 — the auto-update check compares the exact bytes of the updater and
# option code with a review. A fixture bundle in the vendor's shape is
# reviewed with review-auto-update.mjs; an identical rebuild passes, while a
# rebuild that only renames minified names and every counterexample from the
# PR 682 reviews, applied to the same bundle, fail until reviewed again.
node_bin=$(command -v node || true)
if [ -z "$node_bin" ]; then
  node_bin="$(cd "$repo_root" && nix build --no-link --print-out-paths --inputs-from . nixpkgs#nodejs)/bin/node"
fi
tool_dir="$fixture_dir/tool"
mkdir -p "$tool_dir"
cp "$repo_root/pkgs/cursor-agent/auto-update-scan.mjs" "$repo_root/pkgs/cursor-agent/check-auto-update.mjs" \
  "$repo_root/pkgs/cursor-agent/review-auto-update.mjs" "$tool_dir/"
# shellcheck disable=SC2016 # literal bundle text, not expansions
option_line='addOption(new f.c$("--disable-auto-update","Disable auto-updates").default(!1).hideHelp())'
update_module='"./src/commands/update-core.ts"(e,t,n){n.d(t,{shouldDoUpdate:()=>p,updateCursorAgent:()=>m});function m(e){let m=!1;return m=!0,{success:m}}function p(){const expectedRelease="2026.09.15-d2fe57e";return 1}}'
forward='const run={localAgentMaxRetries:de,disableAutoUpdate:o.disableAutoUpdate,excludeWorkspaceContext:o.excludeWorkspaceContext,conversationHistory:Ge,singleTurn:o.singleTurn,backgroundShellTimeoutMs:void 0,padding:"so the guard below has its own window, as in the bundle, where they are 760 kB apart........................................................................................................................................................................................................................................"}'
guarded='yo=o.configProvider.get(),null!==(tt=o.disableAutoUpdate)&&void 0!==tt&&tt||"static"===yo.channel||setTimeout((()=>{(0,D.updateCursorAgent)({dashboardClient:Rn,showProgress:!1,channel:yo.channel,isAutoUpdate:!0,product:"agent-cli"})}),2e3)'
explicit='yield(0,o.updateCursorAgent)({dashboardClient:e,showProgress:!0,channel:i.channel,isAutoUpdate:!1,product:t})'
chat="$forward;$guarded;$explicit"
bundle_case() { # <name> <index.js> <chat.js> <update module>: writes a fixture bundle, prints its directory
  mkdir -p "$fixture_dir/bundle-$1"
  printf '%s\n' "$2" >"$fixture_dir/bundle-$1/index.js"
  printf '%s\n' "$3" >"$fixture_dir/bundle-$1/7470.index.js"
  printf '%s\n' "$4" >"$fixture_dir/bundle-$1/5211.index.js"
  printf '%s\n' "$fixture_dir/bundle-$1"
}
check_bundle() { (cd "$1" && "$node_bin" "$tool_dir/check-auto-update.mjs"); }
reviewed=$(bundle_case reviewed "$option_line" "$chat" "$update_module")
(cd "$reviewed" && "$node_bin" "$tool_dir/review-auto-update.mjs" >"$tool_dir/auto-update-review.json" 2>/dev/null)
check_bundle "$reviewed" >/dev/null || fail 'auto-update check rejects the bundle it reviewed'
identical=$(bundle_case identical "$option_line" "$chat" "$update_module")
check_bundle "$identical" >/dev/null ||
  fail 'auto-update check rejects an identical rebuild'
expect_rejected() { # <name> <reason> <chat.js> [<update module>] [<index.js>]
  if check_bundle "$(bundle_case "$1" "${5-$option_line}" "$3" "${4-$update_module}")" >/dev/null 2>&1; then
    fail "auto-update check accepts $2"
  fi
}
expect_rejected forwarding 'a chat run that no longer forwards the option' "${chat/disableAutoUpdate:o.disableAutoUpdate/disableAutoUpdate:!1}"
# shellcheck disable=SC2016 # literal bundle text, not expansions
expect_rejected option-default 'an option definition that changed' "$chat" "$update_module" \
  'addOption(new f.c$("--disable-auto-update","Disable auto-updates").default(!0).hideHelp())'
expect_rejected other-module 'the guard reading another module' "$forward;${guarded//o./w.};$explicit"
expect_rejected string-literal 'a changed string literal' "${chat//agent-cli/agent-cla}"
expect_rejected property 'a changed property in the updater module' "$chat" "${update_module/n.d(t,/n.x(t,}"
expect_rejected inverted 'an inverted guard' "${chat/&&tt||/&&!tt||}"
expect_rejected negated 'a negated guard' "${chat/,null!==/,!null!==}"
expect_rejected other-variable 'a guard that tests another variable' "${chat/&&tt||/&&uu||}"
expect_rejected no-automatic 'a bundle without its automatic update' "$forward;$explicit"
expect_rejected direct-call 'an added ungated direct call' "$chat;q.updateCursorAgent({isAutoUpdate:!0})"
expect_rejected variable-argument 'a call without an object literal' "$forward;$guarded;(0,o.updateCursorAgent)(options)"
string_trick='yield(0,o.updateCursorAgent)({dashboardClient:e,showProgress:!0,channel:i.channel,isAutoUpdate:!1,x:"})"}&&{isAutoUpdate:!0})'
expect_rejected string-trick 'a string that closes the literal early' "$forward;$guarded;$string_trick"
expect_rejected spread 'a spread argument' "$forward;$guarded;${explicit/product:t/...options}"
expect_rejected duplicate-key 'a duplicated isAutoUpdate' "$forward;$guarded;${explicit/product:t/isAutoUpdate:!0}"
expect_rejected optional-call 'an optional call' "$chat;q.updateCursorAgent?.({isAutoUpdate:!1})"
expect_rejected computed-call 'a computed call' "$chat;q[\"updateCursorAgent\"]({isAutoUpdate:!1})"
expect_rejected alias 'an alias' "$chat;const f=q.updateCursorAgent;f({isAutoUpdate:!0})"
for invocation in 'm({isAutoUpdate:!0})' '(0,m)({isAutoUpdate:!0})' '((m))({isAutoUpdate:!0})' '(0,m)?.({isAutoUpdate:!0})' 'm.call?.(null,{isAutoUpdate:!0})' 'new m({isAutoUpdate:!0})'; do
  expect_rejected "local-$invocation" "the local binding invoked as $invocation" "$chat" "${update_module/return 1/return $invocation}"
done
expect_rejected no-export 'a bundle without the updater module' "$chat" 'var nothing=1'
# shellcheck disable=SC2016 # literal bundle text, not expansions
expect_rejected no-option 'a bundle without the option' "$chat" "$update_module" 'addOption(new f.c$("--endless-retries"))'
expect_rejected two-options 'a duplicated option definition' "$chat" "$update_module" "$option_line;$option_line"

# NIX-525 - cursor-review compares two complete scan outputs outside the repo.
# Its report pairs renamed regions by kind and nearest word diff, while a
# version-only update-core change stays distinguishable from a logic change.
[ -x "$review_script" ] || fail 'cursor review script is not executable'
review_status_before=$(cd "$repo_root" && git status --porcelain)
renamed_module='"./src/commands/update-core.ts"(a,b,c){c.d(b,{shouldDoUpdate:()=>w,updateCursorAgent:()=>k});function k(a){let k=!1;return k=!0,{success:k}}function w(){const expectedRelease="2026.09.15-d2fe57e";return 1}}'
renamed=$(bundle_case renamed "$option_line" "${chat//tt/uu}" "$renamed_module")
if check_bundle "$renamed" >/dev/null 2>&1; then
  fail 'auto-update check accepts a rebuild that only renames minified names before review'
fi
version_only_module=${update_module/2026.09.15-d2fe57e/2026.09.18-9a7762b}
version_only=$(bundle_case version-only "$option_line" "$chat" "$version_only_module")
logic_change=$(bundle_case logic-change "$option_line" "${chat/disableAutoUpdate:o.disableAutoUpdate/disableAutoUpdate:!1}" "$update_module")

review_fixture() { # <name> <old bundle> <new bundle>: prints the report directory
  local name=$1 old_bundle=$2 new_bundle=$3 output=$fixture_dir/cursor-review-$1
  "$review_script" --from-bundles "$old_bundle" "$new_bundle" \
    --old-version 2026.09.15-d2fe57e --new-version 2026.09.18-9a7762b --out "$output" \
    >"$fixture_dir/cursor-review-$name.out"
  [ -f "$output/report.md" ] || fail "cursor review $name did not write report.md"
  [ -f "$output/regions-old.txt" ] || fail "cursor review $name did not write regions-old.txt"
  [ -f "$output/regions-new.txt" ] || fail "cursor review $name did not write regions-new.txt"
  [ -f "$output/hashes-new.json" ] || fail "cursor review $name did not write hashes-new.json"
  [ -f "$output/candidate-review.json" ] || fail "cursor review $name did not write candidate-review.json"
  printf '%s\n' "$output"
}

identical_review=$(review_fixture identical "$reviewed" "$identical")
identical_regions=$(jq '[.occurrences[], .modules[]] | add' "$identical_review/hashes-new.json")
identical_matches=$(grep -c 'status: identical' "$identical_review/report.md" || true)
[ "$identical_matches" = "$identical_regions" ] || fail 'identical cursor review did not mark every region identical'
jq -en --slurpfile candidate "$identical_review/candidate-review.json" \
  --slurpfile reviewed "$tool_dir/auto-update-review.json" \
  '$candidate[0].occurrences == $reviewed[0].occurrences and $candidate[0].modules == $reviewed[0].modules' \
  >/dev/null || fail 'identical cursor review candidate hashes differ from the reviewed hashes'

renamed_review=$(review_fixture renamed "$reviewed" "$renamed")
grep -Fq 'status: changed' "$renamed_review/report.md" || fail 'renamed cursor review did not report a changed region'
grep -Fq '```diff' "$renamed_review/report.md" || fail 'renamed cursor review did not include a word diff'
if grep -E '^(diff --git |--- |\+\+\+ )' "$renamed_review/report.md" | grep -F "$fixture_dir"; then
  fail 'cursor review word-diff headers contain the temporary output root'
fi
grep -Fq 'version literals only: false' "$renamed_review/report.md" ||
  fail 'renamed cursor review did not distinguish a changed update-core module'
if grep -Fq 'version literals only: true' "$renamed_review/report.md"; then
  fail 'renamed cursor review calls a changed update-core module version-only'
fi

version_only_review=$(review_fixture version-only "$reviewed" "$version_only")
grep -Fq 'version literals only: true (1 old-version literals)' "$version_only_review/report.md" ||
  fail 'version-only cursor review did not identify the update-core module'

logic_change_review=$(review_fixture logic-change "$reviewed" "$logic_change")
if ! awk '
  /^### / { in_region = /\(disableAutoUpdate\)/ }
  in_region && /status: changed/ { changed = 1 }
  END { exit !changed }
' "$logic_change_review/report.md"; then
  fail 'logic-change cursor review did not report the forwarding mutation'
fi
if "$review_script" --from-bundles "$reviewed" >"$fixture_dir/cursor-review-bad-usage.out" 2>&1; then
  fail 'cursor review accepts incomplete offline usage'
fi
review_status_after=$(cd "$repo_root" && git status --porcelain)
[ "$review_status_after" = "$review_status_before" ] || fail 'cursor review wrote inside the repository'

# OPS-1052: the updater and Grok switch now have minified exports. Neither
# the exported bodies nor an extra alias call need contain a flag name.
core='"./src/commands/update-core.ts"(e,t,n){n.d(t,{NB:()=>f});function f(){return 1}},'
switch='"./src/commands/update.ts"(e,t,n){n.d(t,{S:()=>h});function h(){return 2}},'
startup='"./src/agent-host-switch/startup.ts"(e,t,n){function g(){return 3}}'
caller='"./src/run-agent.tsx"(e,t,n){const y=n("./src/commands/update-core.ts"),l=n("./src/commands/update.ts");if(false){l.S();y.NB()}}'
minified=$(bundle_case minified "$option_line" "$caller" "$core$switch$startup")
(cd "$minified" && "$node_bin" "$tool_dir/review-auto-update.mjs" >"$tool_dir/auto-update-review.json" 2>/dev/null)
check_bundle "$minified" >/dev/null || fail 'reviewed minified exports were rejected'
expect_rejected minified-core 'a changed minified Cursor updater' "$caller" "${core/return 1/return f()}$switch$startup"
expect_rejected minified-switch 'a changed background switch' "$caller" "$core${switch/return 2/return h()}$startup"
expect_rejected startup 'a changed startup module' "$caller" "$core$switch${startup/return 3/return g()}"
expect_rejected caller 'an unguarded minified call' "${caller/if(false)/y.NB();if(false)}" "$core$switch$startup"
for path in commands/install-core-posix agent-host-switch/switch-back agent-host-switch/command-names; do
  direct_import="\"./src/extra.ts\"(e,t,n){n(\"./src/$path.ts\")}"
  expect_rejected "${path##*/}" "a new direct import of $path.ts" "$direct_import,$caller" "$core$switch$startup"
done

# NIX-516 — the wrapper keeps argv[2] and each name. Fake launchers print
# their name and arguments.
mkdir -p "$fixture_dir/libexec" "$fixture_dir/bin"
for name in cursor-agent agent; do
  # shellcheck disable=SC2016 # literal Nix and bundle text, not expansions
  printf '#!/usr/bin/env bash\nIFS="|"; printf "%%s|%%s\\n" "${0##*/}" "$*"\n' >"$fixture_dir/libexec/$name"
  chmod +x "$fixture_dir/libexec/$name"
done
sed -e "s#@shell@#$(command -v bash)#" -e "s#@libexec@#$fixture_dir/libexec#" "$wrapper_template" >"$fixture_dir/bin/cursor-agent"
chmod +x "$fixture_dir/bin/cursor-agent"
ln -s cursor-agent "$fixture_dir/bin/agent"
expect_argv() { # <expected> <name> [args...]
  local expected=$1 name=$2 got
  shift 2
  got=$("$fixture_dir/bin/$name" "$@")
  [ "$got" = "$expected" ] || fail "wrapper: $name $* -> $got, expected $expected"
}
# The flag goes first where argv[2] is absent or an option.
expect_argv 'cursor-agent|--disable-auto-update' cursor-agent
expect_argv 'cursor-agent|--disable-auto-update|--print|--output-format|stream-json|hi there' cursor-agent --print --output-format stream-json 'hi there'
expect_argv 'cursor-agent|--disable-auto-update|--model|gpt|acp' cursor-agent --model gpt acp
expect_argv 'agent|--disable-auto-update|-p|hi' agent -p hi
# OPS-1052: never let the vendor launcher run the signed worker or fetch it.
expect_refusal() {
  local error
  if error=$("$@" 2>&1 >"$fixture_dir/stdout"); then
    fail "wrapper accepted $*"
  fi
  [ ! -s "$fixture_dir/stdout" ] && [[ $error == *--computer-use*OPS-1052* && $error != *$'\n'* ]] ||
    fail "expected a one-line OPS-1052 refusal on stderr for $*, got: $error"
}
expect_refusal "$fixture_dir/bin/cursor-agent" worker start --computer-use
expect_refusal "$fixture_dir/bin/agent" --model gpt worker --computer-use start
expect_argv 'agent|worker|start|--no-computer-use' agent worker start --no-computer-use
expect_argv 'cursor-agent|explain worker start --computer-use' cursor-agent 'explain worker start --computer-use'
expect_argv 'agent|--disable-auto-update|--|worker|start|--computer-use' agent -- worker start --computer-use
# These commands have no raw parser reads and take it after their name.
expect_argv 'cursor-agent|resume|--disable-auto-update|chat-1' cursor-agent resume chat-1
expect_argv 'agent|ls|--disable-auto-update' agent ls
expect_argv 'cursor-agent|sandbox|--disable-auto-update|run' cursor-agent sandbox run
# Words the raw parsers read, prompts and unknown words pass unchanged.
for words in 'persist|list' 'persist|--help' 'persist|attach|s1' 'acp' 'agent|acp' 'help|bedrock' 'bedrock|--help' 'fix the bug' '--cursor-persist-restore|0123456789abcdef0123456789abcdef|s1' 'update' 'models'; do
  IFS='|' read -r -a argv <<<"$words"
  expect_argv "cursor-agent|$words" cursor-agent "${argv[@]}"
done
before=$(shasum -a 256 "$sources_file")
# Mimics the vendor installer line; ${OS}/${ARCH} stay literal like upstream.
installer_fixture() {
  # shellcheck disable=SC2016 # literal installer text, not an expansion
  printf 'DOWNLOAD_URL="https://downloads.cursor.com/lab/%s/${OS}/${ARCH}/agent-cli-package.tar.gz"\n' "$1"
}
installer_fixture "$pinned" >"$fixture_dir/current.sh"
installer_fixture 2099.01.01-abcdef1 >"$fixture_dir/newer.sh"
printf 'echo nothing to see\n' >"$fixture_dir/broken.sh"
CURSOR_INSTALL_URL="file://$fixture_dir/current.sh" "$update_script" --check | grep -F "pin $pinned is current" >/dev/null ||
  fail '--check does not report a current pin'
if CURSOR_INSTALL_URL="file://$fixture_dir/newer.sh" "$update_script" --check >"$fixture_dir/out" 2>&1; then
  fail '--check exits 0 although the vendor release is newer'
fi
grep -Fq 'is behind vendor 2099.01.01-abcdef1' "$fixture_dir/out" || fail '--check does not name the newer release'
if CURSOR_INSTALL_URL="file://$fixture_dir/broken.sh" "$update_script" --check >"$fixture_dir/out" 2>&1; then
  fail '--check accepts an installer without a release'
fi
if CURSOR_INSTALL_URL="file://$fixture_dir/newer.sh" "$update_script" >"$fixture_dir/out" 2>&1; then
  fail 'test hooks must be refused outside --check'
fi
[ "$(shasum -a 256 "$sources_file")" = "$before" ] || fail 'the update script wrote sources.json during checks'

current_system=$(nix eval --impure --raw --expr builtins.currentSystem)
if [ "$current_system" = aarch64-darwin ]; then
  cd "$repo_root"
  nix build '.#packages.aarch64-darwin.cursor-agent' --no-link
  # A pre-existing Grok agent link triggers reconciliation even on --version
  # upstream. It must not recreate Cursor's install root or a switch record.
  export HOME="$fixture_dir/home"
  export GROK_HOME="$HOME/.grok" CURSOR_CONFIG_DIR="$HOME/.cursor" CURSOR_DATA_DIR="$HOME/.cursor"
  export AGENT_CLI_CREDENTIAL_STORE=file
  mkdir -p "$HOME/.local/bin" "$GROK_HOME/bin" "$GROK_HOME/downloads"
  touch "$GROK_HOME/downloads/agent-host-1.0.82-macos-aarch64"
  ln -s "$GROK_HOME/downloads/agent-host-1.0.82-macos-aarch64" "$GROK_HOME/bin/agent-host"
  ln -s "$GROK_HOME/bin/agent-host" "$HOME/.local/bin/agent"
  [ "$("$cursor_exe" --version)" = "$pinned" ] || fail 'realised cursor-agent version mismatch'
  [ "$("$package_out/bin/agent" --version)" = "$pinned" ] || fail 'realised agent alias version mismatch'
  for sea in cursor-agent-worker-sea cursor-agent-sea; do
    [ ! -e "$package_out/share/cursor-agent/$sea" ] || fail "unpatched $sea installed"
  done
  # A missing override prevents a real signed CLI download if the guard regresses.
  export CURSOR_AGENT_SIGNED_CLI="$fixture_dir/missing-sea"
  expect_refusal "$cursor_exe" worker start --computer-use
  expect_refusal "$package_out/libexec/cursor-agent/agent" worker --computer-use start
  [ ! -e "$HOME/.local/share/cursor-agent" ] || fail 'startup created an imperative install root'
  [ ! -e "$CURSOR_CONFIG_DIR/grok-switch.json" ] || fail 'startup reconciled a Grok switch'
  grep -Fq ',false&&!r.disableAutoUpdate&&"static"!==nr.channel' "$package_out/share/cursor-agent/"*.index.js ||
    fail 'the chat timer must stay disabled even when argv cannot carry the flag'
  grep -Fq -- '--disable-auto-update' "$cursor_exe" || fail 'realised wrapper does not pass --disable-auto-update'
  [ "$(readlink "$package_out/bin/agent")" = cursor-agent ] || fail 'agent alias bypasses the wrapper'
  for name in cursor-agent agent; do
    [ "$(readlink "$package_out/libexec/cursor-agent/$name")" = ../../share/cursor-agent/cursor-agent ] ||
      fail "libexec link $name does not reach the vendor launcher"
  done
  (cd "$package_out/share/cursor-agent" && ./node "$repo_root/pkgs/cursor-agent/check-auto-update.mjs") >/dev/null ||
    fail 'realised bundle does not match the auto-update review'
  codesign --verify --strict "$package_out/share/cursor-agent/node" || fail 'vendor node signature broken in the store'
  codesign --verify --strict "$package_out/share/cursor-agent/cursorsandbox" || fail 'vendor sandbox helper signature broken in the store'
fi

printf 'T85 passed: Cursor CLI %s is one pinned package for every harness and consumer\n' "$pinned"
