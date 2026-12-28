#!/usr/bin/env python3
"""OPS-366: restrict SSO to the operator domain; OPS-512: no session renewal.

Pin a 90-day cookie and openid/email/profile scope without refresh tokens.
NIX-615: the workshop admits one subject id; its two ways in are pinned whole.
Offline by default; encrypted runtime env_files are deliberately not inspected.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
from contextlib import redirect_stdout
import http.client
import io
import json
import re
from pathlib import Path
import shlex
import subprocess
import sys
from unittest.mock import Mock, patch
from urllib.parse import urlsplit


REPO = Path(__file__).resolve().parents[1]
LIVE_URLS = (
    "https://cs0.barta.cm/",
    "https://cs0.barta.cm/joe/",
    "https://cs1.barta.cm/",
)
REQUIRED = {
    "hosts/csb0/docker/compose-spec.nix:hostdash-auth",
    "hosts/csb1/docker/compose-spec.nix:hostdash-auth",
}
# STICH-2: admission by an address list on the host instead of a domain. oauth2-proxy admits an address
# that matches EITHER, so a domain beside the list would only widen it.
LISTED = {
    "hosts/csb1/docker/compose-spec.nix:stichfest-auth": "--authenticated-emails-file=/etc/stichfest-auth/emails",
}
# STICH-2: exactly these two are open without a sign-in: the health check and the secret links.
OPEN_ROUTES = {
    "hosts/csb1/docker/compose-spec.nix:stichfest-auth": [
        "--skip-auth-route=GET=^/health$",
        "--skip-auth-route=GET=^/d/[A-Za-z0-9_-]{22}[A-Za-z0-9_-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*)*/?$",
    ],
}
# NIX-615: one person, admitted by subject id. The settings are in a file, which this test can't judge option by
# option, so command, mounts and file are pinned as a whole: a change there is a change here, and gets a review.
WORKSHOP_AUTH = "hosts/csb1/docker/compose-spec.nix:workshop-auth"
WORKSHOP_AUTH_COMMAND = [
    "--alpha-config=/etc/workshop/auth.yaml",
    "--redirect-url=https://sd.barta.cm/oauth2/callback",
    "--authenticated-emails-file=/etc/workshop-people/subjects",
    "--cookie-name=__Host-workshop",
    "--cookie-secure=true",
    "--cookie-samesite=lax",
    "--cookie-expire=720h",
    "--skip-provider-button=true",
    "--request-logging=false",
    "--silence-ping-logging=true",
]
WORKSHOP_AUTH_VOLUMES = [
    "/etc/workshop-auth.yaml:/etc/workshop/auth.yaml:ro",
    "/var/lib/csb1-docker/workshop-auth:/etc/workshop-people:ro",
]
WORKSHOP_AUTH_FILE = REPO / "hosts/csb1/docker/workshop/auth.yaml"
WORKSHOP_AUTH_SHA256 = "ff0c5ae401b1feef1aa0781922f8d1218da4ec472154be980aff1098a630bc8c"
# The one place that puts this file on the host, under the name that the container mounts.
WORKSHOP_NIX = REPO / "hosts/csb1/workshop.nix"
WORKSHOP_AUTH_INSTALLED = 'environment.etc."workshop-auth.yaml".source = ./docker/workshop/auth.yaml;'
# Traefik's own file: the local API on 127.0.0.1:8099, and the redirect from port 80 to https.
TRAEFIK_FILE = REPO / "hosts/csb1/docker/traefik/dynamic.yml"
TRAEFIK_FILE_SHA256 = "2654a93f47a4ddbaba4750a35c81e16ff6bfc23999f4671b3c77d15a133c7e03"
# The app is reachable past the sign-in for exactly these four requests, and never with the proxy's own headers.
WORKSHOP = "hosts/csb1/docker/compose-spec.nix:workshop"
WORKSHOP_RULES = {
    "traefik.http.routers.workshop-api.rule=Host(`sd.barta.cm`) && "
    "((Method(`GET`) && Path(`/api/game/set`)) || (Method(`POST`) && Path(`/api/game/nights`)))",
    "traefik.http.routers.workshop-helpers.rule=Host(`sd.barta.cm`) && "
    "Method(`POST`) && (Path(`/api/helpers/status`) || Path(`/api/helpers/version`))",
}
# Both containers as they stand in the spec, as one value: whatever changes there, someone reviews it and pins it here.
WORKSHOP_SHAPE_SHA256 = "b04ce4df220c57a26ccacb1312bb29c16e88dea208ea8370fe28c5f942e42462"
WORKSHOP_LABELS = WORKSHOP_RULES | {
    f"traefik.http.{label}"
    for name, size in (("workshop-api", 8192), ("workshop-helpers", 16384))
    for label in (
        f"routers.{name}.middlewares=workshop-api-headers@docker,{name}-rate@docker,"
        f"workshop-api-parallel@docker,{name}-size@docker",
        f"middlewares.{name}-rate.ratelimit.average=60",
        f"middlewares.{name}-rate.ratelimit.period=1m",
        f"middlewares.{name}-rate.ratelimit.burst=30",
        f"middlewares.{name}-size.buffering.maxRequestBodyBytes={size}",
        "middlewares.workshop-api-parallel.inflightreq.amount=8",
        "middlewares.workshop-api-headers.headers.customrequestheaders.X-Workshop-Key=",
        "middlewares.workshop-api-headers.headers.customrequestheaders.X-Workshop-User=",
    )
}
# Every option of oauth2-proxy that lets a request pass without a sign-in.
OPENING = {"skip-auth-route", "skip-auth-regex", "skip-auth-preflight", "trusted-ip"}
UNVERIFIED = "--insecure-oidc-allow-unverified-email"
SCOPE = "--scope=openid email profile"
SCOPES = {"openid", "email", "profile"}
EXPIRE = "--cookie-expire=2160h"
SESSION_ENV = {
    "OAUTH2_PROXY_COOKIE_REFRESH",
    "OAUTH2_PROXY_COOKIE_EXPIRE",
    "OAUTH2_PROXY_SCOPE",
    "OAUTH2_PROXY_CONFIG",
}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def load_services() -> tuple[dict, int]:
    # Evaluate plain compose data only: no flake inputs, derivations, builds,
    # runtime env_files or decrypted secrets. Inspect every discovered spec,
    # including future hosts, rather than hardcoding the two current proxies.
    specs = sorted(REPO.rglob("compose-spec.nix"))
    require(bool(specs), "no compose specs discovered")
    services = {}
    for spec in specs:
        relative = spec.relative_to(REPO).as_posix()
        expression = """
          let spec = import (builtins.toPath %s); in
          builtins.mapAttrs (name: service: {
            image = service.image or "";
            command = service.command or [];
            entrypoint = service.entrypoint or [];
            environment = service.environment or [];
            labels = service.labels or [];
            volumes = service.volumes or [];
            ports = service.ports or [];
            networkMode = service.network_mode or "";
            networks = service.networks or [];
            otherLabels = (service.label_file or []) != [] || service ? extends;
            whole = if builtins.match ".*/hosts/csb1/.*" %s != null && builtins.match "workshop.*" name != null then service else { };
          }) spec.services
        """ % (json.dumps(str(spec)), json.dumps(str(spec)))
        result = subprocess.run(
            ["nix-instantiate", "--eval", "--strict", "--json", "--expr", expression],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        require(result.returncode == 0, f"compose evaluation failed: {relative}")
        for name, service in json.loads(result.stdout).items():
            services[f"{relative}:{name}"] = service
    return services, len(specs)


def arguments(value: object) -> list[str]:
    if isinstance(value, str):
        return shlex.split(value)
    require(isinstance(value, list), "command/entrypoint must be a string or list")
    require(all(isinstance(arg, str) for arg in value), "non-string argument")
    return value


def workshop_shape(services: dict) -> str:
    # Both services as they stand in the spec, every field, also whether one is missing or empty. Only the app's own
    # image tag is free, it changes with each version.
    shape = {name: dict(services[name]["whole"]) for name in (WORKSHOP, WORKSHOP_AUTH)}
    image = shape[WORKSHOP].pop("image", "")
    require(bool(re.fullmatch(r"workshop:[0-9]{4}-[0-9]{2}-[0-9]{2}\.[0-9]+", image)), f"{WORKSHOP}: the image {image!r}")
    return hashlib.sha256(json.dumps(shape, sort_keys=True).encode()).hexdigest()


def check_workshop_file(sources: dict[str, str]) -> None:
    def lines(path: str) -> list[str]:
        text = re.sub(r"/\*.*?\*/", "", sources[path], flags=re.S)
        return [line.split("#")[0].strip() for line in text.splitlines()]

    for path in sources:
        used = [line for line in lines(path) if "workshop-auth.yaml" in line]
        expected = {
            WORKSHOP_NIX.relative_to(REPO).as_posix(): [WORKSHOP_AUTH_INSTALLED],
            WORKSHOP.split(":")[0]: [f'"{WORKSHOP_AUTH_VOLUMES[0]}"'],
        }.get(path, [])
        require(used == expected, f"{path}: another file could be the proxy's settings")
    # In the host's own plain list of imports: from its first line to the first closing bracket.
    host = "\n".join(lines("hosts/csb1/configuration.nix"))
    imports = re.search(r"\nin\n\{\nimports = \[\n([^\[\]()]*)\n\];\n", host)
    require(bool(imports) and "./workshop.nix" in imports[1].split("\n"), "csb1 does not import workshop.nix")


def split_rule(rule: str, sign: str) -> list[str]:
    # Only on the outermost level. The arguments in quotes are out of the way by now, see names_a_host.
    depth, parts = 0, [""]
    for char in rule.replace(sign * 2, sign):
        depth += (char == "(") - (char == ")")
        if char == sign and depth == 0:
            parts.append("")
        else:
            parts[-1] += char
    return [part.strip() for part in parts]


def names_a_host(rule: str) -> bool:
    # True when the rule can match only requests for host names that it spells out: in every alternative one condition
    # that all must meet is Host(`name`), or a group for which the same holds.
    # Every other argument in backticks counts as one word, so that a sign inside it means nothing here. Backticks know no
    # escapes; a rule with double quotes, which do, is refused.
    if '"' in rule or rule.count("`") % 2:
        return False
    rule = re.sub(r"(Host\(`[^`]*`\))|`[^`]*`", lambda found: found[1] or "x", rule)

    def condition(part: str) -> bool:
        if re.fullmatch(r"Host\(`[a-z0-9.-]+`\)", part):
            return True
        return part.startswith("(") and part.endswith(")") and names_a_host(part[1:-1])

    return all(any(condition(part) for part in split_rule(choice, "&")) for choice in split_rule(rule, "|"))


def check_workshop_host(services: dict, traefik: bytes) -> None:
    # Nobody else on csb1 routes this name, a name pattern that covers it, or reuses the workshop's router names.
    spec = WORKSHOP.split(":")[0]
    for name, service in services.items():
        if not name.startswith(spec + ":") or name in (WORKSHOP, WORKSHOP_AUTH):
            continue
        require(not service["otherLabels"], f"{name}: labels from elsewhere (label_file, extends), extend this test first")
        labels = service["labels"]
        labels = [f"{key}={value}" for key, value in labels.items()] if isinstance(labels, dict) else labels
        for label in labels:
            key, _, value = label.partition("=")
            named = "sd.barta.cm" in label.lower() or "workshop" in label.lower()
            require(not named, f"{name}: a label names the workshop")
            require(not re.match(r"traefik\.(tcp|udp)\.", key, re.I), f"{name}: a TCP or UDP route, extend this test first")
            router = re.match(r"traefik\.http\.routers\.([^.]+)\.", key, re.I)
            if router:
                rule = f"traefik.http.routers.{router[1]}.rule=".lower()
                require(any(other.lower().startswith(rule) for other in labels), f"{name}: a router without a rule")
            if key.lower().endswith(".rule") and key.lower().startswith("traefik.http."):
                require(names_a_host(value), f"{name}: a rule without a fixed host name: {value}")
    digest = hashlib.sha256(traefik).hexdigest()
    require(digest == TRAEFIK_FILE_SHA256, f"Traefik's own file changed: does it touch sd.barta.cm? If not, pin {digest}")


def nix_sources() -> dict[str, str]:
    paths = [path for folder in ("hosts/csb1", "modules") for path in sorted((REPO / folder).rglob("*.nix"))]
    return {path.relative_to(REPO).as_posix(): path.read_text() for path in paths}


def check_workshop(services: dict) -> None:
    require(WORKSHOP in services and WORKSHOP_AUTH in services, "the workshop or its proxy is missing")
    auth, app = services[WORKSHOP_AUTH], services[WORKSHOP]
    require(auth["command"] == WORKSHOP_AUTH_COMMAND, f"{WORKSHOP_AUTH}: the command is not the approved one")
    require(not auth["entrypoint"] and not auth["environment"], f"{WORKSHOP_AUTH}: settings beside the command")
    require(auth["volumes"] == WORKSHOP_AUTH_VOLUMES, f"{WORKSHOP_AUTH}: the mounts are not the approved ones")
    digest = hashlib.sha256(WORKSHOP_AUTH_FILE.read_bytes()).hexdigest()
    require(digest == WORKSHOP_AUTH_SHA256, "docker/workshop/auth.yaml changed: review it, then pin it here")
    rules = [label for label in app["labels"] if label.startswith("traefik.") and ".rule=" in label.lower()]
    require(sorted(rules) == sorted(WORKSHOP_RULES), f"{WORKSHOP}: open past the sign-in for more than the four requests")
    require(WORKSHOP_LABELS <= set(app["labels"]), f"{WORKSHOP}: a limit of the open routes is missing")
    keys = [label.split("=", 1)[0].lower() for label in app["labels"]]
    require(len(keys) == len(set(keys)), f"{WORKSHOP}: a label twice, the last one would win")
    routers = {key.split(".")[3] for key in keys if key.startswith(("traefik.http.routers.", "traefik.tcp.", "traefik.udp."))}
    require(routers == {"workshop-api", "workshop-helpers"}, f"{WORKSHOP}: another router")
    marks = [label for label in auth["labels"] if label.startswith("ops.")]
    require(marks == [f"ops.auth-config-sha256={digest}"], f"{WORKSHOP_AUTH}: a new settings file would not recreate it")
    for name in (WORKSHOP, WORKSHOP_AUTH):
        require(not services[name]["ports"] and not services[name]["networkMode"], f"{name}: must publish no port")
        require(services[name]["networks"] == ["traefik", "workshop"], f"{name}: another network")
    shape = workshop_shape(services)
    require(shape == WORKSHOP_SHAPE_SHA256, f"the workshop or its proxy changed: review, then pin {shape}")


def check_services(services: dict) -> int:
    proxies = 0
    seen = set()
    for name, service in services.items():
        if "oauth2-proxy" not in service["image"]:
            continue
        proxies += 1
        seen.add(name)
        args = arguments(service["entrypoint"]) + arguments(service["command"])
        require(
            not any(arg.split("=", 1)[0] == UNVERIFIED for arg in args),
            f"{name}: unverified-email flag is forbidden",
        )
        if name == WORKSHOP_AUTH:
            continue  # check_workshop
        if name in LISTED:
            admission = [
                arg for arg in args
                if arg.lstrip("-").split("=", 1)[0] in ("email-domain", "authenticated-emails-file")
            ]
            require(admission == [LISTED[name]], f"{name}: admission must be exactly the address list")
            flags = [arg.split("=", 1)[0].lstrip("-") for arg in args]
            require("config" not in flags, f"{name}: opaque config file is forbidden")
            require("reverse-proxy" not in flags, f"{name}: X-Forwarded-Uri must not choose the open paths")
            routes = [arg for arg in args if arg.lstrip("-").split("=", 1)[0] in OPENING]
            require(routes == OPEN_ROUTES[name], f"{name}: open routes must be exactly the approved ones")
            keys = [str(item).split("=", 1)[0] for item in service.get("environment", [])]
            require(
                not any(key.startswith("OAUTH2_PROXY_") for key in keys),
                f"{name}: settings belong in the command, where this test reads them",
            )
            continue
        domains = []
        for index, arg in enumerate(args):
            if arg == "--email-domain":
                value = args[index + 1] if index + 1 < len(args) else ""
            elif arg.startswith("--email-domain="):
                value = arg.split("=", 1)[1]
            else:
                continue
            domains.extend(value.split(","))
        require(bool(domains), f"{name}: missing email-domain")
        require(
            all(
                domain.strip() and "*" not in domain and not domain.startswith("--")
                for domain in domains
            ),
            f"{name}: empty or wildcard email-domain",
        )
        if name in REQUIRED:
            require(domains == ["barta.com"], f"{name}: operator domain must be barta.com")
            # OPS-512: use canonical CLI settings only. A config file could hide
            # renewal settings; runtime env_files remain outside this offline test.
            flags = [arg.split("=", 1)[0].lstrip("-") for arg in args]
            require("cookie-refresh" not in flags, f"{name}: cookie-refresh is forbidden")
            require("config" not in flags, f"{name}: opaque config file is forbidden")
            environment = service.get("environment", [])
            require(isinstance(environment, (dict, list)), f"{name}: invalid environment")
            keys = (
                environment.keys()
                if isinstance(environment, dict)
                else [item.split("=", 1)[0] for item in arguments(environment)]
            )
            require(
                not SESSION_ENV.intersection(keys),
                f"{name}: session environment override is forbidden",
            )
            expires = [
                arg for arg in args
                if arg.lstrip("-").split("=", 1)[0] == "cookie-expire"
            ]
            require(expires == [EXPIRE], f"{name}: cookie expiry must be exactly '{EXPIRE}'")
            scopes = [arg for arg in args if arg.lstrip("-").split("=", 1)[0] == "scope"]
            require(scopes == [SCOPE], f"{name}: scope must be exactly '{SCOPE}'")
            require(set(SCOPE.split("=", 1)[1].split()) == SCOPES, "scope anchor drift")
    require(REQUIRED <= seen, "required HostDash oauth2-proxy service missing")
    require(set(LISTED) == set(OPEN_ROUTES), "open routes are pinned for every listed proxy")
    require(set(LISTED) <= seen, "a proxy with an address list is missing")
    require(WORKSHOP_AUTH in seen, "the workshop's proxy is missing")
    check_workshop(services)
    check_workshop_file(nix_sources())
    check_workshop_host(services, TRAEFIK_FILE.read_bytes())
    return proxies


def denied_or_idp(status: int, location: str) -> bool:
    if status in (401, 403):
        return True
    if status != 302:
        return False
    try:
        target = urlsplit(location)
        return (
            target.scheme == "https"
            and target.hostname == "auth.inspr.at"
            and target.port in (None, 443)
            and target.username is None
            and target.password is None
        )
    except ValueError:
        return False


def anonymous_get(url: str) -> tuple[int, bool]:
    target = urlsplit(url)
    connection = http.client.HTTPSConnection(target.hostname, timeout=10)
    try:
        # A fresh client per request: no cookies, authorization, proxy settings,
        # redirects, body reads, or header/body output. TLS verification stays on.
        connection.request("GET", target.path or "/")
        response = connection.getresponse()
        status = response.status
        allowed = denied_or_idp(status, response.getheader("Location", ""))
        response.close()
        return status, allowed
    except (OSError, http.client.HTTPException, ValueError):
        return 0, False
    finally:
        connection.close()


def mutations(services: dict) -> int:
    count = 0
    for name in sorted(REQUIRED):
        baseline = services[name]["command"]
        require("--email-domain=barta.com" in baseline, "missing mutation anchor")
        for replacement in (
            [],
            ["--email-domain=*"],
            ["--email-domain="],
            ["--email-domain=barta.com,*"],
            ["--email-domain", "*"],
            ["--email-domain=*.barta.com"],
            ["--email-domain=other.invalid"],
            ["--email-domain=barta.com", UNVERIFIED],
            ["--email-domain=barta.com", UNVERIFIED + "=true"],
            ["--email-domain=barta.com", UNVERIFIED + "=false"],
            ["--email-domain=barta.com", "--email-domain=*"],
        ):
            candidate = copy.deepcopy(services)
            args = candidate[name]["command"]
            index = args.index("--email-domain=barta.com")
            args[index : index + 1] = replacement
            try:
                check_services(candidate)
            except AssertionError:
                count += 1
            else:
                raise AssertionError(f"{name}: unsafe mutation accepted")
    # OPS-512: renewal, refresh-token scopes and noncanonical expiry must fail.
    for name in sorted(REQUIRED):
        for replacement in (
            [],
            ["--scope=openid email profile offline_access"],
            ["--scope=offline_access"],
            ["--scope", "openid email profile"],
            [SCOPE, SCOPE],
            [SCOPE, "--scope=openid email profile offline_access"],
            [SCOPE, "-scope=offline_access"],
        ):
            candidate = copy.deepcopy(services)
            args = candidate[name]["command"]
            index = args.index(SCOPE)
            args[index : index + 1] = replacement
            try:
                check_services(candidate)
            except AssertionError:
                count += 1
            else:
                raise AssertionError(f"{name}: noncanonical scope accepted")
        for replacement in (
            [],
            ["--cookie-expire=12h"],
            ["--cookie-expire", "2160h"],
            [EXPIRE, EXPIRE],
            [EXPIRE, "--cookie-expire=12h"],
        ):
            candidate = copy.deepcopy(services)
            args = candidate[name]["command"]
            index = args.index(EXPIRE)
            args[index : index + 1] = replacement
            try:
                check_services(candidate)
            except AssertionError:
                count += 1
            else:
                raise AssertionError(f"{name}: noncanonical expiry accepted")
        for field in ("command", "entrypoint"):
            for addition in (
                ["--cookie-refresh"],
                ["--cookie-refresh=1h"],
                ["--cookie-refresh", "1h"],
                ["--cookie-refresh=0"],
                ["--cookie-refresh", "0"],
                ["-cookie-refresh=1h"],
                ["--config=/opaque/oauth2-proxy.cfg"],
                ["--config", "/opaque/oauth2-proxy.cfg"],
                ["-config=/opaque/oauth2-proxy.cfg"],
            ):
                candidate = copy.deepcopy(services)
                candidate[name][field] = arguments(candidate[name][field]) + addition
                try:
                    check_services(candidate)
                except AssertionError:
                    count += 1
                else:
                    raise AssertionError(f"{name}: session override accepted in {field}")
        for key in sorted(SESSION_ENV):
            for environment in ([key + "=0"], [key], {key: "0"}, {key: None}):
                candidate = copy.deepcopy(services)
                candidate[name]["environment"] = environment
                try:
                    check_services(candidate)
                except AssertionError:
                    count += 1
                else:
                    raise AssertionError(f"{name}: session environment override accepted")
    # STICH-2: the address list is the only admission, and the open routes stay narrow.
    for name, listed in sorted(LISTED.items()):
        for replacement in (
            [],
            ["--authenticated-emails-file="],
            ["--email-domain=*"],
            ["--email-domain=barta.com"],
            [listed, "--email-domain=*"],
            [listed, "--email-domain", "barta.com"],
            [listed, UNVERIFIED],
            [listed, "--config=/opaque/oauth2-proxy.cfg"],
            [listed, "--reverse-proxy=true"],
            [listed, "--skip-auth-route=GET=^/"],
            [listed, "--skip-auth-route=^/api/$"],
            [listed, "--skip-auth-route=GET=^/d/[a-z]{22,128}$"],
        ):
            candidate = copy.deepcopy(services)
            args = candidate[name]["command"]
            index = args.index(listed)
            args[index : index + 1] = replacement
            try:
                check_services(candidate)
            except AssertionError:
                count += 1
            else:
                raise AssertionError(f"{name}: unsafe admission accepted")
        health, links = OPEN_ROUTES[name]
        for route, replacement in (
            # changed
            (health, ["--skip-auth-route=GET=^/health"]),
            (health, ["--skip-auth-route=^/health$"]),
            (health, ["--skip-auth-route=GET=^/healthz$"]),
            (health, ["--skip-auth-route", "GET=^/health$"]),
            (links, [links.replace("{22}", "{2}")]),
            (links, [links.replace("[A-Za-z0-9_-][A-Za-z0-9._-]*", "[A-Za-z0-9._-]+")]),
            (links, [links.removesuffix("$")]),
            (links, [links.replace("GET=", "")]),
            # missing
            (health, []),
            (links, []),
            # additional
            (health, [health, health]),
            (links, [links, "--skip-auth-route=GET=^/kosten$"]),
            (links, [links, "-skip-auth-route=GET=^/kosten$"]),
            (links, [links, "--skip-auth-route", "GET=^/kosten$"]),
            (links, [links, "--skip-auth-regex=^/kosten$"]),
            (links, [links, "--skip-auth-preflight=true"]),
            (links, [links, "--trusted-ip=0.0.0.0/0"]),
        ):
            require(replacement != [route], f"{name}: mutation without a change")
            candidate = copy.deepcopy(services)
            args = candidate[name]["command"]
            index = args.index(route)
            args[index : index + 1] = replacement
            try:
                check_services(candidate)
            except AssertionError:
                count += 1
            else:
                raise AssertionError(f"{name}: changed open routes accepted")
        for environment in (
            ["OAUTH2_PROXY_SKIP_AUTH_ROUTES=GET=^/kosten$"],
            {"OAUTH2_PROXY_SKIP_AUTH_ROUTES": "GET=^/kosten$"},
        ):
            candidate = copy.deepcopy(services)
            candidate[name]["environment"] = environment
            try:
                check_services(candidate)
            except AssertionError:
                count += 1
            else:
                raise AssertionError(f"{name}: open routes in the environment accepted")
    # NIX-615: nothing about the workshop's two ways in changes without this test.
    key, sources = WORKSHOP_NIX.relative_to(REPO).as_posix(), nix_sources()
    for text in (
        sources[key].replace("./docker/workshop/auth.yaml", "./docker/workshop/other.yaml"),
        sources[key].replace(WORKSHOP_AUTH_INSTALLED, ""),
        sources[key] + '\nenvironment.etc."workshop-auth.yaml".text = lib.mkForce "";\n',
    ):
        require(text != sources[key], "mutation without a change")
        try:
            check_workshop_file({**sources, key: text})
        except AssertionError:
            count += 1
        else:
            raise AssertionError("another settings file for the workshop's proxy accepted")
    host = "hosts/csb1/configuration.nix"
    for text in ("# ./workshop.nix", "/* \n ./workshop.nix \n */", "] ++ lib.optionals false [\n ./workshop.nix"):
        try:
            check_workshop_file({**sources, host: sources[host].replace("./workshop.nix", text)})
        except AssertionError:
            count += 1
        else:
            raise AssertionError("a host without workshop.nix accepted")
    other = WORKSHOP.split(":")[0] + ":stichfest"
    for label in (
        "traefik.http.routers.x.rule=Host(`sd.barta.cm`)",
        "traefik.http.routers.x.rule=HostRegexp(`^.+$`)",
        "traefik.http.routers.x.rule=PathPrefix(`/api/helpers`)",
        "traefik.http.routers.x.rule=Host(`a.barta.cm`) || PathPrefix(`/`)",
        "traefik.http.routers.x.rule=(Host(`a.barta.cm`) || PathPrefix(`/`)) && Method(`GET`)",
        "traefik.http.routers.x.rule=!Host(`a.barta.cm`)",
        'traefik.http.routers.x.rule=Host(`a.barta.cm`) && Path("/\\"") || PathPrefix("/")',
        'traefik.http.routers.x.rule=Host("a.barta.cm")',
        "traefik.http.routers.x.rule=PathPrefix(`/`) && !(Host(`a.barta.cm`))",
        "traefik.http.middlewares.workshop-headers.headers.customrequestheaders.X-Workshop-User=x",
        "traefik.http.routers.x.service=workshop",
        "traefik.http.middlewares.x.redirectregex.replacement=https://SD.barta.cm/",
        "homepage.href=https://sd.barta.cm",
        "traefik.tcp.routers.x.rule=HostSNI(`*`)",
        "traefik.tcp.routers.x.entrypoints=web-secure",
        "traefik.http.routers.x.entrypoints=web-secure",
        "traefik.http.routers.x.rule=Host(`a.barta.cm`) && Path(`/)`) || PathPrefix(`/`)",
    ):
        candidate = copy.deepcopy(services)
        candidate[other]["labels"] = candidate[other]["labels"] + [label]
        try:
            check_workshop_host(candidate, TRAEFIK_FILE.read_bytes())
        except AssertionError:
            count += 1
        else:
            raise AssertionError(f"another service may take the workshop's requests: {label}")
    candidate = copy.deepcopy(services)
    candidate[other]["otherLabels"] = True
    try:
        check_workshop_host(candidate, TRAEFIK_FILE.read_bytes())
    except AssertionError:
        count += 1
    else:
        raise AssertionError("labels from a file accepted")
    dynamic = TRAEFIK_FILE.read_bytes()
    for text in (dynamic + b"\n", dynamic + b'\n      rule: "PathPrefix(`/`)"\n', dynamic.replace(b"\n", b"\r\n")):
        try:
            check_workshop_host(services, text)
        except AssertionError:
            count += 1
        else:
            raise AssertionError("Traefik's own file may take the workshop's requests")
    open_rule = "traefik.http.routers.workshop-open.rule=Host(`sd.barta.cm`)"
    for name, field, change in (
        (WORKSHOP_AUTH, "command", lambda v: v + ["--email-domain=*"]),
        (WORKSHOP_AUTH, "command", lambda v: v + ["--skip-auth-route=GET=^/healthz$"]),
        (WORKSHOP_AUTH, "command", lambda v: v + ["--reverse-proxy=true"]),
        (WORKSHOP_AUTH, "command", lambda v: [x for x in v if "authenticated-emails-file" not in x]),
        (WORKSHOP_AUTH, "command", lambda v: [x for x in v if "cookie-secure" not in x]),
        (WORKSHOP_AUTH, "environment", lambda v: ["OAUTH2_PROXY_EMAIL_DOMAINS=*"]),
        (WORKSHOP_AUTH, "entrypoint", lambda v: ["/bin/oauth2-proxy", "--email-domain=*"]),
        (WORKSHOP_AUTH, "volumes", lambda v: ["/etc/other.yaml:/etc/workshop/auth.yaml:ro", v[1]]),
        (WORKSHOP_AUTH, "ports", lambda v: ["4180:4180"]),
        (WORKSHOP, "ports", lambda v: ["3080:3080"]),
        (WORKSHOP, "networkMode", lambda v: "host"),
        (WORKSHOP, "command", lambda v: ["node", "other.mjs"]),
        (WORKSHOP, "entrypoint", lambda v: ["/bin/sh"]),
        (WORKSHOP, "volumes", lambda v: [x.replace("/csb1-docker/workshop:", "/csb1-docker/other:") for x in v]),
        (WORKSHOP_AUTH, "labels", lambda v: [x for x in v if not x.startswith("ops.")]),
        (WORKSHOP_AUTH, "labels", lambda v: [x.replace("ops.auth-config-sha256=", "ops.auth-config-sha256=0") for x in v]),
        (WORKSHOP, "networks", lambda v: v + ["hausv-proxy"]),
        (WORKSHOP, "environment", lambda v: [x for x in v if x != "SD_ONLINE=1"]),
        (WORKSHOP, "environment", lambda v: [x.replace("https://sd.barta.cm", "https://example.org") for x in v]),
        (WORKSHOP, "whole", lambda v: v | {"env_file": ["/run/agenix/other-env"]}),
        (WORKSHOP, "whole", lambda v: v | {"container_name": "other"}),
        (WORKSHOP, "whole", lambda v: v | {"image": "workshop:5000/team/other:1"}),
        (WORKSHOP, "whole", lambda v: v | {"image": v["image"] + "@sha256:" + "0" * 64}),
        (WORKSHOP, "whole", lambda v: v | {"image": "workshop:latest"}),
        (WORKSHOP, "whole", lambda v: v | {"image": "workshop"}),
        (WORKSHOP, "whole", lambda v: {key: value for key, value in v.items() if key != "image"}),
        (WORKSHOP, "whole", lambda v: v | {"pull_policy": "always"}),
        (WORKSHOP, "whole", lambda v: v | {"command": []}),
        (WORKSHOP, "whole", lambda v: {key: value for key, value in v.items() if key != "healthcheck"}),
        (WORKSHOP, "whole", lambda v: {key: value for key, value in v.items() if key != "read_only"}),
        (WORKSHOP_AUTH, "whole", lambda v: v | {"image": "quay.io/oauth2-proxy/oauth2-proxy:latest"}),
        (WORKSHOP_AUTH, "whole", lambda v: v | {"env_file": []}),
        (WORKSHOP_AUTH, "networks", lambda v: v[:1]),
        (WORKSHOP_AUTH, "labels", lambda v: v + ["traefik.http.routers.second.rule=PathPrefix(`/`)"]),
        (WORKSHOP_AUTH, "labels", lambda v: [x.replace("server.port=4180", "server.port=3080") for x in v]),
        (WORKSHOP_AUTH, "labels", lambda v: [x for x in v if "X-Robots-Tag" not in x]),
        (WORKSHOP, "labels", lambda v: [x.replace("priority=1000", "priority=1") for x in v]),
        (WORKSHOP, "labels", lambda v: [x for x in v if "stsSeconds" not in x]),
        (WORKSHOP, "labels", lambda v: v + [open_rule]),
        (WORKSHOP, "labels", lambda v: [x.replace("Path(`/api/game/set`)", "PathPrefix(`/`)") for x in v]),
        (WORKSHOP, "labels", lambda v: [x.replace("(Method(`GET`) && Path(`/api/game/set`))", "Path(`/api/game/set`)") for x in v]),
        (WORKSHOP, "labels", lambda v: [x.replace("Path(`/api/helpers/version`)", "PathPrefix(`/api/helpers`)") for x in v]),
        (WORKSHOP, "labels", lambda v: v + ["traefik.http.middlewares.workshop-api-rate.ratelimit.average=0"]),
        (WORKSHOP, "labels", lambda v: v + ["traefik.tcp.routers.workshop-tcp.entrypoints=web-secure"]),
        (WORKSHOP, "labels", lambda v: v + ["traefik.http.routers.second.entrypoints=web-secure"]),
        *((WORKSHOP, "labels", lambda v, gone=label: [x for x in v if x != gone]) for label in sorted(WORKSHOP_LABELS)),
    ):
        candidate = copy.deepcopy(services)
        candidate[name][field] = change(candidate[name][field])
        if field != "whole":
            candidate[name]["whole"][{"networkMode": "network_mode"}.get(field, field)] = candidate[name][field]
        require(candidate[name][field] != services[name][field], f"{name}: mutation without a change")
        try:
            check_services(candidate)
        except AssertionError:
            count += 1
        else:
            raise AssertionError(f"{name}: changed {field} accepted")
    # A proxy on a newly discovered host must also satisfy the generic rule.
    for args in ([], ["--email-domain=*"], ["--email-domain=barta.com", UNVERIFIED]):
        candidate = copy.deepcopy(services)
        candidate["future:auth"] = {
            "image": "quay.io/oauth2-proxy/oauth2-proxy:v7.15.3",
            "command": args,
            "entrypoint": [],
        }
        try:
            check_services(candidate)
        except AssertionError:
            count += 1
        else:
            raise AssertionError("future proxy mutation accepted")
    return count


def check_live_contract() -> int:
    cases = (
        (302, "https://auth.inspr.at/oauth/v2/authorize?state=fixture", True),
        (401, "", True),
        (403, "", True),
        (200, "", False),
        (202, "", False),
        (301, "https://auth.inspr.at/", False),
        (302, "", False),
        (302, "/oauth2/start", False),
        (302, "https://auth.inspr.at.other.invalid/", False),
        (302, "http://auth.inspr.at/", False),
        (302, "https://auth.inspr.at:444/", False),
        (302, "https://user@auth.inspr.at/", False),
        (302, "https://[invalid/", False),
        (500, "", False),
        (0, "", False),
    )
    for status, location, expected in cases:
        response = Mock(status=status)
        response.getheader.return_value = location
        with patch.object(http.client, "HTTPSConnection") as factory:
            connection = factory.return_value
            connection.getresponse.return_value = response
            require(
                anonymous_get(LIVE_URLS[1]) == (status, expected), "live verdict drift"
            )
            factory.assert_called_once_with("cs0.barta.cm", timeout=10)
            connection.request.assert_called_once_with("GET", "/joe/")
            response.read.assert_not_called()
            response.close.assert_called_once()
            connection.close.assert_called_once()
    with patch.object(http.client, "HTTPSConnection") as factory:
        factory.return_value.request.side_effect = OSError("offline fixture")
        require(anonymous_get(LIVE_URLS[0]) == (0, False), "network failure accepted")
        factory.return_value.close.assert_called_once()
    # Exercise the actual --live entry point offline, including failure exit
    # status and continued probing after failure. Its stdout stays codes only.
    for results, expected_exit, expected_output in (
        ([(302, True), (401, True), (403, True)], 0, "302\n401\n403\n"),
        ([(200, False), (0, False), (403, True)], 1, "200\n000\n403\n"),
    ):
        output = io.StringIO()
        with (
            patch.object(sys, "argv", ["T104", "--live"]),
            patch(__name__ + ".anonymous_get", side_effect=results) as probe,
            redirect_stdout(output),
        ):
            require(main() == expected_exit, "live mode exit status drift")
        require(output.getvalue() == expected_output, "live mode output is not codes only")
        require(
            [call.args[0] for call in probe.call_args_list] == list(LIVE_URLS),
            "live mode did not probe all three URLs in order",
        )
    return len(cases) + 3


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live",
        action="store_true",
        help="OPS only, after the switch; print status codes only",
    )
    args = parser.parse_args()
    if args.live:
        passed = True
        for url in LIVE_URLS:
            status, allowed = anonymous_get(url)
            print(f"{status:03d}")
            passed = passed and allowed
        return 0 if passed else 1

    services, specs = load_services()
    proxies = check_services(services)
    rejected = mutations(services)
    live_cases = check_live_contract()
    workflow = (REPO / ".github/workflows/check.yml").read_text()
    require(
        workflow.count("run: python3 tests/T104-oauth2-proxy-email-domain.py") == 1,
        "CI wiring missing or duplicated",
    )
    print(
        f"T104: PASS specs={specs} proxies={proxies} "
        f"mutations={rejected} live_fixtures={live_cases}"
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (AssertionError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"T104: FAIL {error}", file=sys.stderr)
        sys.exit(1)
