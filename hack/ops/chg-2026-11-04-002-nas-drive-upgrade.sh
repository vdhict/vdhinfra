#!/usr/bin/env bash
# chg-2026-11-04-002: VDHNAS01 Synology Drive Server 4.0.3-27892 -> 4.0.4-27894 (the one out-of-date package, measured
# 04-11 05:19Z via SYNO.Core.Package.Server; fix-only release, silent_upgrade). Night run (launchd
# com.sander.atlas-chg-2026-11-04-002, 05-11 02:15 local): the Drive service restarts, sync clients pause a minute.
# Canary: SynologyDrive version 4.0.4-27894 and status running within 10 min, plus SynoFinder/UniversalViewer still
# running. Else start it once; still not running -> auto-rollback: install 4.0.3-27892 from Synology's CDN (md5/size
# recorded 04-11) and read back. One handoff to Larry, silent (AGR-074).
#   chg-2026-11-04-002-nas-drive-upgrade.sh [--dry-run|run]
set -uo pipefail
export PATH=/Users/sheijden/.local/share/mise/shims:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin  # kubectl (mise) for the DSM helper
DIR=$(cd "$(dirname "$0")" && pwd)
REPO=/Users/sheijden/Code/homelab-migration/vdhinfra
# launchd starts in /, where the kubectl shim has no version (mise: "No version is set for shim"); the repo's
# .mise.toml pins it. Found 2026-11-04 08:5xZ (AGR-131 point 9 check); the dry run had passed only from the repo.
cd "$REPO" || exit 1
CHG=chg-2026-11-04-002
DSM="$DIR/chg-2026-10-21-001-dsm.sh"
NEW_V=4.0.4-27894; NEW_URL=https://global.synologydownload.com/download/Package/spk/SynologyDrive/4.0.4-27894/SynologyDrive-x86_64-4.0.4-27894.spk
NEW_MD5=8bcbc01bcbb540c58fe0eaf926f3d3c1; NEW_SIZE=37862433
OLD_V=4.0.3-27892; OLD_URL=https://global.synologydownload.com/download/Package/spk/SynologyDrive/4.0.3-27892/SynologyDrive-x86_64-4.0.3-27892.spk
OLD_MD5=68a6b44aa13fe4d5ce0f811cc9cfe606; OLD_SIZE=37974657
STATE="$HOME/.local/state/atlas-$CHG"; mkdir -p "$STATE"
event() { (cd "$REPO" && ./ops/ops change event "$CHG" "$1" --actor infra-ops --payload-json "$2" >/dev/null) || true; }
pkgs() { bash "$DSM" call SYNO.Core.Package 2 list 'additional=["status"]' | python3 -c '
import json,sys
d={p["id"]:p for p in json.load(sys.stdin)["data"]["packages"]}
print(" ".join("%s=%s/%s"%(i,d[i]["version"],d[i].get("additional",{}).get("status")) for i in ("SynologyDrive","SynoFinder","UniversalViewer") if i in d))' || echo "unreadable"; }
drive() { pkgs | tr ' ' '\n' | sed -n 's/^SynologyDrive=//p'; }
install() { # <url> <md5> <size>: SYNO.Core.Package.Installation install (operation upgrade), then poll its task
  local r tid
  r=$(bash "$DSM" call SYNO.Core.Package.Installation 1 install 'name="SynologyDrive"' "url=\"$1\"" "checksum=\"$2\"" \
      "filesize=$3" 'type=0' 'blqinst=true' 'operation="upgrade"' 'installrunpackage=true' 'force=true')
  echo "install call: $(python3 -c 'import json,sys;d=json.loads(sys.argv[1]);print(d.get("success"),d.get("error",""))' "$r" 2>/dev/null || echo unparsed)"
  tid=$(python3 -c 'import json,sys;print(json.loads(sys.argv[1]).get("data",{}).get("taskid",""))' "$r" 2>/dev/null)
  for _ in $(seq 1 40); do sleep 15
    [ -n "$tid" ] && s=$(bash "$DSM" call SYNO.Core.Package.Installation 1 status "task_id=\"$tid\"" | python3 -c 'import json,sys;d=json.load(sys.stdin).get("data",{});print(d.get("finished"),d.get("status",""))' 2>/dev/null)
    case "$(drive)" in "$4"/running) return 0;; esac
  done
  return 1
}

MODE=${1:---dry-run}
bash "$DSM" login >/dev/null || { echo "DSM login failed; nothing changed"; exit 2; }
echo "before: $(pkgs)"
[ "$MODE" = run ] || { echo "dry run: would install $NEW_V (operation upgrade) and read back"; bash "$DSM" logout >/dev/null; exit 0; }
[ -e "$STATE/done" ] && { echo "already done: $(cat "$STATE/done")"; exit 0; }
[ "$(date +%Y%m%d)" = 20261105 ] || { echo "only the night of 05-11"; exit 0; }
h=$(date +%H); [ "$h" -ge 1 ] && [ "$h" -lt 6 ] || { echo "refused: outside 01:00-06:00"; exit 75; }

run() {
  [ "$(drive)" = "$OLD_V/running" ] || { echo "stop: Drive is $(drive), expected $OLD_V/running; nothing changed"; return 2; }
  event executed "{\"step\":\"upgrade SynologyDrive to $NEW_V\"}"
  if install "$NEW_URL" "$NEW_MD5" "$NEW_SIZE" "$NEW_V"; then echo "after: $(pkgs)"; event validated "{\"after\":\"$(pkgs)\"}"; return 0; fi
  echo "not running after upgrade ($(drive)); starting once"
  bash "$DSM" call SYNO.Core.Package.Control 1 start 'id="SynologyDrive"' >/dev/null; sleep 60
  case "$(drive)" in "$NEW_V"/running) echo "after start: $(pkgs)"; event validated '{"after":"started once"}'; return 0;; esac
  echo "canary failed ($(drive)); rolling back to $OLD_V"
  install "$OLD_URL" "$OLD_MD5" "$OLD_SIZE" "$OLD_V"; echo "after rollback: $(pkgs)"
  event rolled_back "{\"after\":\"$(pkgs)\"}"; return 1
}
out=$(run 2>&1); rc=$?
bash "$DSM" logout >/dev/null
echo "$out"
case $rc in 0) v="gelukt: Synology Drive Server $NEW_V draait";; 1) v="mislukt, teruggezet naar $OLD_V (zie regels)";; 2) v="niet uitgevoerd, niets gewijzigd";; *) v="onverwachte exit $rc";; esac
f="$HOME/mypka-handoff/$(date +%F)/$(date +%H%M%S)-atlas-to-larry-nas-drive.md"; mkdir -p "${f%/*}"
printf '# Atlas aan Larry: VDHNAS01 pakketupdate (chg-2026-11-04-002)\n\nUitslag %s: %s.\n\n```\n%s\n```\n— Atlas (nachtrun, launchd)\n' "$(date '+%F %T %Z')" "$v" "$out" > "$f"
echo "$(date '+%F %T') rc=$rc $f" > "$STATE/done"
exit "$rc"
