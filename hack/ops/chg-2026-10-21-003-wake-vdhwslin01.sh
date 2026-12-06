#!/bin/bash
# chg-2026-10-21-003: wake vdhwslin01 on Mon 2026-10-26 before 16:00 local (Sander via Larry 21-10, AGR-114).
# Run by launchd job net.vdhict.chg-2026-10-21-003-wake-vdhwslin01 on the Mini (15:30 local).
# Route: HA button.wake_on_lan_d8_bb_c1_94_90_c0 (proven 2026-10-13: press 08:52Z -> tracker home 09:06Z).
# The box is LUKS-encrypted: WoL brings it to the initramfs unlock prompt (tcp 2222). A full boot (tcp 22)
# needs Sander's passphrase / unlock-and-wait.sh; the team holds none. Never prints the HA token.
# Usage: $0 dry   -> read-only: HA reachable, button exists, control port + box ports probed. No press.
#        $0 real  -> only on 2026-10-26: press once, poll 2222/22 for 25 min, log result, unload own job.
set -u
MODE="${1:-dry}"
REPO=/Users/sheijden/Code/homelab-migration/vdhinfra
LOG="$REPO/ops/evidence/chg-2026-10-21-003/wake-$(date -u +%Y%m%dT%H%M%SZ)-$MODE.txt"
HA=http://172.16.2.237:8123/api
BTN=button.wake_on_lan_d8_bb_c1_94_90_c0
BOX=172.16.3.205
LABEL=net.vdhict.chg-2026-10-21-003-wake-vdhwslin01
TOKFILE=/Users/sheijden/Code/homelab-migration/config/hasskey
mkdir -p "$(dirname "$LOG")"
exec >>"$LOG" 2>&1
say() { echo "$(date -u +%FT%TZ) $*"; }
probe() { /usr/bin/nc -z -G 3 "$1" "$2" >/dev/null 2>&1 && echo open || echo closed; }

say "mode=$MODE host=$(hostname)"
say "control 172.16.2.240:6443 $(probe 172.16.2.240 6443)"
code=$(/usr/bin/curl -sS -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $(cat "$TOKFILE")" "$HA/states/$BTN")
say "HA GET $BTN http=$code"
say "box before: 2222=$(probe $BOX 2222) 22=$(probe $BOX 22)"

if [ "$MODE" != real ]; then say "dry run, no press"; exit 0; fi
if [ "$(date +%F)" != 2026-10-26 ]; then say "not 2026-10-26, refusing"; exit 0; fi

result=fail
if [ "$(probe $BOX 22)" = open ] || [ "$(probe $BOX 2222)" = open ]; then
  say "box already up, no press"; result=already-up
else
  pc=$(/usr/bin/curl -sS -o /dev/null -w '%{http_code}' -X POST -H "Authorization: Bearer $(cat "$TOKFILE")" \
       -H 'Content-Type: application/json' -d "{\"entity_id\":\"$BTN\"}" "$HA/services/button/press")
  say "HA button.press http=$pc"
  for i in $(seq 1 50); do
    sleep 30
    p22=$(probe $BOX 22); p2222=$(probe $BOX 2222)
    if [ "$p22" = open ]; then result=booted-22; break; fi
    if [ "$p2222" = open ]; then result=unlock-prompt-2222; break; fi
  done
fi
say "result=$result box after: 2222=$(probe $BOX 2222) 22=$(probe $BOX 22)"
case "$result" in fail) ev=executed; st="FAILED: no answer on 2222/22 within 25 min" ;; *) ev=validated; st="$result" ;; esac
(cd "$REPO" && ./ops/ops change event chg-2026-10-21-003 "$ev" --actor k8s-engineer --payload-json "{\"wake\":\"$st\",\"evidence\":\"${LOG#$REPO/}\"}") \
  || say "ops event failed"
/bin/launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
