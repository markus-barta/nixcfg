#!/usr/bin/env bash
# T74 — published routing-edge pin and active csb1 consumer (NIX-501).
# Assert the actual host, plus a forced-disabled library and missing-contract
# rejection. Whole-selector inactive Compose cases remain in T48/T71/T76.
set -euo pipefail

report_failure() {
  local exit_code=$?
  local line=$1
  printf 'public routing consumer test failed at line %s (exit %s)\n' "$line" "$exit_code" >&2
}
trap 'report_failure "$LINENO"' ERR

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
case "$repo_root" in
*" "* | *"#"* | *"?"*)
  printf 'repository path is not safe for a local Git flake URL\n' >&2
  exit 1
  ;;
esac

flake_nix="$repo_root/flake.nix"
flake_lock="$repo_root/flake.lock"
host_config="$repo_root/hosts/csb1/configuration.nix"
compose="$repo_root/hosts/csb1/docker/compose-spec.nix"
t42="$repo_root/tests/T42-doctrine-paths-agree.sh"
consumer_eval="$repo_root/tests/routing-edge-consumer-eval.nix"
expected_rev="4b3c7ef3bba1c45055a7a31a21121d6dbef1216f"
expected_narhash="sha256-C1er44jCsF1EhlO6RIbqIQpzbxlKcIADhGQe0UAawPI="
expected_checker_blob="c0998b4ec3984cfc19711f5a7a7c48b4f178e423"
provider_file="traefik/dynamic/inspr-routing-edge.yml"
repo_revision="$(git -C "$repo_root" rev-parse HEAD)"
export NIX447_FLAKE_REF="git+file://${repo_root}?rev=${repo_revision}&shallow=1"

for file in "$flake_nix" "$flake_lock" "$host_config" "$compose" "$t42" "$consumer_eval"; do
  [ -f "$file" ]
done
nix-instantiate --parse "$flake_nix" >/dev/null
nix-instantiate --parse "$host_config" >/dev/null
nix-instantiate --parse "$compose" >/dev/null
nix-instantiate --parse "$consumer_eval" >/dev/null

# --- 1. synchronized public pin; T42 checker provenance unchanged ----------
jq -e --arg rev "$expected_rev" --arg nar "$expected_narhash" '
  .nodes["inspr-modules"].original.rev == $rev
  and .nodes["inspr-modules"].locked.rev == $rev
  and .nodes["inspr-modules"].locked.narHash == $nar
  and .nodes["inspr-modules"].locked.owner == "inspr-at"
  and .nodes["inspr-modules"].locked.repo == "inspr-modules"
' "$flake_lock" >/dev/null

grep -Fq "inspr-modules.url = \"github:inspr-at/inspr-modules/$expected_rev\"" "$flake_nix"
if grep -E '^[[:space:]]+.*\.url = ".*routing' "$flake_nix" | grep -vq 'inspr-modules'; then
  printf 'T74: found a new routing flake input; consume inspr-modules only\n' >&2
  exit 1
fi

gitlink_entry="$(git -C "$repo_root" ls-files --stage -- doctrine)"
read -r gitlink_mode doctrine_rev _gitlink_stage gitlink_path <<EOF
$gitlink_entry
EOF
[ "$gitlink_mode" = "160000" ]
[ "$gitlink_path" = "doctrine" ]
[ "$doctrine_rev" = "$expected_rev" ]

grep -Fq "expected_checker_blob=\"$expected_checker_blob\"" "$t42"

# --- 2. actual host source binds the published module and linux package ----
grep -Fq 'inputs.inspr-modules.nixosModules.routing-edge' "$host_config"
grep -Fq 'package = inputs.inspr-modules.packages.x86_64-linux.routing-edge' "$host_config"

# --- 3. existing Traefik auth fragment stays distinct in source ------------
grep -Fq 'directory: /etc/traefik/dynamic' "$repo_root/hosts/csb1/docker/traefik/static.yml"
grep -Fq 'web-secure:' "$repo_root/hosts/csb1/docker/traefik/static.yml"
if grep -Fq 'image = "traefik";' "$compose"; then
  printf 'T74: csb1 Traefik image is still the unpinned floating tag\n' >&2
  exit 1
fi
grep -Fq 'image = "traefik:v3.7.20@sha256:8301d6f60957a422f98918aacf2b01482abde3e74ead3719aabdb7c64045fe28"' "$compose"
grep -Fq '(privateBind "/run/inspr-edge/dynamic.yml" "/etc/traefik/dynamic/inspr-edge.yml")' "$compose"
if grep -Eq 'inspr-auth-edge-token' "$compose"; then
  :
else
  printf 'T74: existing inspr-auth edge fragment wiring disappeared\n' >&2
  exit 1
fi

# --- 4. actual active host plus forced-disabled/missing-contract cases ----
eval_json="$(nix eval --impure --json --file "$consumer_eval")"
jq -e --arg provider "$provider_file" '
  .enable == true
  and .deploymentMode == "external-file-provider"
  and .entrypointName == "web-secure"
  and .certificateResolver == "public-http"
  and .resourceNamespace == "inspr-routing-edge"
  and .providerFile == $provider
  and .allowUnpinnedTraefik == true
  and .existingTraefikVersion == "3.7.20"
  and .upstreamIds == ["aithema", "janus", "pharos"]
  and .packageSystem == "x86_64-linux"
  and (.packageName == "inspr-routing-edge" or .packageName == "routing-edge")
  and .hasRoutingEdgeService == false
  and .routingEtcNames == [$provider]
  and .composeMentionsOwnedFragment == false
  and (.generatedFragmentFile | type == "string" and startswith("/nix/store/"))
  and .generatedDeployment.mode == "external-file-provider"
  and .generatedDeployment.certificate_resolver == "public-http"
  and .routingFailedAssertionCount == 0
  and .routingWarningCount == 1 # OPS-1077: only the allowUnpinnedTraefik notice; back to 0 with the module pin
  and (.routingWarnings[0] | startswith("services.inspr.routingEdge: using Traefik 3.7.20 while the generated configuration targets 3.7.13 "))
  and .enableTrueMissingContractFailed == true
  and .disabledLibrary == {
    enable:false, generatedFragmentFile:null, generatedDeployment:{},
    hasRoutingEdgeService:false, hasRoutingEtc:false
  }
' <<<"$eval_json" >/dev/null

printf 'public_routing_consumer=passed\n'
