#!/usr/bin/env bash
# T136 (OPS-846): fleet servers read the private nixcfg-secrets repository with a per-host
# read-only deploy key, offered only for that repository on git@github.com.
# 1. git ssh wrapper: every spelling of a nixcfg-secrets fetch from git@github.com gets the
#    key (IdentityFile + IdentitiesOnly), only the pinned host key and no user ssh config,
#    and a missing key refuses instead of falling back to default identities; any other
#    destination or remote command (hausnetz, look-alike repo, receive-pack, ssh -G probe)
#    runs plain ssh with the caller's arguments unchanged.
# 2. Key setup script (run as the current user in a temp dir): fresh key 0400 + public half
#    0444 derived from it; idempotent; a stale or orphaned .pub is re-derived; a lost private
#    key is regenerated with a matching .pub; a failing ssh-keygen stops the run (errexit)
#    with no key installed.
# 3. Every NixOS host renders /etc/gitconfig core.sshCommand = the wrapper and runs the
#    setup from activation after users, as a warning-only step.
set -euo pipefail
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
tmp=$(mktemp -d)
# Never rm -rf (kernel rule): trash the temp dir; on a runner without trash it stays in
# the job's temp space. || true keeps the test's own exit status.
trap 'chmod -R u+w "$tmp" 2>/dev/null; trash "$tmp" >/dev/null 2>&1 || true' EXIT
fail() {
  echo "T136: $*" >&2
  exit 1
}

# --- 1. wrapper routing, with a stub ssh that records its argv
printf '#!/usr/bin/env bash\nprintf "%%s\\n" "$@" > "%s/argv"\n' "$tmp" >"$tmp/ssh"
chmod +x "$tmp/ssh"
touch "$tmp/deploy_key"
sed -e "s|@ssh@|$tmp/ssh|g" -e "s|@key@|$tmp/deploy_key|g" \
  -e "s|@knownHosts@|$tmp/known_hosts|g" "$repo/modules/shared/nixcfg-secrets-git-ssh.sh" >"$tmp/wrap"
chmod +x "$tmp/wrap"
grep -q '@[a-zA-Z]*@' "$tmp/wrap" && fail "unsubstituted placeholder in the wrapper"

expect_key() {
  "$tmp/wrap" -o SendEnv=GIT_PROTOCOL git@github.com "$1"
  for want in "-F" "/dev/null" "IdentityFile=$tmp/deploy_key" "IdentitiesOnly=yes" \
    "BatchMode=yes" "UserKnownHostsFile=$tmp/known_hosts" "GlobalKnownHostsFile=/dev/null" "StrictHostKeyChecking=yes"; do
    grep -Fxq -- "$want" "$tmp/argv" || fail "'$1' lacks $want"
  done
  [ "$(tail -n1 "$tmp/argv")" = "$1" ] || fail "remote command not passed last for '$1'"
  [ "$(tail -n2 "$tmp/argv" | head -n1)" = "git@github.com" ] || fail "destination not kept for '$1'"
}
expect_plain() {
  "$tmp/wrap" "$@"
  printf '%s\n' "$@" >"$tmp/want"
  cmp -s "$tmp/argv" "$tmp/want" || fail "plain ssh expected for: $*"
}
expect_key "git-upload-pack '/markus-barta/nixcfg-secrets'"
expect_key "git-upload-pack 'markus-barta/nixcfg-secrets'"
expect_key "git-upload-pack '/markus-barta/nixcfg-secrets.git'"
expect_key "git-upload-pack 'markus-barta/nixcfg-secrets.git'"
expect_plain -o SendEnv=GIT_PROTOCOL git@github.com "git-upload-pack '/inspr-at/hausnetz'"
expect_plain -o SendEnv=GIT_PROTOCOL git@github.com "git-upload-pack '/markus-barta/nixcfg-secrets-other'"
expect_plain -o SendEnv=GIT_PROTOCOL git@github.com "git-receive-pack '/markus-barta/nixcfg-secrets'"
expect_plain -o SendEnv=GIT_PROTOCOL git@example.org "git-upload-pack '/markus-barta/nixcfg-secrets'"
expect_plain -o SendEnv=GIT_PROTOCOL -p 22 mba@github.com "git-upload-pack '/markus-barta/nixcfg-secrets'"
# A missing key must refuse, never fall back to the caller's default identities.
mv "$tmp/deploy_key" "$tmp/deploy_key.away"
rm -f "$tmp/argv"
if "$tmp/wrap" -o SendEnv=GIT_PROTOCOL git@github.com "git-upload-pack '/markus-barta/nixcfg-secrets'" 2>/dev/null; then
  fail "wrapper succeeded without a deploy key"
fi
[ ! -e "$tmp/argv" ] || fail "wrapper ran ssh without a deploy key"
mv "$tmp/deploy_key.away" "$tmp/deploy_key"
expect_plain -G git@github.com
expect_plain git@github.com

# --- 2. key setup, as the current user in a temp state dir
state="$tmp/state"
sed -e "s|@stateDir@|$state|g" -e "s|@owner@|$(id -un)|g" -e 's|@sshKeygen@|ssh-keygen|g' \
  -e 's|@comment@|t136|g' "$repo/modules/shared/nixcfg-secrets-access-setup.sh" >"$tmp/setup"
chmod +x "$tmp/setup"
grep -q '@[a-zA-Z]*@' "$tmp/setup" && fail "unsubstituted placeholder in the setup script"
mode() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1"; }
pair_ok() {
  [ "$(mode "$state/deploy_ed25519")" = 400 ] || fail "$1: private key mode $(mode "$state/deploy_ed25519")"
  [ "$(mode "$state/deploy_ed25519.pub")" = 444 ] || fail "$1: public key mode"
  [ "$(ssh-keygen -y -f "$state/deploy_ed25519" | cut -d' ' -f1-2)" = "$(cut -d' ' -f1-2 "$state/deploy_ed25519.pub")" ] ||
    fail "$1: public half does not match the private key"
}
"$tmp/setup"
pair_ok "fresh"
first=$(cksum <"$state/deploy_ed25519")
"$tmp/setup"
pair_ok "rerun"
[ "$(cksum <"$state/deploy_ed25519")" = "$first" ] || fail "rerun replaced an existing key"
ssh-keygen -q -t ed25519 -N "" -f "$tmp/other"
chmod 0644 "$state/deploy_ed25519.pub" && cp "$tmp/other.pub" "$state/deploy_ed25519.pub"
"$tmp/setup"
pair_ok "stale .pub"
chmod u+w "$state/deploy_ed25519" && rm -f "$state/deploy_ed25519"
"$tmp/setup"
pair_ok "lost private key"
[ "$(cksum <"$state/deploy_ed25519")" != "$first" ] || fail "lost key not regenerated"
# errexit holds: a failing ssh-keygen stops the run before anything is installed.
sed -e "s|@stateDir@|$tmp/state2|g" -e "s|@owner@|$(id -un)|g" -e 's|@sshKeygen@|false|g' \
  -e 's|@comment@|t136|g' "$repo/modules/shared/nixcfg-secrets-access-setup.sh" >"$tmp/setup-fail"
chmod +x "$tmp/setup-fail"
if "$tmp/setup-fail" 2>/dev/null; then fail "setup succeeded although ssh-keygen failed"; fi
[ ! -e "$tmp/state2/deploy_ed25519" ] && [ ! -e "$tmp/state2/deploy_ed25519.pub" ] ||
  fail "a failed setup left a key behind"
[ ! -e /key ] && [ ! -e /key.pub ] || fail "setup wrote outside the state dir"

# --- 3. every NixOS host wires it
hosts=$(nix eval --raw "$repo#nixosConfigurations" --apply 'h: builtins.concatStringsSep " " (builtins.attrNames h)')
for host in $hosts; do
  out=$(nix eval --json "$repo#nixosConfigurations.$host.config" --apply '
    c: {
      gitconfig = c.environment.etc.gitconfig.text or "";
      git = c.programs.git.enable;
      act = c.system.activationScripts.nixcfgSecretsAccess.text or "";
      deps = c.system.activationScripts.nixcfgSecretsAccess.deps or [ ];
    }')
  python3 - "$host" "$out" <<'PY'
import json, re, sys
host, d = sys.argv[1], json.loads(sys.argv[2])
def need(ok, msg):
    if not ok:
        sys.exit(f"T136 {host}: {msg}")
need(d["git"], "programs.git must be enabled so /etc/gitconfig carries core.sshCommand")
m = re.search(r'^\[core\]\n(?:\t[^\n]*\n)*?\tsshCommand = "(/nix/store/[a-z0-9]{32}-nixcfg-secrets-git-ssh)"$', d["gitconfig"], re.M)
need(m is not None, "/etc/gitconfig [core] sshCommand is not the nixcfg-secrets wrapper")
need("users" in d["deps"], "activation must run after users (mba owns the key)")
need(re.search(r'/nix/store/[a-z0-9]{32}-nixcfg-secrets-access-setup', d["act"]) is not None, "activation does not run the setup script")
need('|| echo "WARNING: nixcfg-secrets-access' in d["act"], "setup failure must only warn")
PY
done
echo "T136 ok: wrapper routing, key setup cases; $hosts wire the read-only nixcfg-secrets key"
