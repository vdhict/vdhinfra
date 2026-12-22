#!/usr/bin/env bash
# Etcd defragmentation (tsk-2026-12-20-967), runs daily. Does nothing unless a member is below THRESHOLD percent in use.
# Before the first defrag: snapshot into memory, gzip, encrypt to the backup recipient, plaintext removed; only the
# encrypted file is kept. One member at a time, followers first, leader last; stops at the first unhealthy read.
set -euo pipefail
umask 077
TC=${TALOSCTL:-/talos/talosctl}
NODES=${NODES:?} THRESHOLD=${THRESHOLD:-60} KEEP=${KEEP:-4} WAIT=${WAIT:-5}
WORK=${WORK:-/work} BACKUP=${BACKUP:-/backup}
ALL=$(echo "$NODES" | tr ' ' ',')
N=$(echo "$NODES" | wc -w | tr -d ' ')
log() { echo "$(date -u +%FT%TZ) $*"; }
die() { log "ABORT: $*"; exit 1; }

# STATUS: one line per member "node percent member leader". Fails unless all members answer, agree on the leader,
# none is a learner or reports an error, and there is no alarm.
read_status() {
  local raw alarms
  raw=$("$TC" -n "$ALL" etcd status) || return 1
  alarms=$("$TC" -n "$ALL" etcd alarm list) || return 1
  [ -z "$(echo "$alarms" | awk 'NR>1 || !/MEMBER/' | tr -d '[:space:]')" ] || return 1
  STATUS=$(echo "$raw" | awk -v n="$N" 'NR>1 && NF {
      if (NF != 14 || $12 != "false") bad=1
      p=$7; gsub(/[()%]/,"",p); if (p !~ /^[0-9.]+$/) bad=1
      lead[$8]=1; c++; print $1, p, $2, $8 }
    END { for (l in lead) k++; if (bad || c != n || k != 1) exit 1 }') || return 1
}
healthy() { local i; for i in 1 2 3 4 5 6 7 8 9 10 11 12; do read_status && return 0; sleep "$WAIT"; done; return 1; }
fragmented() { echo "$STATUS" | awk -v t="$THRESHOLD" '$2 < t {print $1}'; }
is_leader() { echo "$STATUS" | awk -v ip="$1" '$1 == ip && $3 == $4 {f=1} END {exit !f}'; }

healthy || die "etcd not healthy before the run"
log "in use per member: $(echo "$STATUS" | awk '{printf "%s=%s%% ", $1, $2}')"
if [ -z "$(fragmented)" ]; then log "nothing to do (all at or above ${THRESHOLD}%)"; exit 0; fi

# snapshot from a follower; plaintext stays in the memory volume and is removed on every exit path
SRC=$(echo "$STATUS" | awk '$3 != $4 {print $1; exit}')
PLAIN=$WORK/etcd.db
trap 'rm -f "$PLAIN" "$PLAIN.gz" "$PLAIN.part"' EXIT
out=$("$TC" -n "$SRC" etcd snapshot "$PLAIN" 2>&1) || die "snapshot failed"
log "$out"
keys=$(echo "$out" | sed -n 's/.*total keys \([0-9]*\).*/\1/p')
[ -n "$keys" ] && [ "$keys" -gt 1000 ] || die "snapshot readback: keys=${keys:-none}"
gzip "$PLAIN"
OUT=$BACKUP/etcd-$(date -u +%Y%m%dT%H%M%SZ).db.gz.sops
sops --encrypt --age "${AGE_RECIPIENT:?}" --input-type binary --output-type json "$PLAIN.gz" > "$OUT.tmp" || die "encryption failed"
rm -f "$PLAIN.gz"
grep -q '"sops"' "$OUT.tmp" && [ "$(wc -c < "$OUT.tmp")" -gt 1000 ] || die "encrypted file looks wrong"
mv "$OUT.tmp" "$OUT"
log "encrypted snapshot $(basename "$OUT") $(wc -c < "$OUT" | tr -d ' ') bytes"
ls -1 "$BACKUP"/etcd-*.db.gz.sops | sort -r | tail -n +$((KEEP + 1)) | while read -r f; do rm -f "$f"; done

# followers first; the leader is looked up again before every step
done_list=" "
while :; do
  healthy || die "etcd not healthy, stopping"
  next=""; leader=""
  for ip in $(fragmented); do
    case "$done_list" in *" $ip "*) continue ;; esac
    if is_leader "$ip"; then leader=$ip; else next=$ip; break; fi
  done
  next=${next:-$leader}
  [ -n "$next" ] || break
  log "defrag $next"
  "$TC" -n "$next" etcd defrag || die "defrag failed on $next"
  done_list="$done_list$next "
  sleep "$WAIT"
done
healthy || die "etcd not healthy after the run"
log "done: $(echo "$STATUS" | awk '{printf "%s=%s%% ", $1, $2}')"
