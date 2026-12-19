#!/usr/bin/env bash
# chg-2026-10-23-003 disk guard for vdhmini01 (local) and vdhllmsrv01 (ssh studio-host). Larry tsk-2026-10-23-008.
# Runs from launchd on the Mini (net.vdhict.disk-guard, every 30 min).
#   < 15% free on /System/Volumes/Data: clean the team's OWN temporary data only:
#       brew cleanup, npm cache, uv cache, unused podman images (if podman exists),
#       and Claude session scratchpads under /private/tmp/claude-501 not touched for 7+ days.
#     Never touched: home directories, models (ollama), VMs, repos, backups, anything of Sander's.
#   < 10% free after that: one line to Larry in ~/mypka-handoff/<date>/ (once per host per day; silent, AGR-074).
#   Every run, whatever the free space (chg-2026-10-24-002, Larry G5): empty the team trash, i.e. remove
#   ~/.team-trash/<YYYY-MM-DD>/ folders whose folder date is more than 7 days ago. The folder name is the date the data
#   was moved there (mv keeps mtimes, so mtime would be wrong). Anything else in ~/.team-trash is left alone.
# Every cleanup writes one change event on chg-2026-10-23-003 (into the ops-log spool, see spool_event).
# Prometheus keeps MacDiskSpaceLow/Critical as the alerts.
#   Team channel (tsk-2026-12-19-136, condition 5): the same event also goes out through pka-alert --info (team topic
#   pka-team, class info: clamped silent 23:00-07:00 by pka-alert itself, AGR-074) and as a second handoff file
#   <date>-infra-to-larry-disk-<host>.md that the Larry wires read, so monitoring survives the end of the atlas-say channel.
#   disk-guard.sh [--dry-run | --test-tell HOST]   (--test-tell: only the tell step, with fake numbers; HANDOFF_DIR and
#   PKA_ALERT_BIN override the targets)
set -uo pipefail
CLEAN_BELOW=15; TELL_BELOW=10; DRY=${1:-}
ALERT="${PKA_ALERT_BIN:-$HOME/pka-alert/bin/pka-alert}"
HANDOFF="${HANDOFF_DIR:-$HOME/mypka-handoff}"
export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin

# The cleanup itself; runs on the target host (bash -s over ssh for the Studio). Prints "freed-from:<step>" lines.
CLEAN=$(cat <<'EOS'
export PATH=/opt/homebrew/bin:/usr/local/bin:$HOME/.local/share/mise/shims:/usr/bin:/bin:/usr/sbin:/sbin
step() { echo "step:$1"; }
command -v brew >/dev/null && { brew cleanup -s --prune=7 >/dev/null 2>&1; step brew; }
command -v npm >/dev/null && { npm cache clean --force >/dev/null 2>&1; step npm; }
UV=$(command -v uv || ls -d "$HOME"/.local/share/mise/installs/*uv*/latest/*/uv 2>/dev/null | head -1)
[ -n "$UV" ] && { "$UV" cache clean >/dev/null 2>&1; step uv; }
PM=$(command -v podman || ls /opt/podman/bin/podman 2>/dev/null)
[ -n "$PM" ] && "$PM" machine inspect >/dev/null 2>&1 && { "$PM" image prune -af >/dev/null 2>&1; step podman; }
# Claude session scratchpads: /private/tmp/claude-501/<project>/<session>, untouched for 7+ days.
if [ -d /private/tmp/claude-501 ]; then
  n=0
  while IFS= read -r d; do
    [[ "$d" == /private/tmp/claude-501/*/* ]] || continue
    [ -n "$(find "$d" -mtime -7 -print -quit 2>/dev/null)" ] && continue   # anything recent inside: keep
    /bin/rm -rf -- "${d:?}" && n=$((n+1))
  done < <(find /private/tmp/claude-501 -mindepth 2 -maxdepth 2 -type d -mtime +7 2>/dev/null)
  step "scratch:$n"
fi
EOS
)

# Team trash; runs on the target host. Prints "trash:<n>" (folders removed).
TRASH=$(cat <<'EOS'
T="$HOME/.team-trash"; n=0
if [ -d "$T" ]; then
  cutoff=$(date -v-7d +%Y-%m-%d)
  for d in "$T"/*/; do
    d=${d%/}; b=${d##*/}
    [[ "$b" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || continue   # only <date> folders
    [[ "$b" < "$cutoff" ]] || continue                        # 7 days or younger: keep
    /bin/rm -rf -- "${d:?}" && n=$((n+1))
  done
fi
echo "trash:$n"
EOS
)

free_pct() { # <host>
  local line
  if [ "$1" = vdhmini01 ]; then line=$(df -k /System/Volumes/Data | tail -1); else line=$(ssh -o ConnectTimeout=10 -o BatchMode=yes studio-host 'df -k /System/Volumes/Data | tail -1') || return 1; fi
  echo "$line" | awk '{printf "%d", $4*100/($2)}'
}
run_clean() { if [ "$1" = vdhmini01 ]; then bash -s <<<"$CLEAN"; else ssh -o ConnectTimeout=10 -o BatchMode=yes studio-host 'bash -s' <<<"$CLEAN"; fi; }
# Change lines go to the ops-log SPOOL, never into a checkout (2026-12-07: lines stuck in the main checkout blocked
# its pull). net.vdhict.opslog-spool-drain moves them to main via hack/ops/opslog.sh drain-spool. Same shape as
# ops/ops (compact, sorted keys); one O_APPEND write per line.
SPOOL="${OPSLOG_SPOOL:-$HOME/.local/state/opslog-spool}/ops/changes.jsonl"
spool_event() { # <chg> <payload-json>
  python3 -I -c 'import datetime as d, json, os, sys
p, chg, pl = sys.argv[1:4]
os.makedirs(os.path.dirname(p), mode=0o700, exist_ok=True)
e = {"actor": "infra-ops", "chg": chg, "event": "executed", "payload": json.loads(pl),
     "ts": d.datetime.now(d.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
fd = os.open(p, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
os.write(fd, (json.dumps(e, separators=(",", ":"), ensure_ascii=False, sort_keys=True) + "\n").encode())
os.close(fd)' "$SPOOL" "$1" "$2" >/dev/null 2>&1 || true
}
log_event() { spool_event chg-2026-10-23-003 "$1"; }

run_trash() { if [ "$1" = vdhmini01 ]; then bash -s <<<"$TRASH"; else ssh -o ConnectTimeout=10 -o BatchMode=yes studio-host 'bash -s' <<<"$TRASH"; fi; }

# One line to Larry, once per host per day: old handoff file (while Atlas runs), new team handoff file, pka-alert --info.
tell_larry() { # <host> <free%> <steps>
  local host=$1 after=$2 steps=$3 d f f2 msg
  d=$(date +%F); f="$HANDOFF/$d/$d-atlas-to-larry-disk-$host.md"; f2="$HANDOFF/$d/$d-infra-to-larry-disk-$host.md"
  [ -e "$f" ] && return 0
  mkdir -p "$(dirname "$f")"
  msg="$host still has only ${after}% free after cleaning own temp data ($steps), $(date +%H:%M). Rest needs a person: large non-team data. (chg-2026-10-23-003)"
  printf '# Atlas -> Larry: %s disk\n\n%s\n— Atlas\n' "$host" "$msg" > "$f"
  printf '# Infra -> Larry: %s disk\n\n%s\n' "$host" "$msg" > "$f2"
  [ -x "$ALERT" ] && "$ALERT" --info "disk-guard-$host" "Disk low: $host ${after}% free" "$msg" >/dev/null 2>&1
  return 0
}
if [ "$DRY" = --test-tell ]; then tell_larry "${2:-vdhmini01}" 7 "test"; exit 0; fi

for host in vdhmini01 vdhllmsrv01; do
  before=$(free_pct "$host") || { echo "$host: unreachable"; continue; }
  if [ "$DRY" != --dry-run ]; then
    t=$(run_trash "$host" | sed -n 's/^trash://p')
    [ "${t:-0}" -gt 0 ] && { echo "$host: team trash: $t folder(s) older than 7 days removed"; spool_event chg-2026-10-24-002 "{\"step\":\"team-trash $host\",\"summary\":\"removed $t ~/.team-trash/<date> folder(s) older than 7 days\"}"; }
  fi
  echo "$host: ${before}% free"
  [ "$before" -lt "$CLEAN_BELOW" ] || continue
  if [ "$DRY" = --dry-run ]; then echo "$host: would clean"; continue; fi
  steps=$(run_clean "$host" | sed -n 's/^step://p' | paste -sd, -)
  after=$(free_pct "$host" || echo "?")
  log_event "{\"step\":\"disk-guard $host\",\"summary\":\"free ${before}% < ${CLEAN_BELOW}%: cleaned own temp data (${steps}); now ${after}% free\"}"
  echo "$host: cleaned ($steps), now ${after}% free"
  if [ "$after" != "?" ] && [ "$after" -lt "$TELL_BELOW" ]; then tell_larry "$host" "$after" "$steps"; fi
done
