#!/usr/bin/env bash
# chg-2026-11-22-005 C8 cleanup (wq-077, Argus chg-005 C8).
#
# Removes the team-made leftovers of chg-2026-11-22-005 (powercalc v1.27.0 +
# flightradar24 v2.6.0 swap) from the HA config PVC, plus the three
# pre-change VolumeSnapshots that change took. Targets are LITERAL and listed
# below; anything not in these case-lists is refused.
#
# Sources for every target: ops/evidence/chg-2026-11-22-005/*.txt and
# ops/changes.jsonl (executed / rolled_back events of chg-2026-11-22-005).
#
# Default: dry run (lists, sizes, guards; changes nothing).
# --apply : delete, after all guards pass.
#
# Guards (both modes; --apply refuses on any failure):
#   G1 HA healthy: /api/ answers, /api/config state RUNNING, check_config valid
#   G2 VolSync ReplicationSource home-assistant: last run Successful, < 24 h old
#   G3 live custom_components/powercalc and /flightradar24 exist (so the
#      .old dirs inside the bak dir are not the only copy)
#   G4 the bak dir contains EXACTLY the 26 expected entries (nothing foreign)
#   G5 every target is a real directory (not a symlink) directly under /config
set -euo pipefail

MODE=dry
case "${1:-}" in
  "") ;;
  --apply) MODE=apply ;;
  *) echo "usage: $0 [--apply]" >&2; exit 2 ;;
esac
[ "$#" -le 1 ] || { echo "usage: $0 [--apply]" >&2; exit 2; }

cd /Users/sheijden/Code/homelab-migration/vdhinfra
eval "$(mise env -s bash)"
HA_URL=http://172.16.2.237:8123/api
TOKF="$HOME/Code/homelab-migration/config/hasskey"
_auth() { printf 'Authorization: Bearer %s\n' "$(cat "$TOKF")"; }
NS=home-automation
POD=$(kubectl -n "$NS" get pods -l app.kubernetes.io/name=home-assistant -o jsonpath='{.items[0].metadata.name}')
[ -n "$POD" ] || { echo "REFUSE: no HA pod" >&2; exit 3; }
kx() { kubectl -n "$NS" exec "$POD" -c app -- "$@"; }

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] mode=$MODE pod=$POD"
FAIL=0

# ---- G1 HA healthy ---------------------------------------------------------
ha_health() {
  local api state cc
  api=$(curl -fsS -m 10 -H @<(_auth) "$HA_URL/" | jq -r '.message' 2>/dev/null || echo ERR)
  state=$(curl -fsS -m 10 -H @<(_auth) "$HA_URL/config" | jq -r '.state' 2>/dev/null || echo ERR)
  cc=$(curl -fsS -m 120 -H @<(_auth) -X POST "$HA_URL/config/core/check_config" | jq -r '.result' 2>/dev/null || echo ERR)
  echo "  api='$api' state=$state check_config=$cc"
  [ "$api" = "API running." ] && [ "$state" = "RUNNING" ] && [ "$cc" = "valid" ]
}
echo "G1 HA health:"; if ha_health; then echo "  G1 PASS"; else echo "  G1 FAIL"; FAIL=1; fi

# ---- G2 recent VolSync backup ----------------------------------------------
last=$(kubectl -n "$NS" get replicationsource home-assistant -o jsonpath='{.status.lastSyncTime}')
res=$(kubectl -n "$NS" get replicationsource home-assistant -o jsonpath='{.status.latestMoverStatus.result}')
sid=$(kubectl -n "$NS" get replicationsource home-assistant -o jsonpath='{.status.latestMoverStatus.logs}' | sed -n -E 's/^snapshot ([0-9a-f]+) saved$/\1/p' | tail -1)
age=$(( $(date -u +%s) - $(date -j -u -f '%Y-%m-%dT%H:%M:%SZ' "$last" +%s) ))
echo "G2 volsync: lastSyncTime=$last result=$res restic_snapshot=${sid:-none} age_s=$age"
if [ "$res" = "Successful" ] && [ -n "$sid" ] && [ "$age" -lt 86400 ]; then echo "  G2 PASS"; else echo "  G2 FAIL"; FAIL=1; fi

# ---- G3 live integrations present ------------------------------------------
if kx test -f /config/custom_components/powercalc/manifest.json && kx test -f /config/custom_components/flightradar24/manifest.json; then
  echo "G3 live powercalc+flightradar24 present: PASS"
  kx sh -c 'grep -h "\"version\"" /config/custom_components/powercalc/manifest.json /config/custom_components/flightradar24/manifest.json' | sed 's/^/  live /'
else echo "G3 FAIL: live integration dir missing"; FAIL=1; fi

# ---- G4 bak dir content is exactly the expected set ------------------------
EXPECTED_BAK='custom_components-20261122T0606Z.tar
custom_components-20261122T0607Z.tar
custom_components-20261122T0615Z.tar
custom_components-20261122T0619Z.tar
custom_components-20261122T0625Z-60825.tar
custom_components-20261122T0625Z-62673.tar
custom_components-20261122T0626Z-63127.tar
custom_components-20261122T0626Z-64172.tar
custom_components-20261122T0648Z-84702.tar
custom_components-20261122T0648Z-85484.tar
flightradar24.failed-chg-2026-11-22-005-20261122T0619Z
flightradar24.failed-chg-2026-11-22-005-20261122T0626Z-64172
flightradar24.old-chg-2026-11-22-005
powercalc.failed-chg-2026-11-22-005-20261122T0619Z
powercalc.failed-chg-2026-11-22-005-20261122T0626Z-64172
powercalc.old-chg-2026-11-22-005
verify-20261122T0606Z
verify-20261122T0607Z
verify-20261122T0615Z
verify-20261122T0619Z
verify-20261122T0625Z-60825
verify-20261122T0625Z-62673
verify-20261122T0626Z-63127
verify-20261122T0626Z-64172
verify-20261122T0648Z-84702
verify-20261122T0648Z-85484'
if kx test -d /config/custom_components.bak-chg-2026-11-22-005; then
  actual=$(kx ls -1A /config/custom_components.bak-chg-2026-11-22-005 | LC_ALL=C sort)
  if [ "$actual" = "$(printf '%s\n' "$EXPECTED_BAK" | LC_ALL=C sort)" ]; then
    echo "G4 bak dir content = expected 26 entries: PASS"
  else
    echo "G4 FAIL: bak dir content differs from expected set:"; diff <(printf '%s\n' "$EXPECTED_BAK" | LC_ALL=C sort) <(printf '%s\n' "$actual") | sed 's/^/  /' || true
    FAIL=1
  fi
else
  echo "G4 bak dir already absent"
fi

# ---- target allowlists (literal) -------------------------------------------
allowed_dir() {
  case "${1:?}" in
    /config/.cc-stage-chg-2026-11-22-005-20261122T0606Z) return 0 ;;
    /config/.cc-stage-chg-2026-11-22-005-20261122T0607Z) return 0 ;;
    /config/.cc-stage-chg-2026-11-22-005-20261122T0615Z) return 0 ;;
    /config/.cc-stage-chg-2026-11-22-005-20261122T0619Z) return 0 ;;
    /config/.cc-stage-chg-2026-11-22-005-20261122T0625Z-60825) return 0 ;;
    /config/.cc-stage-chg-2026-11-22-005-20261122T0625Z-62673) return 0 ;;
    /config/.cc-stage-chg-2026-11-22-005-20261122T0626Z-63127) return 0 ;;
    /config/.cc-stage-chg-2026-11-22-005-20261122T0626Z-64172) return 0 ;;
    /config/.cc-stage-chg-2026-11-22-005-20261122T0648Z-84702) return 0 ;;
    /config/.cc-stage-chg-2026-11-22-005-20261122T0648Z-85484) return 0 ;;
    /config/custom_components.bak-chg-2026-11-22-005) return 0 ;;
    *) return 1 ;;
  esac
}
allowed_snap() {
  case "${1:?}" in
    ha-config-pre-chg005-20261122t061543z) return 0 ;;
    ha-config-pre-chg005b-20261122t062644z) return 0 ;;
    ha-config-pre-chg005c-20261122t064849z) return 0 ;;
    *) return 1 ;;
  esac
}

# ---- per-target handlers ---------------------------------------------------
do_dir() {
  local p="${1:?}"
  allowed_dir "$p" || { echo "REFUSE: $p not in allowlist" >&2; exit 4; }
  if ! kx test -e "$p" 2>/dev/null; then echo "  [absent]  $p"; return 0; fi
  if kx test -L "$p" 2>/dev/null || ! kx test -d "$p"; then echo "REFUSE: $p is a symlink or not a dir" >&2; FAIL=1; return 0; fi
  local real; real=$(kx readlink -f "$p")
  [ "$real" = "$p" ] || { echo "REFUSE: $p resolves to $real" >&2; FAIL=1; return 0; }
  local sz; sz=$(kx du -sh "$p" | cut -f1)
  if [ "$MODE" = apply ]; then
    kx rm -rf -- "$p"
    if kx test -e "$p" 2>/dev/null; then echo "  [STILL PRESENT] $p"; FAIL=1; else echo "  [deleted] $sz  $p"; fi
  else
    echo "  [would delete] $sz  $p"
  fi
}
do_snap() {
  local n="${1:?}"
  allowed_snap "$n" || { echo "REFUSE: snapshot $n not in allowlist" >&2; exit 4; }
  local line
  line=$(kubectl -n "$NS" get volumesnapshot "$n" -o jsonpath='{.spec.source.persistentVolumeClaimName} ready={.status.readyToUse} restoreSize={.status.restoreSize} created={.metadata.creationTimestamp}' 2>/dev/null || true)
  if [ -z "$line" ]; then echo "  [absent]  snapshot $n"; return 0; fi
  case "$line" in home-assistant-config\ *) ;; *) echo "REFUSE: snapshot $n source is not home-assistant-config ($line)" >&2; FAIL=1; return 0 ;; esac
  if [ "$MODE" = apply ]; then
    kubectl -n "$NS" delete volumesnapshot "$n" --wait=true --timeout=120s >/dev/null
    if kubectl -n "$NS" get volumesnapshot "$n" >/dev/null 2>&1; then echo "  [STILL PRESENT] snapshot $n"; FAIL=1; else echo "  [deleted] snapshot $n ($line)"; fi
  else
    echo "  [would delete] snapshot $n ($line)"
  fi
}

if [ "$MODE" = apply ] && [ "$FAIL" -ne 0 ]; then
  echo "REFUSE --apply: a guard failed (see above). Nothing deleted." >&2; exit 5
fi

echo "PVC targets:"
do_dir /config/.cc-stage-chg-2026-11-22-005-20261122T0606Z
do_dir /config/.cc-stage-chg-2026-11-22-005-20261122T0607Z
do_dir /config/.cc-stage-chg-2026-11-22-005-20261122T0615Z
do_dir /config/.cc-stage-chg-2026-11-22-005-20261122T0619Z
do_dir /config/.cc-stage-chg-2026-11-22-005-20261122T0625Z-60825
do_dir /config/.cc-stage-chg-2026-11-22-005-20261122T0625Z-62673
do_dir /config/.cc-stage-chg-2026-11-22-005-20261122T0626Z-63127
do_dir /config/.cc-stage-chg-2026-11-22-005-20261122T0626Z-64172
do_dir /config/.cc-stage-chg-2026-11-22-005-20261122T0648Z-84702
do_dir /config/.cc-stage-chg-2026-11-22-005-20261122T0648Z-85484
do_dir /config/custom_components.bak-chg-2026-11-22-005
echo "VolumeSnapshots:"
do_snap ha-config-pre-chg005-20261122t061543z
do_snap ha-config-pre-chg005b-20261122t062644z
do_snap ha-config-pre-chg005c-20261122t064849z

if [ "$MODE" = apply ]; then
  echo "Readback after apply:"
  if ha_health; then echo "  readback HA PASS"; else echo "  readback HA FAIL"; FAIL=1; fi
  kx sh -c 'ls -1A /config | grep -c "chg-2026-11-22-005"' | sed 's/^/  remaining chg-005 entries in \/config: /' || true
fi
echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] RESULT mode=$MODE $([ "$FAIL" -eq 0 ] && echo PASS || echo FAIL)"
exit "$FAIL"
