#!/usr/bin/env bash
# T80 — NIX-501 coherent opt-in shared Flow activation contract.
# Pure/static only: never evaluates or builds a NixOS configuration.
set -euo pipefail

if [ "${BASH_VERSINFO[0]}" -lt 4 ]; then
  printf '%s: bash %s is too old -- set -e does not abort on a failing [[ ]], so this test would FALSELY PASS. Run under bash 5: nix run nixpkgs#bash -- %s\n' \
    "${0##*/}" "$BASH_VERSION" "$0" >&2
  exit 2
fi

report_failure() {
  local exit_code=$?
  local line=$1
  printf 'shared Flow activation test failed at line %s (exit %s)\n' "$line" "$exit_code" >&2
}
trap 'report_failure "$LINENO"' ERR

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
helper="$repo_root/hosts/csb1/shared-flow.nix"
host_config="$repo_root/hosts/csb1/configuration.nix"
compose="$repo_root/hosts/csb1/docker/compose-spec.nix"
renderer="$repo_root/hosts/csb1/scripts/render-shared-flow-config.sh"
legacy="$repo_root/hosts/csb1/legacy-flow-routing.nix"
aeon="$repo_root/hosts/csb1/ppm-aeon-redirect-routing.nix"
traefik_static="$repo_root/hosts/csb1/docker/traefik/static.yml"

for file in "$helper" "$host_config" "$compose" "$renderer" "$legacy" "$aeon" "$traefik_static"; do
  [[ -f $file ]]
done
command -v jq >/dev/null
command -v yq >/dev/null

for file in "$helper" "$host_config" "$compose" "$aeon"; do
  nix-instantiate --parse "$file" >/dev/null
done
bash -n "$renderer"

work=$(mktemp -d)
cleanup() {
  rm -f -- \
    "$work/contract.json" \
    "$work/deployment.json" \
    "$work/legacy.json" \
    "$work/collision.yml" \
    "$work/merged.yml" \
    "$work/projection.json" \
    "$work/rendered/dynamic.yml" \
    "$work/rendered/wiring-report.json"
  rmdir -- "$work/rendered" "$work" 2>/dev/null || true
}
trap cleanup EXIT HUP INT TERM

nix-instantiate --eval --strict --json --expr "
  let
    lib = import <nixpkgs/lib>;
    f = import ${helper};
    activeRoutingEdge = lib.recursiveUpdate {
      enable = true;
      deploymentMode = \"external-file-provider\";
      allowUnpinnedTraefik = false;
      entrypoint.name = \"web-secure\";
      external = {
        certificateResolver = \"public-http\";
        resourceNamespace = \"inspr-routing-edge\";
        providerFile = \"traefik/dynamic/inspr-routing-edge.yml\";
      };
    } (builtins.removeAttrs f.routingEdgeActivation [ \"contractFile\" ]);
  in {
    inherit (f) active basePaths browserUrls contract network ports publicHost publicOrigin;
    aithema = f.aithema;
    inherit activeRoutingEdge;
  }
" >"$work/projection.json"

jq -e '
  .active == true
  and .publicHost == "flow.inspr.at"
  and .publicOrigin == "https://flow.inspr.at"
  and .basePaths == {aithema:"/aithema",paimos:"/paimos",pharos:"/pharos"}
  and .browserUrls == {
    aithema:"https://flow.inspr.at/aithema",
    paimos:"https://flow.inspr.at/paimos",
    pharos:"https://flow.inspr.at/pharos"
  }
  and .network.subnet == "10.253.253.0/28"
  and .network.gateway == "10.253.253.1"
  and .network.addresses == {
    host:"10.253.253.1",
    pharos:"10.253.253.5",
    traefik:"10.253.253.2"
  }
  and .contract.apps.paimos.enabled == false
  and .contract.apps.paimos.public_base_path == ""
  and .contract.apps.aithema.enabled == true
  and .contract.apps.pharos.enabled == true
  and .contract.apps.janus.enabled == false
  and .contract.apps.janus.public_base_path == ""
  and .aithema.configFile == "/run/aithema-workspace-config.json"
  and .aithema.paimosHarness == {enable:false}
  and .activeRoutingEdge == {
    allowUnpinnedTraefik:false,
    deploymentMode:"external-file-provider",
    enable:true,
    entrypoint:{name:"web-secure"},
    external:{
      certificateResolver:"public-http",
      existingTraefikVersion:"3.7.20",
      providerFile:"traefik/dynamic/inspr-routing-edge.yml",
      resourceNamespace:"inspr-routing-edge"
    },
    upstreams:{
      aithema:{url:"http://10.253.253.1:8787"},
      pharos:{url:"http://10.253.253.5:8080"}
    }
  }
' "$work/projection.json" >/dev/null

yq eval -e '
  .certificatesResolvers.public-http.acme.storage == "/etc/traefik/acme/acme-http.json"
  and .certificatesResolvers.public-http.acme.httpChallenge.entryPoint == "web"
' "$traefik_static" >/dev/null

jq '.contract' "$work/projection.json" >"$work/contract.json"
python3 "$repo_root/doctrine/contracts/routing/validate.py" "$work/contract.json" >/dev/null

jq '{
  mode:"external-file-provider",
  entrypoint:{name:"web-secure"},
  certificate_resolver:.activeRoutingEdge.external.certificateResolver,
  resource_namespace:"inspr-routing-edge",
  upstreams:.activeRoutingEdge.upstreams
}' "$work/projection.json" >"$work/deployment.json"
python3 "$repo_root/doctrine/packages/routing-edge/generate.py" \
  --contract "$work/contract.json" \
  --deployment "$work/deployment.json" \
  --output-dir "$work/rendered"

nix-instantiate --eval --strict --json --expr "
  let
    lib = import <nixpkgs/lib>;
    aeon = import ${aeon} { };
  in lib.recursiveUpdate (import ${legacy} { }) aeon
" >"$work/legacy.json"

PATH="$(dirname -- "$(command -v yq)"):$PATH" \
  "$renderer" \
  "$work/merged.yml" \
  "$work/rendered/dynamic.yml" \
  "$work/legacy.json" \
  inspr-routing-edge >/dev/null

if PATH="$(dirname -- "$(command -v yq)"):$PATH" \
  "$renderer" \
  "$work/collision.yml" \
  "$work/rendered/dynamic.yml" \
  "$work/rendered/dynamic.yml" \
  inspr-routing-edge >/dev/null 2>&1; then
  printf '%s\n' 'shared Flow renderer accepted colliding compiler and legacy resources' >&2
  exit 1
fi

for app in aithema pharos; do
  jq -e --arg app "$app" '.apps[$app].oidc_redirect_url | startswith("https://flow.inspr.at/" + $app + "/")' \
    "$work/rendered/wiring-report.json" >/dev/null
  yq eval -e ".http.routers.\"inspr-routing-edge-app-${app}\".middlewares[0] == \"cloudflarewarp@file\"" \
    "$work/merged.yml" >/dev/null
done
jq -e '
  .apps.paimos.enabled == false
  and .apps.paimos.proxied == false
  and .apps.paimos.disconnected_external_origin == "https://aeon.barta.cm"
  and .apps.janus.enabled == false
  and .apps.janus.proxied == false
  and .apps.janus.disconnected_external_origin == "https://janus.inspr.at"
' "$work/rendered/wiring-report.json" >/dev/null

yq eval -e '
  .http.routers."inspr-legacy-pharos-proxy"
  and .http.routers."inspr-legacy-pharos-public-internal"
  and .http.routers."inspr-routing-edge-deny-pharos"
  and .http.routers."ops231-aeon-classic-api".priority == 15100
  and .http.routers."ops231-aeon-classic-api".service == "ops231-aeon"
  and .http.routers."ops231-aeon-classic-browser".priority == 15000
  and .http.routers."ops231-aeon-classic-browser".service == "inspr-legacy-flow-deny"
  and .http.services."ops231-aeon".loadBalancer.servers[0].url == "http://aeon:8080"
  and .http.routers."ops231-aeon-classic-browser".priority
      > .http.routers."inspr-routing-edge-deny-disabled-vocabulary".priority
  and .http.routers."ops231-aeon-classic-api".priority
      > .http.routers."inspr-routing-edge-deny-disabled-vocabulary".priority
' "$work/merged.yml" >/dev/null

if yq eval -e '.http.routers."inspr-routing-edge-app-paimos"' "$work/merged.yml" >/dev/null 2>&1; then
  printf '%s\n' 'compiler still publishes a classic paimos app router' >&2
  exit 1
fi
if yq eval -e '.http.routers."inspr-legacy-paimos-proxy"' "$work/merged.yml" >/dev/null 2>&1; then
  printf '%s\n' 'legacy fragment still proxies pm.barta.cm to classic paimos' >&2
  exit 1
fi
if yq eval -e '.http.services."inspr-routing-edge-upstream-paimos"' "$work/merged.yml" >/dev/null 2>&1; then
  printf '%s\n' 'merged routing still defines a classic paimos upstream' >&2
  exit 1
fi
# OPS-907: /janus is denied as disabled vocabulary; nothing else names Janus.
yq eval -o=json '.' "$work/merged.yml" | python3 -c '
import json, sys
http = json.load(sys.stdin)["http"]
naming = {
    f"{kind}/{name}"
    for kind, resources in http.items()
    for name, value in resources.items()
    if "janus" in (name + json.dumps(value)).lower() or "vault.barta.cm" in json.dumps(value)
}
assert naming == {"routers/inspr-routing-edge-deny-disabled-vocabulary"}, naming
rule = http["routers"]["inspr-routing-edge-deny-disabled-vocabulary"]["rule"]
assert "flow.inspr.at" in rule and "/janus" in rule, rule
'
for address in 10.253.253.3: 10.253.253.6:; do
  if grep -Fq "$address" "$work/merged.yml"; then
    printf 'retired Janus address %s is still wired\n' "$address" >&2
    exit 1
  fi
done
if grep -Fq '10.253.253.4' "$work/merged.yml"; then
  printf '%s\n' 'classic paimos address 10.253.253.4 is still wired' >&2
  exit 1
fi

# One selector gates every new effect. Existing image pins, legacy helper
# semantics, SMTP/env-file wiring, and old host routers remain untouched.
grep -Fq 'sharedFlow = import ./shared-flow.nix;' "$host_config"
grep -Fq 'import ./ppm-aeon-redirect-routing.nix' "$host_config"
grep -Fq 'sharedFlow = import ../shared-flow.nix;' "$compose"
grep -Fq 'enable = sharedFlow.active;' "$host_config"
grep -Fq 'system.activationScripts.sharedFlowRuntimeConfig = lib.mkIf sharedFlow.active' "$host_config"
grep -Fq 'systemd.services.inspr-shared-flow-network = lib.mkIf sharedFlow.active' "$host_config"
grep -Fq 'systemd.services.inspr-shared-flow-config = lib.mkIf sharedFlow.active' "$host_config"

python3 - "$host_config" <<'PY'
import pathlib
import sys

source = pathlib.Path(sys.argv[1]).read_text()
secret_start = source.index("  age.secrets.csb1-aithema-workspace-config =")
secret_end = source.index("\n  };", secret_start)
secret = source[secret_start:secret_end]
for required in (
    "lib.mkIf sharedFlow.active",
    'file = secretPath "csb1-aithema-workspace-config.age";',
    "path = sharedFlow.aithema.configFile;",
    'owner = "root";', 'group = "root";', 'mode = "0400";',
    "symlink = false;",
):
    if required not in secret:
        raise SystemExit(f"durable Aithema credential declaration is missing: {required}")
if "restartTriggers = [ config.age.secrets.csb1-aithema-workspace-config.file ];" not in source:
    raise SystemExit("Aithema must refresh its systemd credential after a ciphertext change")
routing_start = source.index("  services.inspr.routingEdge =")
routing_end = source.index("\n\n  # NIX-501 — Aithema", routing_start)
routing = source[routing_start:routing_end]
for required in (
    "services.inspr.routingEdge = lib.recursiveUpdate",
    'certificateResolver = "public-http";',
    "(lib.optionalAttrs sharedFlow.active sharedFlow.routingEdgeActivation)",
):
    if required not in routing:
        raise SystemExit(f"routing-edge active merge is missing: {required}")

triggers_start = source.index("    extraRestartTriggers = [")
triggers_end = source.index("\n    spec =", triggers_start)  # OPS-338: spec is now a let-binding that adds Traefik labels
triggers = source[triggers_start:triggers_end]
for required in (
    "++ lib.optionals sharedFlow.active [",
    "config.services.inspr.routingEdge.generatedFragmentFile",
    "legacyFlowFragmentFile",
):
    if required not in triggers:
        raise SystemExit(f"active compose restart triggers are missing: {required}")
PY

grep -Fq 'networks = flowNetwork sharedFlow.network.addresses.pharos;' "$compose"
if grep -Fq 'networks = flowNetwork sharedFlow.network.addresses.paimos;' "$compose"; then
  printf '%s\n' 'compose still attaches the retired classic paimos container to the shared Flow network' >&2
  exit 1
fi
if grep -Eq 'ghcr.io/inspr-at/paimos:' "$compose"; then
  printf '%s\n' 'compose still pins the classic paimos image' >&2
  exit 1
fi
if grep -Fq '10.253.253.4' "$compose"; then
  printf '%s\n' 'compose still mentions classic paimos address 10.253.253.4' >&2
  exit 1
fi
grep -Fq 'privateBind "/run/inspr-shared-flow/dynamic.yml" "/etc/traefik/dynamic/inspr-shared-flow.yml"' "$compose"
# The expected image comes from the fleet release manifest, so a release never needs an edit here.
pharos_image=$(jq -er '.reference | select(test("^ghcr\\.io/inspr-at/pharos/pharosd:[0-9]{12}\\.[0-9]+\\.[0-9]+@sha256:[0-9a-f]{64}$"))' "$repo_root/pharos-release.json")
grep -Fq "image = \"$pharos_image\"" "$compose"

printf 'shared_flow_activation=passed active=true runtime_proof_required=true\n'
