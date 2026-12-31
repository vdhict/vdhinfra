#!/usr/bin/env bash
# Slim Home Assistant CLI — one line per fact, no JSON pretty-print.
# Usage: ha-cli.sh <subcommand> [args]
# Source ../config/hasskey for the long-lived token.
set -euo pipefail

HA_URL="${HA_URL:-http://172.16.2.237:8123/api}"
# Token choice (tsk-2026-11-22-109): the team account mypka-team (non-owner, non-admin) is the default, so
# everything the team does logs as mypka-team. An explicit HA_TOKEN_FILE wins; HA_ADMIN=1 selects the owner token
# (config/hasskey). `call` and `ws` fall back to the owner token by themselves only when the team account is
# refused (unauthorized), and say so on stderr.
HA_TOKEN_TEAM="${HA_TOKEN_TEAM:-$HOME/.config/pka-ha/token}"
HA_TOKEN_OWNER="${HA_TOKEN_OWNER:-$HOME/Code/homelab-migration/config/hasskey}"
# HA_NO_FALLBACK=1 marks "no automatic owner retry" (explicit file, owner already chosen, or the retry itself).
if [ -n "${HA_TOKEN_FILE:-}" ]; then HA_NO_FALLBACK=1
elif [ "${HA_ADMIN:-0}" = 1 ]; then HA_TOKEN_FILE="$HA_TOKEN_OWNER"; HA_NO_FALLBACK=1
elif [ ! -r "$HA_TOKEN_TEAM" ]; then
  echo "ha-cli: team token $HA_TOKEN_TEAM not readable, using the OWNER token" >&2
  HA_TOKEN_FILE="$HA_TOKEN_OWNER"; HA_NO_FALLBACK=1
else HA_TOKEN_FILE="$HA_TOKEN_TEAM"; fi
CATALOG_PATH="${HA_CATALOG:-$HOME/Code/homelab-migration/vdhinfra/.claude/ha-entities.json}"

# kubectl via mise, resolved from the repo that carries .mise.toml.
# ha-cli.sh lives one level up where there is no mise config, so a bare
# `mise exec -- kubectl` fails with "couldn't exec process".
KREPO="${KREPO:-/Users/sheijden/Code/homelab-migration/vdhinfra}"
_kubectl() { (cd "$KREPO" && mise exec -- kubectl "$@"); }

_token() { cat "$HA_TOKEN_FILE"; }
# The token never goes into an argv (wq-076, Argus chg-005 C7). curl reads the
# Authorization header from a process-substitution fd (-H @file); printf is a
# shell builtin, so no process carries the token on its command line.
_token_line() { printf '%s\n' "$(_token)"; }
_auth()  { printf 'Authorization: Bearer %s\n' "$(_token)"; }
_get()   { curl -fsS -H @<(_auth) "$HA_URL$1"; }
_post()  { curl -fsS -H @<(_auth) -H "Content-Type: application/json" -X POST -d "${2:-\{\}}" "$HA_URL$1"; }
_del()   { curl -fsS -H @<(_auth) -X DELETE "$HA_URL$1"; }

cmd_state() {  # state <entity_id>
  _get "/states/$1" | jq -r '
    if .message then "ERR: \(.message)"
    else "\(.entity_id) = \(.state)  (\(.attributes.friendly_name // "-"))" end'
}

cmd_states() {  # states <regex>  — match against entity_id (case-insensitive)
  _get "/states" | jq -r --arg p "$1" '
    .[] | select(.entity_id | test($p; "i"))
    | "\(.entity_id) = \(.state)  (\(.attributes.friendly_name // "-"))"
  ' | sort
}

cmd_attr() {  # attr <entity_id> [attr_name]
  if [ $# -ge 2 ]; then
    _get "/states/$1" | jq -r --arg a "$2" '.attributes[$a] // "<missing>"'
  else
    _get "/states/$1" | jq -r '.attributes | to_entries[] | "\(.key) = \(.value)"'
  fi
}

# Admin-only calls go to the owner token at once (tsk-2026-12-20-995). A first try with the non-admin team
# account is logged by HA as "invalid authentication" from the caller's (SNATed node) address and counts toward
# a login ban if login_attempts_threshold is ever set. The retry on 401 below stays as a safety net.
_admin_service() {  # <domain> <name>: reloads, check_config, restart, stop need admin
  case "$2" in reload*|check_config|restart|stop) return 0;; esac; return 1; }
_admin_ws() {  # <ws type>
  case "$1" in config/*|auth/*|system_log/*|lovelace/config/save|lovelace/config/delete|lovelace/dashboards/*|lovelace/resources*|repairs/*) return 0;; esac; return 1; }

cmd_call() {  # call <domain.service> [json_data]
  local svc="$1" data="${2:-}"
  [ -z "$data" ] && data='{}'
  local domain="${svc%%.*}" name="${svc##*.}"
  case "$svc" in homeassistant.restart|homeassistant.stop)  # planned HA work: the standby must not take over (maintenance flag, 20 min)
    "$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}" 2>/dev/null || echo "${BASH_SOURCE[0]}")")" && pwd)/../ha-twin/standby-maint.sh" set 20 "ha-cli $svc" || true;; esac
  local out code
  if [ -z "${HA_NO_FALLBACK:-}" ] && _admin_service "$domain" "$name" && [ -r "$HA_TOKEN_OWNER" ]; then
    HA_NO_FALLBACK=1 HA_TOKEN_FILE="$HA_TOKEN_OWNER" cmd_call "$svc" "$data"; return $?
  fi
  out=$(curl -sS -w '\n%{http_code}' -H @<(_auth) -H "Content-Type: application/json" -X POST -d "$data" "$HA_URL/services/$domain/$name") || return 1
  code="${out##*$'\n'}"; out="${out%$'\n'*}"
  if { [ "$code" = 401 ] || [ "$code" = 403 ]; } && [ -z "${HA_NO_FALLBACK:-}" ]; then
    echo "ha-cli: team account refused $svc ($code), retrying with the OWNER token (logs as owner)" >&2
    HA_NO_FALLBACK=1 HA_TOKEN_FILE="$HA_TOKEN_OWNER" cmd_call "$svc" "$data"; return $?
  fi
  [ "${code:0:1}" = 2 ] || { echo "ERR: HTTP $code" >&2; return 22; }
  printf '%s' "$out" | jq -r '.[]?.entity_id // empty' | head -20
}

cmd_on()      { local d="${1%%.*}"; cmd_call "$d.turn_on" "{\"entity_id\":\"$1\"}"; }
cmd_off()     { local d="${1%%.*}"; cmd_call "$d.turn_off" "{\"entity_id\":\"$1\"}"; }
cmd_trigger() { cmd_call "automation.trigger" "{\"entity_id\":\"$1\"}"; }
cmd_reload()  { cmd_call "automation.reload"; }

cmd_history() {  # history <entity_id> [hours_back=24] — summary only
  local e="$1" h="${2:-24}"
  local start end; start=$(date -u -v-"${h}"H +"%Y-%m-%dT%H:%M:%SZ")
  end=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
  _get "/history/period/$start?filter_entity_id=$e&minimal_response&significant_changes_only&end_time=$end" \
    | jq -r '
      if length == 0 or (.[0] == null) then "no history"
      else .[0] |
        "samples: \(length)\nfirst:   \(.[0].state) @ \(.[0].last_changed)\nlast:    \(.[-1].state) @ \(.[-1].last_changed)\nuniques: \([.[].state] | unique | join(", "))"
      end'
}

cmd_logbook() {  # logbook <entity_id> [hours_back=12]
  local e="$1" h="${2:-12}"
  local start end; start=$(date -u -v-"${h}"H +"%Y-%m-%dT%H:%M:%SZ")
  end=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
  _get "/logbook/$start?entity=$e&end_time=$end" | jq -r '.[] | "\(.when)  \(.name // .entity_id)  \(.state // .message // "")"' | tail -50
}

cmd_forecast() {  # forecast <weather_entity> [hours=12] — sum precipitation, list temp range
  local e="$1" h="${2:-12}"
  local body; body=$(jq -nc --arg e "$e" '{type:"hourly", entity_id:$e}')
  curl -fsS -H @<(_auth) -H "Content-Type: application/json" \
    -X POST "$HA_URL/services/weather/get_forecasts?return_response" -d "$body" \
    | jq -r --arg e "$e" --argjson h "$h" '
      .service_response[$e].forecast[:$h] as $f
      | "rain_next_\($h)h_mm: \([$f[].precipitation] | add | (.*10|round/10))",
        "temp_range: \([$f[].temperature] | min)..\([$f[].temperature] | max)°C",
        "samples: \($f | length)"'
}

cmd_persistent() {  # persistent — list current persistent_notifications via WS
  cmd_ws "persistent_notification/get" '{}' | jq -r '.result[]? | "\(.notification_id)  \(.title)  —  \(.message[0:80])"'
}

cmd_trace() {  # trace <automation_id> — most-recent run summary
  local id="$1"
  cmd_ws "trace/list" "{\"domain\":\"automation\",\"item_id\":\"$id\"}" \
    | jq -r '.result[-1] | "state=\(.state) last_step=\(.last_step // "-") error=\(.error // "-") timestamp=\(.timestamp.start // "-")"'
}

cmd_ws() {  # ws <type> [json_extra] — exec a WS command from inside the HA pod
  local t="$1" extra="${2:-}"
  [ -z "$extra" ] && extra='{}'
  if [ -z "${HA_NO_FALLBACK:-}" ] && _admin_ws "$t" && [ -r "$HA_TOKEN_OWNER" ]; then
    HA_NO_FALLBACK=1 HA_TOKEN_FILE="$HA_TOKEN_OWNER" cmd_ws "$t" "$extra"; return $?
  fi
  local pod
  pod=$(_kubectl -n home-automation get pods -l app.kubernetes.io/name=home-assistant -o jsonpath='{.items[0].metadata.name}' 2>/dev/null)
  [ -n "$pod" ] || { echo "no HA pod" >&2; return 1; }
  # Token goes over stdin (kubectl exec -i), never into an argv, env or file
  # in the pod (wq-076, Argus chg-005 C7). The Python source and the WS
  # type/json are non-secret argv; nothing is written to the pod.
  local py
  py=$(cat <<'PY'
import json, sys, websocket
TOKEN = sys.stdin.readline().strip()
URL = "ws://localhost:8123/api/websocket"
ws = websocket.create_connection(URL, timeout=15); ws.recv()
ws.send(json.dumps({"type":"auth","access_token":TOKEN}))
assert json.loads(ws.recv())["type"]=="auth_ok"
extra = json.loads(sys.argv[2]) if len(sys.argv)>2 else {}
ws.send(json.dumps({"id":1,"type":sys.argv[1], **extra}))
while True:
    r=json.loads(ws.recv())
    if r.get("id")==1: print(json.dumps(r)); break
PY
)
  local res
  res=$(_token_line | _kubectl -n home-automation exec -i "$pod" -c app -- python3 -c "$py" "$t" "$extra")
  if [ -z "${HA_NO_FALLBACK:-}" ] && printf '%s' "$res" | jq -e '.success == false and .error.code == "unauthorized"' >/dev/null 2>&1; then
    echo "ha-cli: team account refused ws $t, retrying with the OWNER token (logs as owner)" >&2
    HA_NO_FALLBACK=1 HA_TOKEN_FILE="$HA_TOKEN_OWNER" cmd_ws "$t" "$extra"; return $?
  fi
  printf '%s\n' "$res"
}

cmd_catalog() {  # catalog [out_path] — refresh entity catalog (NDJSON, grep-friendly)
  local out="${1:-$CATALOG_PATH}"
  mkdir -p "$(dirname "$out")"
  _get "/states" | jq -c '.[] | {
    id: .entity_id,
    state: .state,
    name: (.attributes.friendly_name // null),
    unit: (.attributes.unit_of_measurement // null),
    class: (.attributes.device_class // null),
    domain: (.entity_id | split(".")[0])
  }' > "$out"
  echo "wrote $(wc -l <"$out" | tr -d ' ') entities to $out ($(du -h "$out" | cut -f1))"
}

cmd_find() {  # find <regex> [--catalog] — search the offline catalog
  local pat="$1"
  if [ ! -s "$CATALOG_PATH" ]; then
    echo "catalog missing — run: ha-cli.sh catalog" >&2; return 1
  fi
  grep -iE "$pat" "$CATALOG_PATH" | jq -r '"\(.id)  \(.state // "-")  (\(.name // "-"))"' | head -50
}

cmd_apply() {  # apply <rel_path> <local_file> — put a TWIN-TESTED config file on live HA (no restart). Needs HA_TARGET=live.
  # The only config-write path of this tool (Argus V4, tsk-2026-12-19-109): live-gate (fresh twin pass, fresh seed,
  # unchanged live hash), a hash re-check inside the same pod exec as the swap, a snapshot, live check_config with
  # rollback. The restart or reload stays the hestia flow.
  [ "${HA_TARGET:-}" = live ] || { echo "ha-cli: apply changes PRODUCTION: set HA_TARGET=live (twin first: hack/ha-twin/twin-apply.sh)" >&2; return 2; }
  [ $# -eq 2 ] || { echo "usage: HA_TARGET=live ha-cli.sh apply <rel_path> <local_file>" >&2; return 2; }
  local d
  d="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../ha-twin"; [ -f "$d/live-apply.sh" ] || d="$KREPO/hack/ha-twin"
  [ -f "$d/live-apply.sh" ] || { echo "ha-cli: live-apply.sh not found" >&2; return 1; }
  local f; f="$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"   # absolute before the cd below
  d="$(cd "$d" && pwd)"
  (cd "$KREPO" && mise exec -- env HA_TARGET=live bash "$d/live-apply.sh" "$1" "$f")
}

cmd_help() {
  cat <<EOF
ha-cli.sh — slim Home Assistant queries. Output is one line per fact.

  state <entity>                 single entity state line
  states <regex>                 multi-entity state lines, regex on entity_id
  attr <entity> [name]           one attribute, or all key=value
  history <entity> [hours=24]    sample count + first/last/uniques
  logbook <entity> [hours=12]    last 50 logbook events
  forecast <weather> [hours=12]  rain sum + temp range from get_forecasts

  call <domain.service> [json]   invoke service, returns affected entities
  on <entity>                    turn_on shortcut
  off <entity>                   turn_off shortcut
  trigger <automation>           trigger shortcut
  reload                         automation.reload
  apply <rel> <file>             twin-tested config file to live, gated, needs HA_TARGET=live (no restart)

  ws <ws_type> [json_extra]      arbitrary WS command via the HA pod
  trace <automation_id>          last run state/last_step/error
  persistent                     list persistent notifications

  catalog [out_path]             refresh offline NDJSON catalog
  find <regex>                   grep the offline catalog (no API call)

Env: HA_URL, HA_TOKEN_FILE, HA_CATALOG (override defaults).
EOF
}

main() {
  local sub="${1:-help}"; shift || true
  if declare -f "cmd_$sub" >/dev/null; then "cmd_$sub" "$@"; else
    echo "unknown subcommand: $sub" >&2; cmd_help >&2; exit 2
  fi
}
main "$@"
