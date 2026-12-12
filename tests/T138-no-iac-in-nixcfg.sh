#!/usr/bin/env bash
# T138 (OPS-1040): Keep personal IaC and DNS inventories out of public nixcfg.
set -euo pipefail
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

tracked_iac=$(git -C "$repo" ls-files -- \
  ':(glob)**/*.tf' ':(glob)**/*.tfvars' ':(glob)**/*.tfstate*' \
  ':(glob)**/*.tofu' ':(glob)**/*.tf.json' ':(glob)**/*.tofu.json' ':(glob)**/*.tfvars.json' ':(glob)**/*.tofuvars' \
  ':(glob)**/.terraform.lock.hcl' 'infrastructure/cloudflare/')
if [[ -n "$tracked_iac" ]]; then
  echo "T138: Move these tracked paths to the private repo markus-barta/barta-iac (cloudflare/<zone>/)" >&2
  printf '%s\n' "$tracked_iac" >&2
  exit 1
fi

echo "T138 ok: no tracked IaC files or Cloudflare directory in nixcfg"
