#!/usr/bin/env bash
# T136 (OPS-846): fleet servers read the private nixcfg-secrets repository with a per-host
# read-only deploy key, offered only for that repository.
# 1. The git ssh wrapper routes every spelling of a nixcfg-secrets fetch to the deploy key
#    with IdentitiesOnly, pinned known_hosts and no user ssh config; any other remote command
#    (hausnetz, ssh -G variant probe) runs plain ssh with the caller's arguments unchanged.
# 2. Every NixOS host imports the module: /etc/gitconfig core.sshCommand is the wrapper and
#    the activation script generates the key as mba, 0400, without failing activation.
set -euo pipefail
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT

# --- 1. wrapper routing, with a stub ssh that records its argv
printf '#!/usr/bin/env bash\nprintf "%%s\\n" "$@" > "%s/argv"\n' "$tmp" >"$tmp/ssh"
chmod +x "$tmp/ssh"
sed -e "s|@ssh@|$tmp/ssh|g" -e 's|@key@|/var/lib/nixcfg-secrets-access/deploy_ed25519|g' \
  -e "s|@knownHosts@|$tmp/known_hosts|g" "$repo/modules/shared/nixcfg-secrets-git-ssh.sh" >"$tmp/wrap"
chmod +x "$tmp/wrap"
if grep -q '@[a-zA-Z]*@' "$tmp/wrap"; then
  echo "T136: unsubstituted placeholder in the wrapper" >&2
  exit 1
fi

expect_key() {
  "$tmp/wrap" -o SendEnv=GIT_PROTOCOL git@github.com "$1"
  for want in "-F" "/dev/null" "-i" "/var/lib/nixcfg-secrets-access/deploy_ed25519" \
    "IdentitiesOnly=yes" "BatchMode=yes" "UserKnownHostsFile=$tmp/known_hosts" "StrictHostKeyChecking=yes"; do
    grep -Fxq -- "$want" "$tmp/argv" || {
      echo "T136: '$1' lacks $want" >&2
      exit 1
    }
  done
  [ "$(tail -n1 "$tmp/argv")" = "$1" ] || {
    echo "T136: remote command not passed last for '$1'" >&2
    exit 1
  }
}
expect_plain() {
  "$tmp/wrap" "$@"
  printf '%s\n' "$@" >"$tmp/want"
  cmp -s "$tmp/argv" "$tmp/want" || {
    echo "T136: plain ssh expected for: $*" >&2
    exit 1
  }
}
expect_key "git-upload-pack '/markus-barta/nixcfg-secrets'"
expect_key "git-upload-pack 'markus-barta/nixcfg-secrets'"
expect_key "git-upload-pack '/markus-barta/nixcfg-secrets.git'"
expect_key "git-upload-pack 'markus-barta/nixcfg-secrets.git'"
expect_plain -o SendEnv=GIT_PROTOCOL git@github.com "git-upload-pack '/inspr-at/hausnetz'"
expect_plain -o SendEnv=GIT_PROTOCOL git@github.com "git-upload-pack '/markus-barta/nixcfg-secrets-other'"
expect_plain -o SendEnv=GIT_PROTOCOL git@github.com "git-receive-pack '/markus-barta/nixcfg-secrets'"
expect_plain -G git@github.com
expect_plain git@github.com

# --- 2. every NixOS host wires it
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
import json, sys
host, d = sys.argv[1], json.loads(sys.argv[2])
def need(ok, msg):
    if not ok:
        sys.exit(f"T136 {host}: {msg}")
need(d["git"], "programs.git must be enabled so /etc/gitconfig carries core.sshCommand")
import re
m = re.search(r'^\[core\]\n(?:\t[^\n]*\n)*?\tsshCommand = "(/nix/store/[a-z0-9]{32}-nixcfg-secrets-git-ssh)"$', d["gitconfig"], re.M)
need(m is not None, "/etc/gitconfig [core] sshCommand is not the nixcfg-secrets wrapper")
need("users" in d["deps"], "activation must run after users (mba owns the key)")
a = d["act"]
for want in ["ssh-keygen -q -t ed25519", "mv -n", "chmod 0400 /var/lib/nixcfg-secrets-access/deploy_ed25519",
             "chown mba:", "|| echo \"WARNING: nixcfg-secrets-access"]:
    need(want in a, f"activation lacks {want!r}")
PY
done
echo "T136 ok: wrapper routing; $hosts wire the read-only nixcfg-secrets key"
