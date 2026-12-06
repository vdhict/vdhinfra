#!/usr/bin/env bash
# chg-2026-11-04-001: find which IoT channel lock blocks AP04 ch 11 (api.err.RadioChannelLockedByIot, chg-2026-11-02-003)
# and take the smallest step. Measured 04-11 05:35: VDHIOT (all APs, 0 clients on AP04) and VDHPRINT (AP04 only, 1
# client: U1) both have enhanced_iot + iot_channel_lock + iot_dtim_lock. Step A here: iot_channel_lock off on VDHPRINT
# only (enhanced_iot and DTIM lock stay), then the existing ch-11 PUT. Still refused -> VDHIOT's lock is the blocker:
# restore VDHPRINT's lock and stop. Accepted -> the ch-11 script's own readback/rollback runs; on its failure VDHPRINT's
# lock is restored too. Night window only (AGR-082, 01:00-06:00).
#   chg-2026-11-04-001-ap04-print-iotlock.sh [--dry-run|run]
set -uo pipefail
DIR=$(cd "$(dirname "$0")" && pwd)
WLAN=6ae4939883cbbf8f2e23be44   # VDHPRINT
B=https://172.16.2.1/proxy/network/api/s/default
K=$(cat /Users/sheijden/Code/homelab-migration/config/unifi-api-key)
api() { curl -sk --max-time 20 -H "X-API-KEY: $K" -H 'Content-Type: application/json' "$@"; }
lock() { api "$B/rest/wlanconf/$WLAN" | python3 -c 'import json,sys;w=json.load(sys.stdin)["data"][0];print(w["name"],"channel_lock=%s enhanced_iot=%s dtim_lock=%s"%(w.get("iot_channel_lock"),w.get("enhanced_iot"),w.get("iot_dtim_lock")))'; }
set_lock() { # <true|false>: one-field body; legacy rest/ PUTs merge (rest/device with only radio_table kept the rest).
  # No full-object round trip, so the stored passphrase never passes through this script.
  api -X PUT -d "{\"iot_channel_lock\":$1}" "$B/rest/wlanconf/$WLAN" | python3 -c 'import json,sys;m=json.load(sys.stdin)["meta"];print(m["rc"],m.get("msg",""))'
}
pp_hash() { api "$B/rest/wlanconf/$WLAN" | python3 -c 'import json,sys,hashlib;w=json.load(sys.stdin)["data"][0];print(hashlib.sha256(json.dumps({k:v for k,v in w.items() if k!="iot_channel_lock"},sort_keys=True).encode()).hexdigest()[:12])'; }
echo "before: $(lock)"
[ "${1:---dry-run}" = run ] || { echo "dry run: would set iot_channel_lock=false on VDHPRINT, then run chg-2026-11-02-003-ap04-ch11.sh run"; exit 0; }
h=$(date +%H); [ "$h" -ge 1 ] && [ "$h" -lt 6 ] || { echo "refused: outside 01:00-06:00, now $(date +%H:%M)" >&2; exit 75; }
h0=$(pp_hash)
echo "set VDHPRINT iot_channel_lock=false: $(set_lock false)"; sleep 5; echo "readback: $(lock)"
h1=$(pp_hash); echo "other WLAN fields hash before $h0 after $h1 $([ "$h0" = "$h1" ] && echo UNCHANGED || echo CHANGED)"
[ "$h0" = "$h1" ] || { echo "other fields changed; restoring lock and stopping: $(set_lock true)" >&2; exit 1; }
sleep 40
out=$(bash "$DIR/chg-2026-11-02-003-ap04-ch11.sh" run 2>&1); rc=$?
echo "$out"
if [ "$rc" != 0 ]; then
  echo "ch 11 not reached (rc=$rc); restoring VDHPRINT iot_channel_lock=true: $(set_lock true)"; sleep 5; echo "readback: $(lock)"
fi
exit "$rc"
