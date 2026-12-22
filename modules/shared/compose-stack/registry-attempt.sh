#!/usr/bin/env bash
# OPS-789: run one registry command (docker login, compose pull) and pass its output through.
# Exit 75 when it failed and every error line says the registry was not reachable;
# otherwise exit with the command's own status (1 if that happens to be 75).
#
# "Not reachable" is exactly this list, for an https registry or token URL:
#   - the request timed out (Client.Timeout, context deadline, TLS handshake timeout)
#   - the TCP connect timed out, was refused, or had no route
#   - the DNS resolver gave no answer (timeout, SERVFAIL, resolver unreachable)
#   - an established registry connection timed out while reading
# Everything else is a real error: access denied, unknown image or tag, an unknown host name
# (NXDOMAIN), rate limits, HTTP 5xx, certificate errors, a full disk, a dead Docker daemon,
# connection resets, and any line this script does not know.
set -euo pipefail

status=0
output="$("$@" 2>&1 | while IFS= read -r line || [[ -n "$line" ]]; do
  printf '%s\n' "$line"
  printf '%s\n' "$line" >&2
done)" || status=$?
((status != 0)) || exit 0
((status != 75)) || status=1

no_route='(i/o timeout|connect: (connection timed out|connection refused|network is unreachable|no route to host))'
no_dns='(server misbehaving|Temporary failure in name resolution|(dial|read) udp .*(i/o timeout|connection refused|network is unreachable|no route to host))'
unreachable="(Get|Head|Post) \"https://[^\"]+\": (context deadline exceeded( \(Client\.Timeout exceeded while awaiting headers\))?"
unreachable+="|net/http: request canceled( while waiting for connection)? \(Client\.Timeout exceeded while awaiting headers\)"
unreachable+="|net/http: TLS handshake timeout"
unreachable+="|dial tcp( [^ ]+)?: ${no_route}|dial tcp: lookup [^ ]+( on [^ ]+)?: ${no_dns})\$"
read_timeout='read tcp [^ ]+: (i/o timeout|read: connection timed out)$'
# compose progress events and log lines that are not errors
harmless='^ .+ (Pulling|Pulled|Interrupted|Skipped( .*)?) *$|^time="[^"]*" level=(debug|info|warning) '

seen=0
while IFS= read -r line; do
  if [[ -z "$line" || "$line" =~ $harmless ]]; then
    continue
  fi
  [[ "$line" =~ $unreachable || "$line" =~ $read_timeout ]] || exit "$status"
  seen=1
done <<<"$output"
((seen)) || exit "$status"
exit 75
