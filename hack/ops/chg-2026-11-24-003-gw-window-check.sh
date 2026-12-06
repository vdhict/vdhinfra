#!/usr/bin/env bash
# chg-2026-11-24-003 / tsk-2026-11-17-110: gateway gate before each tenant step of a v13c wake (addendum 197, UDM self-update window).
# Read-only. One GET of stat/device on the UDM (integration API key from the config file; the key goes to curl as a header via
# process substitution, never in argv, never on disk, never printed). Prints only: now (UTC), gateway type/model/version, uptime,
# start time. Exit:
#   0 = GO: now is outside 00:45-01:15Z, the gateway answered, uptime >= MIN_UP, and (with --since) it did not start after --since;
#   3 = WAIT: now is inside the UDM self-update window 00:45:00-01:14:59Z (no run start, regrant or cut);
#   1 = NO-GO: read failed / no gateway in the answer / uptime < MIN_UP / started after --since (a reboot during the run = environment).
# Usage: chg-2026-11-24-003-gw-window-check.sh [--since <ISO-8601 UTC, e.g. 2026-12-05T00:20:00Z>]
# Test hooks (offline test only): GW_STATDEV_FILE = a stat/device JSON fixture instead of the GET; GW_NOW_EPOCH = a fake clock.
set -uo pipefail
MIN_UP=${MIN_UP:-900}
SINCE=""
if [ "$#" -eq 2 ] && [ "$1" = --since ]; then SINCE=$2; elif [ "$#" -ne 0 ]; then echo "usage: $0 [--since <ISO UTC>]"; exit 2; fi
NOW=${GW_NOW_EPOCH:-$(date -u +%s)}
HM=$(date -u -r "$NOW" +%H%M)
echo "now $(date -u -r "$NOW" +%Y-%m-%dT%H:%M:%SZ) (HHMM UTC $HM)"
if [ "$HM" -ge 0045 ] && [ "$HM" -lt 0115 ]; then
  echo "GW WINDOW CHECK: WAIT (inside the UDM self-update window 00:45-01:15Z: no run start, regrant or cut)"; exit 3
fi
if [ -n "${GW_STATDEV_FILE:-}" ]; then
  BODY=$(cat "$GW_STATDEV_FILE" 2>/dev/null) || { echo "GW WINDOW CHECK: NO-GO (fixture unreadable)"; exit 1; }
else
  KF=/Users/sheijden/Code/homelab-migration/config/unifi-api-key
  [ -r "$KF" ] || { echo "GW WINDOW CHECK: NO-GO (API key file not readable)"; exit 1; }
  BODY=$(curl -sk --max-time 20 -H @<(printf 'X-API-KEY: %s\n' "$(cat "$KF")") "https://172.16.2.1/proxy/network/api/s/default/stat/device") \
    || { echo "GW WINDOW CHECK: NO-GO (read failed, curl rc $?)"; exit 1; }
fi
printf '%s' "$BODY" | python3 -I -c '
import json, sys, datetime
now, min_up, since = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
try:
    d = json.load(sys.stdin)
except ValueError:
    print("GW WINDOW CHECK: NO-GO (answer is not JSON)"); sys.exit(1)
gws = [x for x in (d.get("data") if isinstance(d, dict) else None) or [] if isinstance(x, dict) and x.get("type") in ("udm", "ugw", "uxg")]
if len(gws) != 1:
    print("GW WINDOW CHECK: NO-GO (gateways in answer: %d)" % len(gws)); sys.exit(1)
g = gws[0]
up = g.get("uptime")
if not isinstance(up, int):
    print("GW WINDOW CHECK: NO-GO (no uptime)"); sys.exit(1)
start = now - up
iso = lambda t: datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
print("gateway %s %s version %s uptime %ds started ~%s" % (g.get("type"), g.get("model"), g.get("version"), up, iso(start)))
if up < min_up:
    print("GW WINDOW CHECK: NO-GO (uptime %ds < %ds: fresh restart)" % (up, min_up)); sys.exit(1)
if since:
    try:
        s = int(datetime.datetime.fromisoformat(since.replace("Z", "+00:00")).timestamp())
    except ValueError:
        print("GW WINDOW CHECK: NO-GO (--since is not ISO-8601)"); sys.exit(1)
    if start > s + 60:
        print("GW WINDOW CHECK: NO-GO (gateway started after --since %s: reboot during the run = environment)" % iso(s)); sys.exit(1)
    print("no gateway restart since %s" % iso(s))
print("GW WINDOW CHECK: GO")
' "$NOW" "$MIN_UP" "$SINCE"
