#!/usr/bin/env bash
# JOED-20: pure synthetic producer tests + module evaluation; never builds/SSH.
set -euo pipefail
repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
node "$repo_root/modules/joe-results-producer/verify-contracts.mjs"
node --test --test-concurrency=2 "$repo_root/modules/joe-results-producer/"*.test.mjs
python3 - "$repo_root" <<'PY'
import json
import re
import subprocess
import sys
from pathlib import Path
repo = Path(sys.argv[1])
fixture = repo / "tests/joe-results-producer-eval.nix"
def evaluate(options):
    return subprocess.run(["nix-instantiate", "--eval", "--strict", "--json", "--expr", f"import {fixture} {options}"], capture_output=True, text=True)
enabled = evaluate("{}")
assert enabled.returncode == 0, enabled.stderr
value = json.loads(enabled.stdout)
assert value["capture"] is True
assert value["captureKeep"] == ["SXR8", "TSLA"]
service = value["services"]["joe-results-producer"]["serviceConfig"]
assert service["Environment"] == ["JOE_RESULTS_INGRESS_ORIGIN=https://ingress.example.invalid"]
def assert_declared_identity(service, identities):
    assert service["Group"] == "users"
    assert not service["Group"].isdigit()
    assert service["Group"] in identities["groups"], "service group must be declared"
    assert service["User"] == "1000"
    assert any(user.get("uid") == int(service["User"]) for user in identities["users"].values()), "service uid must resolve to a declared user"
assert_declared_identity(service, value["users"])
assert service["ProtectSystem"] == "strict"
assert service["NoNewPrivileges"] and service["PrivateDevices"] and service["ProtectHome"]
assert service["IPAddressDeny"] == ["any"]
assert service["IPAddressAllow"] == ["127.0.0.1/32", "192.0.2.10/32"]
assert service["ReadWritePaths"] == ["/var/lib/joe-results-producer"]
assert service["StateDirectoryMode"] == "0700"
assert service["UMask"] == "0077"
assert "/var/lib/paper-desk-executor" in service["BindReadOnlyPaths"]
assert "/var/lib/joe-board-pusher" not in service["BindReadOnlyPaths"]
assert "/var/lib/joe-desk-equity-closes" in service["BindReadOnlyPaths"]
assert not any(path.startswith("/var/lib/joe-board-pusher/") for path in service["BindReadOnlyPaths"])
assert service["CapabilityBoundingSet"] == ""
assert service["SupplementaryGroups"] == []
assert service["SocketBindDeny"] == ["any"]
assert service["LoadCredential"] == ["joe-board-push-token:/run/agenix/joe-board-push-token"]
assert "-/run/agenix" in service["InaccessiblePaths"]
assert "-/run/secrets" in service["InaccessiblePaths"]
assert "-/var/lib/joe-board-pusher" in service["InaccessiblePaths"]
assert "-/var/lib/joe-household-v2-stage-checkpoint" in service["InaccessiblePaths"]
assert "time-sync.target" in value["services"]["joe-results-producer"]["after"]
disabled = evaluate("{ enable = false; }")
assert disabled.returncode == 0, disabled.stderr
assert json.loads(disabled.stdout) == {"capture": False, "captureKeep": [], "services": {}, "users": value["users"]}
extended = evaluate('{ keepSymbols = [ "SXR8" "TSLA" "ACME" ]; }')
assert extended.returncode == 0, extended.stderr
assert json.loads(extended.stdout)["captureKeep"] == ["SXR8", "TSLA", "ACME"]
fixed_day = evaluate('{ equityCloseFirstDay = "2026-11-13"; }')
assert fixed_day.returncode == 0, fixed_day.stderr
invalid_day = evaluate('{ equityCloseFirstDay = "today"; }')
assert invalid_day.returncode != 0, "relative deployment day must fail evaluation"
for day in ["2026-02-30", "2026-02-29", "2100-02-29", "2026-04-31", "2026-00-01", "2026-13-01", "2026-01-00"]:
    rejected = evaluate(f'{{ equityCloseFirstDay = "{day}"; }}')
    assert rejected.returncode != 0, f"impossible deployment day {day} must fail evaluation"
    assert "real fixed Vienna" in rejected.stderr, rejected.stderr
for day in ["2028-02-29", "2000-02-29", "2026-12-31"]:
    accepted = evaluate(f'{{ equityCloseFirstDay = "{day}"; }}')
    assert accepted.returncode == 0, accepted.stderr
for options in ['{ endpoint = "http://ingress.example.invalid/joe/inbox/results"; }', '{ endpoint = "https://ingress.example.invalid/joe/inbox"; }', '{ endpoint = "https://ingress.example.invalid/joe/inbox/results?token=bad"; }', '{ ingressAddress = "any"; }', '{ ingressAddress = "999.0.0.1"; }', '{ keepSymbols = [ "TSLA" ]; }']:
    rejected = evaluate(options)
    assert rejected.returncode != 0, options
host = (repo / "hosts/hsb0/configuration.nix").read_text()
assert '"d /var/lib/joe-desk-equity-closes 0700 1000 1000 - -"' in host
assert 'equityCloseFirstDay = "2026-11-18";' in host
assert 'JOE_EQUITY_CLOSE_FIRST_DAY=${' in host
assert 'if config.nixcfg.joeResultsProducer.equityCloseFirstDay == null then' in host
compose = (repo / "hosts/hsb0/docker/compose-spec.nix").read_text()
assert '"/var/lib/joe-desk-equity-closes:/var/lib/joe-desk-equity-closes:rw"' in compose
assert '"JOE_EQUITY_CLOSE_FIRST_DAY="' in compose
assert '"JOE_V2_STAGE_CHECKPOINT_DIR=/var/lib/joe-household-v2-stage-checkpoint"' in compose
assert 'joeStageCheckpointDir = "/var/lib/joe-household-v2-stage-checkpoint";' in host
mixed_case = evaluate('{ ingressHost = "Ingress.example.invalid"; endpoint = "https://Ingress.example.invalid/joe/inbox/results"; }')
assert mixed_case.returncode != 0, "mixed-case ingressHost must fail evaluation"
assert "lowercase ingressHost" in mixed_case.stderr, mixed_case.stderr
assert '../../modules/joe-results-producer' in host
# JOED nix1059 gate: the inbox route exists only on the v2 board, so a JoeDesk rollback away from v2 must turn
# the producer off in the same switch; enable follows the release set, never a literal true.
assert 'enable = joeRelease.active == "v2";' in host, 'producer enable must follow the v2 release set'
assert not re.search(r'joeResultsProducer = \{\s*(#[^\n]*\n\s*)*enable = true;', host), 'producer must not be enabled literally'
# JOED-39: evaluate the actual host options through the same sandbox fixture.
# Lazy host import selects only public wiring; it never reads agenix contents.
# It does not merge imported NixOS user defaults, so the fixture declares the
# host's uid 1000 and users group for the evaluated service identity checks.
host_options = f'''(let
  lib = import <nixpkgs/lib>;
  # OPS-846: inert secretPath/secretsDir stubs (the module system passes the private input).
  host = import {repo / "hosts/hsb0/configuration.nix"} {{ inherit lib; pkgs = {{}}; config = {{}}; inputs = {{}}; secretPath = rel: "/fixture/secrets/${{rel}}"; secretsDir = "/fixture/secrets"; }};
  # csb0 asserts its flake joedesk input against the active release set (OPS-354); T100-joedesk-release.py
  # owns that check, so this fixture supplies the active board rev and reads only csb0's public wiring.
  joeRelease = builtins.fromJSON (builtins.readFile {repo / "hosts/csb0/joedesk-release.json"});
  csb0 = import {repo / "hosts/csb0/configuration.nix"} {{ inherit lib; pkgs = {{}}; config = {{}}; secretPath = rel: "/fixture/secrets/${{rel}}"; secretsDir = "/fixture/secrets";
    inputs.joedesk.rev = joeRelease.sets.${{joeRelease.active}}.board.rev; }};
in assert host.nixcfg.paperDeskExecutor.enable;
assert host.nixcfg.paperDeskExecutor.resultsCaptureEnabled;
assert host.nixcfg.joeResultsProducer.ingressAddress == (builtins.head csb0.networking.interfaces.ens3.ipv4.addresses).address;
assert host.age.secrets.joe-board-push-token.path == "/run/agenix/joe-board-push-token";
assert host.age.secrets.joe-board-push-token.file == csb0.age.secrets.joe-board-push-token.file;
host.nixcfg.joeResultsProducer)'''
host_enabled = evaluate(host_options)
assert host_enabled.returncode == 0, host_enabled.stderr
host_value = json.loads(host_enabled.stdout)
assert host_value["capture"] is True
assert host_value["captureKeep"] == ["SXR8", "TSLA"]
host_service = host_value["services"]["joe-results-producer"]["serviceConfig"]
assert_declared_identity(host_service, host_value["users"])
assert host_service["Environment"] == ["JOE_RESULTS_INGRESS_ORIGIN=https://cs0.barta.cm"]
assert host_service["IPAddressDeny"] == ["any"]
assert host_service["IPAddressAllow"] == ["127.0.0.1/32", "89.58.63.96/32"]
assert host_service["LoadCredential"] == service["LoadCredential"]
assert host_service["BindReadOnlyPaths"] == service["BindReadOnlyPaths"]
assert host_service["InaccessiblePaths"] == service["InaccessiblePaths"]
# OPS-556: evaluate the actual pusher overlay with inert packages. No source
# build or secret reads; environment must override the env_file even when unset.
for first_day in [None, "2026-11-13"]:
    day_literal = "null" if first_day is None else json.dumps(first_day)
    expr = f'''let
      baseLib = import <nixpkgs/lib>;
      lib = baseLib // {{ cleanSourceWith = args: args // {{ __toString = _: "/fixture/context"; }}; }};
      host = import {repo / "hosts/hsb0/configuration.nix"} {{
        inherit lib; inputs = {{}}; pkgs.stdenv.hostPlatform.system = "x86_64-linux";
        secretPath = rel: "/fixture/secrets/${{rel}}"; secretsDir = "/fixture/secrets";
        config.nixcfg = {{
          joeResultsProducer.equityCloseFirstDay = {day_literal};
          paperDeskExecutor = {{ serviceSpec = {{ image = "fixture"; }}; clientIds = {{ executor = 705; recon = 700; }}; }};
          agentMailbox.enable = false;
        }};
      }};
    in host.nixcfg.composeStack.spec.services.joe-board-pusher'''
    evaluated_pusher = subprocess.run(["nix-instantiate", "--eval", "--strict", "--json", "--expr", expr], capture_output=True, text=True)
    assert evaluated_pusher.returncode == 0, evaluated_pusher.stderr
    pusher = json.loads(evaluated_pusher.stdout)
    assert [v for v in pusher["environment"] if v.startswith("JOE_EQUITY_CLOSE_FIRST_DAY=")] == [f"JOE_EQUITY_CLOSE_FIRST_DAY={first_day or ''}"]
    assert "JOE_PUSH_INTERVAL_SEC=30" in pusher["environment"]
    assert "/var/lib/joe-desk-equity-closes:/var/lib/joe-desk-equity-closes:rw" in pusher["volumes"]
undeclared_group = evaluate('{ groups = {}; }')
assert undeclared_group.returncode != 0, "undeclared service group must fail evaluation"
assert "group name declared in users.groups" in undeclared_group.stderr, undeclared_group.stderr
undeclared_user = evaluate('{ users = {}; }')
assert undeclared_user.returncode == 0, undeclared_user.stderr
try:
    assert_declared_identity(service, json.loads(undeclared_user.stdout)["users"])
except AssertionError as error:
    assert "service uid must resolve" in str(error), error
else:
    raise AssertionError("undeclared service uid must fail the wiring check")
print("JOED-20/39 + OPS-556: module evaluations + 10 calendar regressions + hsb0 wiring + 2 pusher guard evaluations + sandbox assertions + 2 identity regressions passed (no build)")
PY
