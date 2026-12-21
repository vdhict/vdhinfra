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

# Copy LOCAL into a pod as /config/REL.SUFFIX and prove it arrived intact (tsk-2026-12-21-911: `kubectl exec -i` cut a
# 212 KB file at exactly 196608 bytes). Files above 128 KiB travel as a gzip stream. The pod writes REL.SUFFIX.part,
# compares its sha256 with the source, and only then renames it to REL.SUFFIX; on a mismatch the .part file is removed,
# nothing is put in place and the return code is non-zero. Usage: kube_put NAMESPACE DEPLOY REL SUFFIX LOCAL
kube_put() {
  local ns=$1 dep=$2 rel=$3 suffix=$4 local_f=$5 want mode=raw size
  want=$(sha256sum "$local_f" | cut -d' ' -f1)
  size=$(wc -c < "$local_f" | tr -d ' ')
  [ "$size" -gt 131072 ] && mode=gz
  # shellcheck disable=SC2016
  local script='rel=$0; want=$1; mode=$2; suffix=$3; cd /config || exit 1; p="$rel.part"
if [ "$mode" = gz ]; then gzip -dc > "$p"; else cat > "$p"; fi
got=$(sha256sum "$p" | cut -d" " -f1)
if [ "$got" != "$want" ]; then rm -f "$p"; echo "COPY HASH MISMATCH for $rel (got $got), not put in place" >&2; exit 7; fi
mv "$p" "$rel.$suffix"'
  if [ "$mode" = gz ]; then
    gzip -c "$local_f" | kubectl -n "$ns" exec -i "deploy/$dep" -- sh -c "$script" "$rel" "$want" "$mode" "$suffix"
  else
    kubectl -n "$ns" exec -i "deploy/$dep" -- sh -c "$script" "$rel" "$want" "$mode" "$suffix" < "$local_f"
  fi
}

# Seed age (Argus V5): the twin must have been seeded less than 24h ago. Two writers:
#   ~/.ha-twin/seed.json {"time","loaded"}  by seed-load.sh (manual reseed on the Mini)
#   ConfigMap ha-twin/ha-twin-seed-state    {"time","loaded"} by the nightly reseed CronJob (cluster side)
# "time" is the age of the seed content, "loaded" when it went into the twin. The twin holds what the NEWEST load put
# in, so only that writer's "time" counts: a fresh manual load of an old seed is not masked by an older nightly seed.
# Only when neither writer has a "loaded" (old files) is either fresh time enough. Unreadable counts as unknown, never fresh.
seed_fresh() {
  python3 - "$HOME/.ha-twin/seed.json" \
    "$(kubectl -n ha-twin get configmap ha-twin-seed-state -o jsonpath='{.data.time}' 2>/dev/null)" \
    "$(kubectl -n ha-twin get configmap ha-twin-seed-state -o jsonpath='{.data.loaded}' 2>/dev/null)" <<'PY'
import json, sys, time
def fresh(t):
    return 0 <= time.time() - float(t) < 86400
e = []  # (loaded, time)
try:
    d = json.load(open(sys.argv[1]))
    t = float(d["time"])
    try:
        l = float(d["loaded"])
    except Exception:
        l = 0.0
    e.append((l, t))
except Exception:
    pass
try:
    t = float(sys.argv[2])
    try:
        l = float(sys.argv[3])
    except Exception:
        l = 0.0
    e.append((l, t))
except Exception:
    pass
if not e:
    sys.exit(1)
if max(l for l, _ in e) > 0:
    ok = fresh(max(e)[1])
else:
    ok = any(fresh(t) for _, t in e)
sys.exit(0 if ok else 1)
PY
}

# Identity of the seed generation the twin holds now: the newest "loaded" of the two writers, "none" when unknown.
# twin-check.sh keeps its baseline per seed generation (a new seed has a new baseline).
seed_id() {
  python3 - "$HOME/.ha-twin/seed.json" "$(kubectl -n ha-twin get configmap ha-twin-seed-state -o jsonpath='{.data.loaded}' 2>/dev/null)" <<'PY'
import json, sys
c = []
try:
    c.append(float(json.load(open(sys.argv[1]))["loaded"]))
except Exception:
    pass
try:
    c.append(float(sys.argv[2]))
except Exception:
    pass
print("%d" % max(c) if c else "none")
PY
}
