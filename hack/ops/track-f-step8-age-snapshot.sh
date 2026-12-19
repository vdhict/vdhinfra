#!/usr/bin/env bash
# track-f-step8-age-snapshot.sh: Track F step 8 (tsk-2026-12-12-107, chg-2026-12-16-023). Run on the Mini right
# after step 7 has written the owner's PUBLIC age key to config/talos-backups/RECIPIENT.age-pub. It:
#   1. takes a fresh etcd snapshot (talosctl etcd snapshot, same method as track-f-step.sh §4) into a 0700 work dir,
#   2. reads it back (etcdutl snapshot status: > 100 MB, > 1000 keys) and records the plaintext sha256,
#   3. encrypts it to ONLY that one public key (age -r), writes <name>.db.age (0600) into the backup dir,
#   4. removes the plaintext (also on any failure, via the EXIT trap),
#   5. prints exactly three lines: file, plaintext sha256, age sha256.
# The owner then decrypts on the MacBook and compares the plaintext sha256 (sitting list step 8).
#
# Usage:
#   track-f-step8-age-snapshot.sh [--dry-run]                     # real: RECIPIENT.age-pub -> config/talos-backups
#   track-f-step8-age-snapshot.sh [--dry-run] --test-recipient-file F --out-dir D   # self-test (throwaway key)
#   track-f-step8-age-snapshot.sh --cleanup-test D                 # delete the self-test files in scratch dir D
# --dry-run: checks only (tools, recipient, out dir, free space, talosctl reaches etcd). No snapshot, no file.
# Exit: 0 ok | 2 usage | 3 pre-check red (nothing written) | 6 snapshot/encrypt red (plaintext removed)
#
# AGR-121: this is the reviewed delete route. It deletes only (a) its own plaintext work file, by the literal
# path it created, and (b) in --cleanup-test, named self-test files inside a scratch dir under the temp roots.
# It never prints a key or a secret; the snapshot holds every cluster Secret and never leaves the Mini in plaintext.
set -euo pipefail
umask 077

BK="/Users/sheijden/Code/homelab-migration/config/talos-backups"   # literal: the real target
RECIPIENT_FILE="$BK/RECIPIENT.age-pub"
OUT="$BK"
export TALOSCONFIG="${TALOSCONFIG:-$HOME/.talos/config}"
CPS="172.16.2.84,172.16.2.85,172.16.2.86"
SNAP_NODE="172.16.2.84"
TEST=0; DRY=0; CLEAN=""

die() { echo "step8: $1" >&2; exit "${2:-2}"; }
usage() { sed -n '2,19p' "$0" >&2; exit 2; }

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1; shift ;;
    --test-recipient-file) RECIPIENT_FILE="${2:?}"; TEST=1; shift 2 ;;
    --out-dir) OUT="${2:?}"; shift 2 ;;
    --cleanup-test) CLEAN="${2:?}"; shift 2 ;;
    *) usage ;;
  esac
done

# allowed roots for anything that is not the real backup dir: the user temp dir and Claude session scratchpads
TMPROOT="$(cd "$(getconf DARWIN_USER_TEMP_DIR)" && pwd -P)"
in_scratch() {  # $1 = resolved dir
  case "$1/" in "$TMPROOT"/?*|/private/tmp/claude-"$(id -u)"/?*) return 0 ;; *) return 1 ;; esac
}

# ---------- self-test cleanup ----------
if [ -n "$CLEAN" ]; then
  [ -d "$CLEAN" ] || die "--cleanup-test: not a directory: $CLEAN"
  D="$(cd "$CLEAN" && pwd -P)"
  in_scratch "$D" || die "--cleanup-test refused: $D is not under $TMPROOT or /private/tmp/claude-$(id -u)/"
  [ "$D" != "$BK" ] || die "--cleanup-test refused: that is the real backup dir"
  n=0
  for f in "$D"/throwaway-identity.txt "$D"/throwaway-recipient.age-pub "$D"/etcd-track-f-step8-*.db.age; do
    [ -f "$f" ] && [ ! -L "$f" ] || continue
    rm -f -- "${f:?}"; n=$((n+1))
  done
  rmdir -- "${D:?}" 2>/dev/null && echo "cleanup: $n file(s) removed, dir removed: $D" \
    || { echo "cleanup: $n file(s) removed; dir kept (not empty): $D" >&2; ls -A "$D" >&2; exit 3; }
  exit 0
fi

# ---------- guards ----------
if [ $TEST = 1 ]; then
  [ "$OUT" != "$BK" ] || die "self-test must use --out-dir in scratch, never the real backup dir"
  [ -d "$OUT" ] || die "--out-dir missing: $OUT"
  OUT="$(cd "$OUT" && pwd -P)"
  in_scratch "$OUT" || die "self-test --out-dir must be under $TMPROOT or /private/tmp/claude-$(id -u)/"
else
  [ "$OUT" = "$BK" ] || die "--out-dir is only allowed with --test-recipient-file"
fi

RED=0
red() { echo "step8: RED $*" >&2; RED=$((RED+1)); }
for t in talosctl etcdutl age jq shasum; do command -v "$t" >/dev/null || red "tool missing: $t (eval \"\$(mise env -s bash)\")"; done
[ -d "$OUT" ] || red "out dir missing: $OUT"
[ -d "$OUT" ] && [ "$(stat -f %Lp "$OUT")" = 700 ] || red "out dir not mode 0700: $OUT"
# exactly one recipient line, an X25519 age public key; nothing else is accepted
RCPT=""
if [ -f "$RECIPIENT_FILE" ] && [ ! -L "$RECIPIENT_FILE" ]; then
  if [ "$(grep -cvE '^[[:space:]]*(#|$)' "$RECIPIENT_FILE")" = 1 ]; then
    RCPT="$(grep -vE '^[[:space:]]*(#|$)' "$RECIPIENT_FILE" | tr -d ' \r\t')"
  fi
fi
{ printf '%s' "$RCPT" | grep -qE '^age1[02-9ac-hj-np-z]{58}$' \
  || { [ "${#RCPT}" -eq 1959 ] && printf '%s' "$RCPT" | grep -qE '^age1pq1[02-9ac-hj-np-z]+$'; }; } || { red "recipient file missing, not exactly one key, or not an age1 key: $RECIPIENT_FILE"; RCPT=""; }
FREE_KB="$(df -k "$OUT" 2>/dev/null | awk 'NR==2{print $4}')"
[ "${FREE_KB:-0}" -gt 2097152 ] || red "less than 2 GB free in $OUT"
command -v talosctl >/dev/null && { talosctl -e "$CPS" -n "$SNAP_NODE" etcd status >/dev/null 2>&1 || red "talosctl etcd status on $SNAP_NODE failed"; }
[ $RED = 0 ] || exit 3
if [ $DRY = 1 ]; then
  echo "DRY RUN GREEN: recipient ${RCPT:0:12}... from $(basename "$RECIPIENT_FILE")$([ $TEST = 1 ] && echo ' (TEST)'); would write $OUT/etcd-track-f-step8-<UTC>.db.age from $SNAP_NODE"
  exit 0
fi

# ---------- snapshot -> sha256 -> age -> remove plaintext ----------
TS="$(date -u +%Y%m%dT%H%M%SZ)"
NAME="etcd-track-f-step8-$TS.db"
AGEF="$OUT/$NAME.age"
[ ! -e "$AGEF" ] || die "exists already: $AGEF" 3
WORKD="$(mktemp -d "$OUT/.step8-work.XXXXXX")"
chmod 700 "$WORKD"
PLAIN="$WORKD/$NAME"
cleanup() {
  [ -n "${PLAIN:-}" ] && [ -f "$PLAIN" ] && rm -f -- "${PLAIN:?}"
  [ -n "${WORKD:-}" ] && [ -d "$WORKD" ] && rmdir -- "${WORKD:?}" 2>/dev/null
  [ -n "${PLAIN:-}" ] && [ -e "$PLAIN" ] && echo "step8: WARNING plaintext still present: $PLAIN" >&2
  return 0
}
trap cleanup EXIT
trap 'exit 6' INT TERM HUP

talosctl -e "$CPS" -n "$SNAP_NODE" etcd snapshot "$PLAIN" >/dev/null 2>&1 || die "talosctl etcd snapshot failed" 6
chmod 600 "$PLAIN"
SZ="$(stat -f %z "$PLAIN")"
KEYS="$(etcdutl snapshot status "$PLAIN" -w json 2>/dev/null | jq -r '.totalKey // 0')" || KEYS=0
[ "$SZ" -gt 104857600 ] && [ "${KEYS:-0}" -gt 1000 ] || die "snapshot readback red (bytes=$SZ keys=$KEYS)" 6
PSHA="$(shasum -a 256 "$PLAIN" | awk '{print $1}')"
( set -o noclobber; age -r "$RCPT" -o "$AGEF" "$PLAIN" ) 2>/dev/null || die "age encryption failed" 6
chmod 600 "$AGEF"
ASZ="$(stat -f %z "$AGEF")"
if [ "$(head -c 21 "$AGEF")" != "age-encryption.org/v1" ] || [ "$ASZ" -lt "$SZ" ]; then
  rm -f -- "${AGEF:?}"
  die "encrypted file looks wrong (header or size); removed" 6
fi
ASHA="$(shasum -a 256 "$AGEF" | awk '{print $1}')"
rm -f -- "${PLAIN:?}"
[ ! -e "$PLAIN" ] || die "plaintext removal failed: $PLAIN" 6
rmdir -- "${WORKD:?}"

echo "file: $AGEF"
echo "plaintext_sha256: $PSHA"
echo "age_sha256: $ASHA"
