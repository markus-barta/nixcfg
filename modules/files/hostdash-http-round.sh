#!/usr/bin/env bash
set -euo pipefail

hostdash_round_clock() { printf '%s\n' "$SECONDS"; }
hostdash_round_sleep() { sleep "$1"; }

hostdash_round_probe() {
  local raw
  raw="$(hostdash-http-probe "$1")" || raw=''
  probe="$(jq -ces '
    if length == 1 and (.[0] | type == "object")
      and (.[0].code | type == "number") and (.[0].ms | type == "number")
    then .[0] | {code, ms} else error("invalid probe") end
  ' <<<"$raw" 2>/dev/null)" || probe='{"code":0,"ms":0}'
}

hostdash_http_round() {
  if (($# % 2 != 0)); then
    printf 'hostdash-http-round: expected key/url pairs\n' >&2
    return 2
  fi
  local started now key url probe http_json='{}' i
  local -a retry_keys=() retry_urls=()
  started=$(hostdash_round_clock)
  while (($#)); do
    key=$1 url=$2
    shift 2
    hostdash_round_probe "$url"
    http_json=$(jq -c --arg key "$key" --argjson probe "$probe" \
      '. + {($key): $probe}' <<<"$http_json")
    if jq -e '.code == 0' >/dev/null <<<"$probe"; then
      retry_keys+=("$key")
      retry_urls+=("$url")
    fi
  done

  now=$(hostdash_round_clock)
  # A container recreate can give no answer: one late answer beats a false
  # fault, while a service that stays down is still reported in this run.
  if ((${#retry_keys[@]} > 0 && now - started < 10)); then
    hostdash_round_sleep 5
    for ((i = 0; i < ${#retry_keys[@]}; i++)); do
      now=$(hostdash_round_clock)
      ((now - started < 30)) || break
      hostdash_round_probe "${retry_urls[i]}"
      http_json=$(jq -c --arg key "${retry_keys[i]}" --argjson probe "$probe" \
        '. + {($key): $probe}' <<<"$http_json")
    done
  fi
  printf '%s\n' "$http_json"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  hostdash_http_round "$@"
fi
