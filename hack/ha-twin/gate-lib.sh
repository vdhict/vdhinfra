# Shared by twin-apply.sh, live-gate.sh and live-apply.sh (sourced, bash 3.2 safe). Argus V2, V3, V5.

# Path allowlist (Argus V3): only these config files may go through the twin and the gate.
# Every segment starts with a letter, digit or underscore, so "." and ".." segments, dot-files and
# .storage can never match; secrets.yaml and auth are simply not listed.
_RE_TOP='^(automations|scripts|scenes|configuration|groups|customize)\.yaml$'
_RE_DIR='^(packages|blueprints|themes|custom_templates)/([A-Za-z0-9_][A-Za-z0-9_.-]*/)*[A-Za-z0-9_][A-Za-z0-9_.-]*\.(yaml|yml|jinja)$'
rel_ok() {
  local r=$1
  case "$r" in *..*|*//*) return 1;; esac
  [[ $r =~ $_RE_TOP ]] && return 0
  [[ $r =~ $_RE_DIR ]] && return 0
  return 1
}

# Hash of live /config/REL: 64 hex, or the literal "new" when the file does not exist.
# Returns 1 with no output when live cannot be read (unreachable counts as unknown, never as unchanged; Argus V2).
live_hash() {
  local out
  out=$(kubectl -n home-automation exec deploy/home-assistant -- sh -c \
    'if [ -f "/config/$0" ]; then sha256sum "/config/$0"; else echo new; fi' "$1" 2>/dev/null) || return 1
  out=${out%% *}
  [[ $out =~ ^[0-9a-f]{64}$ ]] || [ "$out" = new ] || return 1
  printf '%s' "$out"
}

# Seed age (Argus V5): ~/.ha-twin/seed.json {"time": epoch} is written by seed-load.sh; the twin must be younger than 24h.
seed_fresh() {
  python3 - "$HOME/.ha-twin/seed.json" <<'PY'
import json, sys, time
try:
    t = json.load(open(sys.argv[1]))["time"]
    sys.exit(0 if 0 <= time.time() - t < 86400 else 1)
except Exception:
    sys.exit(1)
PY
}
