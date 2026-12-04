#!/usr/bin/env bash
#
# T19: Agenix Secret Management - Automated Test
# Tests that agenix is properly configured for encrypted secret management
#

set -euo pipefail

# Configuration
HOST="${HSB8_HOST:-192.168.1.100}"
SSH_USER="${HSB8_USER:-mba}"

# Colors
GREEN='\033[0;32m'
RED='\033[0;31m'
NC='\033[0m' # No Color

echo "=== T19: Agenix Secret Management Test ==="
echo "Host: $HOST"
echo

# Test 1: Agenix CLI available
echo -n "Test 1: Agenix CLI available... "
# shellcheck disable=SC2029
if ssh "$SSH_USER@$HOST" 'which agenix' &>/dev/null; then
  echo -e "${GREEN}✅ PASS${NC}"
else
  echo -e "${RED}❌ FAIL${NC}"
  exit 1
fi

# Test 2: rage encryption tool available
echo -n "Test 2: rage encryption tool available... "
# shellcheck disable=SC2029
if ssh "$SSH_USER@$HOST" 'which rage' &>/dev/null; then
  echo -e "${GREEN}✅ PASS${NC}"
else
  echo -e "${RED}❌ FAIL${NC}"
  exit 1
fi

# OPS-846: the ciphertexts and rules live in the private nixcfg-secrets input. The host
# reads it with its own read-only deploy key (or a copy already in its store), from a
# nixcfg checkout at or after the input's introduction (#1463).
# shellcheck disable=SC2016 # expanded on the host
SECRETS_DIR_CMD='r=~/Code/nixcfg; [ -d "$r" ] || r=~/nixcfg; nix eval --raw --no-update-lock-file "$r#commonArgs.secretsDir"'
# The fleet login shell is fish: run bash explicitly, quoted for both shells.
sq() { printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"; }
# shellcheck disable=SC2029 # the quoted command is meant to expand on the host
on_host_bash() { ssh "$SSH_USER@$HOST" "bash -c $(sq "$1")"; }

# Test 3: Secret wired into the running system
echo -n "Test 3: Secret wired into the running system... "
# shellcheck disable=SC2029
if ssh "$SSH_USER@$HOST" 'grep -q -- "-static-leases-hsb8.age" /run/current-system/activate' &>/dev/null; then
  echo -e "${GREEN}✅ PASS${NC}"
else
  echo -e "${RED}❌ FAIL${NC}"
  exit 1
fi

# Test 4: hsb8 host key in secrets.nix
echo -n "Test 4: hsb8 host key configured... "
# shellcheck disable=SC2029
if on_host_bash "d=\$($SECRETS_DIR_CMD) && grep -q 'hsb8 =' \"\$d/secrets.nix\"" &>/dev/null; then
  echo -e "${GREEN}✅ PASS${NC}"
else
  echo -e "${RED}❌ FAIL${NC}"
  exit 1
fi

# Test 5: Static leases reference in secrets.nix
echo -n "Test 5: Static leases configured in secrets.nix... "
# shellcheck disable=SC2029
if on_host_bash "d=\$($SECRETS_DIR_CMD) && grep -q 'static-leases-hsb8.age' \"\$d/secrets.nix\"" &>/dev/null; then
  echo -e "${GREEN}✅ PASS${NC}"
else
  echo -e "${RED}❌ FAIL${NC}"
  exit 1
fi

echo
echo -e "${GREEN}🎉 All tests passed!${NC}"
echo
echo "Note: Secret decryption test skipped (requires DHCP enabled + system activation)"
echo "To test decryption after enabling DHCP:"
echo "  ssh $SSH_USER@$HOST 'test -f /run/agenix/static-leases-hsb8 && echo \"✅ Decrypted\"'"
exit 0
