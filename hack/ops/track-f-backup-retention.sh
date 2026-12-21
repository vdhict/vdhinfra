#!/usr/bin/env bash
# track-f-backup-retention.sh: retire track-F key material on the Mini (Argus C4 v2, tsk-2026-12-06-301).
# FileVault stays off on purpose (owner, 10-09: unattended boot after a power cut). So plaintext key material
# must not stay on disk: etcd snapshots are kept only age-encrypted, and Talos renders (machine configs with the
# CA and secretbox keys) are deleted after the step. This file is the AGR-121 route for a delete: a reviewed
# script, called on its own, literal paths, "${var:?}" guards. The wrapper itself never deletes.
#
# Usage:  track-f-backup-retention.sh [--keep N]                                  # dry run (default)
#         track-f-backup-retention.sh [--keep N] --apply [--include-unencrypted]   # Heph runs this
# Default N=2. Refuses while ops lock cluster-track-f is held (a step is running or halted).
#
# Classes (only these names; nothing else in either directory is touched):
#   A  BASE/etcd-track-f-*.db.age          encrypted step snapshots: keep the N newest
#   S  BASE/etcd-track-f-snapshot-*.db.age  encrypted self-test snapshots (`track-f-step.sh snapshot`, may use a
#                                          TEST recipient): always delete
#   B  BASE/etcd-track-f-*.db              plaintext snapshot WITH a valid .age sibling: always delete
#   C  BASE/etcd-track-f-*.db              plaintext snapshot WITHOUT a .age sibling: delete only with
#      BASE/etcd-pre-chg-2026-10-05-012.db   --include-unencrypted (legacy snapshot, listed by literal name)
#   D  BASE/render-*/                      legacy plaintext renders (before C4 v2): delete
#   E  STATE/aside/render-*/, STATE/work/render-*/, STATE/aside/restore-*/ (decrypted restore copies): delete
#   F  BASE/upgrade-k8s-*.txt|.log, BASE/talos-upgrade-*.log: keep the N newest per pattern
# Reported, never touched: the 2026-10-05 node machine-config copies (vdhclu01node0*-20261005T225353*.yaml).
set -euo pipefail

BASE="/Users/sheijden/Code/homelab-migration/config/talos-backups"   # literal, no env override
STATE="/Users/sheijden/.local/state/track-f"                          # literal, no env override
LEGACY_SNAPSHOT="etcd-pre-chg-2026-10-05-012.db"
LOCKREPO="/Users/sheijden/Code/homelab-migration/vdhinfra"
KEEP=2; APPLY=0; UNENC=0
while [ $# -gt 0 ]; do
  case "$1" in
    --keep) KEEP="${2:?}"; shift 2 ;;
    --apply) APPLY=1; shift ;;
    --include-unencrypted) UNENC=1; shift ;;
    *) sed -n '2,25p' "$0"; exit 2 ;;
  esac
done
case "$KEEP" in ''|*[!0-9]*) echo "--keep must be a number" >&2; exit 2 ;; esac
[ "$KEEP" -ge 1 ] || { echo "--keep must be >= 1" >&2; exit 2; }
[ -d "$BASE" ] || { echo "missing $BASE" >&2; exit 2; }
if "$LOCKREPO/ops/ops" lock list 2>/dev/null | grep -q '^cluster-track-f '; then
  echo "refused: ops lock cluster-track-f is held (a step is running or halted)" >&2; exit 3
fi

total=0
newest_first() {  # $1 = dir, $2 = -name pattern, $3 = f|d ; prints names, newest mtime first
  [ -d "$1" ] || return 0
  find "$1" -mindepth 1 -maxdepth 1 -type "$3" -name "$2" -print0 \
    | xargs -0 stat -f '%m %N' 2>/dev/null | sort -rn | awk '{ $1=""; sub(/^ /,""); print }' \
    | while IFS= read -r p; do basename "$p"; done
}
retire() {  # $1 = dir (BASE or a STATE subdir), $2 = name, $3 = f|d, $4 = reason
  local dir="${1:?}" name="${2:?}"
  case "$dir" in "$BASE"|"$STATE/aside"|"$STATE/work") ;; *) echo "refused dir: $dir" >&2; return 1 ;; esac
  case "$name" in */*|.*|'') echo "refused odd name: $name" >&2; return 1 ;; esac
  local p="${dir:?}/${name:?}"
  total=$((total + 1))
  if [ "$APPLY" = 1 ]; then
    if [ "$3" = d ]; then rm -rf -- "${p:?}"; else rm -f -- "${p:?}"; fi
    echo "deleted       $p  ($4)"
  else
    echo "would delete  $p  ($4)"
  fi
}
age_ok() { [ -f "$1" ] && [ "$(head -c 21 "$1")" = "age-encryption.org/v1" ] && [ "$(stat -f %z "$1")" -ge "$(stat -f %z "$2")" ]; }

# B/C runs before A and S on purpose: B needs the .age sibling that A and S may delete. The other order left the
# plaintext behind on --apply while the dry run promised to delete it (21-12-2026).
# B/C: plaintext track-F snapshots
while IFS= read -r n; do [ -n "$n" ] || continue
  if age_ok "$BASE/$n.age" "$BASE/$n"; then retire "$BASE" "$n" f "B: plaintext, encrypted copy present"
  elif [ "$UNENC" = 1 ]; then retire "$BASE" "$n" f "C: plaintext, NO encrypted copy (--include-unencrypted)"
  else echo "skip          $BASE/$n  (C: plaintext, NO encrypted copy; needs --include-unencrypted)"; fi
done < <(newest_first "$BASE" 'etcd-track-f-*.db' f)
# C: legacy snapshot, literal name
if [ -f "$BASE/$LEGACY_SNAPSHOT" ]; then
  if [ "$UNENC" = 1 ]; then retire "$BASE" "$LEGACY_SNAPSHOT" f "C: legacy plaintext snapshot (--include-unencrypted)"
  else echo "skip          $BASE/$LEGACY_SNAPSHOT  (C: legacy plaintext; needs --include-unencrypted)"; fi
fi

# A: encrypted snapshots, keep N
i=0; while IFS= read -r n; do [ -n "$n" ] || continue; i=$((i + 1))
  if [ $i -le "$KEEP" ]; then echo "keep          $BASE/$n"; else retire "$BASE" "$n" f "A: older encrypted snapshot"; fi
done < <(newest_first "$BASE" 'etcd-track-f-*.db.age' f | grep -v '^etcd-track-f-snapshot-')
# S: self-test snapshots
while IFS= read -r n; do [ -n "$n" ] || continue; retire "$BASE" "$n" f "S: self-test snapshot (encrypted, possibly to a test key)"
done < <(newest_first "$BASE" 'etcd-track-f-snapshot-*.db.age' f)

# D: legacy renders in BASE
while IFS= read -r n; do [ -n "$n" ] || continue; retire "$BASE" "$n" d "D: legacy plaintext render in backup dir"
done < <(newest_first "$BASE" 'render-*' d)

# E: renders and decrypted self-test files under STATE
for sub in aside work; do
  while IFS= read -r n; do [ -n "$n" ] || continue; retire "$STATE/$sub" "$n" d "E: plaintext render ($sub)"
  done < <(newest_first "$STATE/$sub" 'render-*' d)
done
while IFS= read -r n; do [ -n "$n" ] || continue; retire "$STATE/aside" "$n" d "E: decrypted restore copy"
done < <(newest_first "$STATE/aside" 'restore-*' d)

# F: step output, keep N per pattern
for pat in 'upgrade-k8s-*.txt' 'upgrade-k8s-*.log' 'talos-upgrade-*.log'; do
  i=0; while IFS= read -r n; do [ -n "$n" ] || continue; i=$((i + 1))
    if [ $i -le "$KEEP" ]; then echo "keep          $BASE/$n"; else retire "$BASE" "$n" f "F: older step output"; fi
  done < <(newest_first "$BASE" "$pat" f)
done

for n in $(cd "$BASE" && ls -1 | grep -E '^vdhclu01node0[0-9]-20261005T225353' || true); do
  echo "not touched   $BASE/$n  (2026-10-05 machine-config copy: owner/Atlas decision)"
done
echo "$([ "$APPLY" = 1 ] && echo deleted || echo "would delete"): $total entries (keep $KEEP for A and F)"
