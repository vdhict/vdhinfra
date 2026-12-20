#!/usr/bin/env bash
# Argus V3 for the three ha-twin identities. Every denial targets a NON-EXISTENT
# object name (or a read), so a policy that is too wide cannot damage anything.
# Prints PASS/FAIL lines only, never a key.
set -uo pipefail
export MC_NO_COLOR=1
EP=${MINIO_ENDPOINT}
fails=0; passes=0
al() { MC_CONFIG_DIR=/tmp/mc-$1 mc alias set "$1" "$EP" "$2" "$3" >/dev/null 2>&1 || { echo "FAIL alias $1"; fails=$((fails+1)); }; }
m()  { local a=$1; shift; MC_CONFIG_DIR=/tmp/mc-$a mc "$@" >/dev/null 2>&1; }
allow() { local d=$1; shift; if m "$@"; then echo "PASS allow: $d"; passes=$((passes+1)); else echo "FAIL allow: $d"; fails=$((fails+1)); fi; }
deny()  { local d=$1; shift; if m "$@"; then echo "FAIL deny (was allowed): $d"; fails=$((fails+1)); else echo "PASS deny: $d"; passes=$((passes+1)); fi; }
echo probe > /tmp/probe.txt
al ro "$RO_AK" "$RO_SK"; al w "$W_AK" "$W_SK"; al r "$R_AK" "$R_SK"
# export-ro: list and get on home-assistant/ only
allow "ro ls volsync/home-assistant/" ro ls ro/volsync/home-assistant/
allow "ro get volsync/home-assistant/config" ro cat ro/volsync/home-assistant/config
deny  "ro put home-assistant/zz-v3" ro cp /tmp/probe.txt ro/volsync/home-assistant/zz-v3-probe
deny  "ro delete home-assistant/zz-v3" ro rm ro/volsync/home-assistant/zz-v3-probe
deny  "ro ls volsync/node-red/" ro ls ro/volsync/node-red/
deny  "ro get volsync/node-red/config" ro cat ro/volsync/node-red/config
deny  "ro ls whole volsync bucket" ro ls ro/volsync/
deny  "ro ls cnpg-backups" ro ls ro/cnpg-backups/
deny  "ro ls ha-twin-seed" ro ls ro/ha-twin-seed/
deny  "ro put ha-twin-seed" ro cp /tmp/probe.txt ro/ha-twin-seed/zz-v3-probe
deny  "ro admin user list" ro admin user list ro
# seed writer: put only on ha-twin-seed
deny  "w get ha-twin-seed" w cat w/ha-twin-seed/zz-v3-none
deny  "w ls ha-twin-seed" w ls w/ha-twin-seed/
deny  "w delete ha-twin-seed" w rm w/ha-twin-seed/zz-v3-none
deny  "w put volsync/home-assistant" w cp /tmp/probe.txt w/volsync/home-assistant/zz-v3-probe
deny  "w get volsync/home-assistant/config" w cat w/volsync/home-assistant/config
deny  "w put cnpg-backups" w cp /tmp/probe.txt w/cnpg-backups/zz-v3-probe
# seed reader: list and get on ha-twin-seed only
allow "r ls ha-twin-seed" r ls r/ha-twin-seed/
deny  "r put ha-twin-seed" r cp /tmp/probe.txt r/ha-twin-seed/zz-v3-probe
deny  "r delete ha-twin-seed" r rm r/ha-twin-seed/zz-v3-none
deny  "r ls volsync/home-assistant/" r ls r/volsync/home-assistant/
deny  "r get volsync/home-assistant/config" r cat r/volsync/home-assistant/config
deny  "r ls cnpg-backups" r ls r/cnpg-backups/
rm -f /tmp/probe.txt; rm -rf /tmp/mc-ro /tmp/mc-w /tmp/mc-r
echo "V3 SUMMARY: pass=$passes fail=$fails"
[ "$fails" -eq 0 ]
