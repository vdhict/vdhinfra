#!/usr/bin/env bash
# chg-2026-11-21-009 one-off (Argus departure-feed a886e0e C3, due 2026-11-28): remove four files from
# ~/.team-trash/2026-11-21 on the Mini only (incident context: chg-2026-11-21-008, inc-2026-11-21-002). Two hold real departure values (old feed logs), two are
# the withdrawn handoff 183634 and its scratch copy that held a client term (inc-2026-11-21-002). Each file is pinned by full sha256.
# Removes nothing else in that folder (Mack's bundle builds stay on the guard's clock).
#   chg-2026-11-21-009-purge-feed-logs.sh [--yes]     (without --yes: dry run)
set -euo pipefail
REPO=/Users/sheijden/Code/homelab-migration/vdhinfra
T=/Users/sheijden/.team-trash/2026-11-21
[ "$(scutil --get LocalHostName)" = vdhmini01 ] || { echo "refused: not vdhmini01"; exit 2; }
[ -d /Users/sheijden/.team-trash ] && [ ! -L /Users/sheijden/.team-trash ] || { echo "refused: trash root missing or symlink"; exit 2; }
[ -d "$T" ] && [ ! -L "$T" ] || { echo "refused: $T missing or symlink"; exit 2; }
# name -> full sha256 (filled by Atlas at write time)
FILES=(
  "departure-feed.log.old:b9143b318f5361dec3b93925902497a7ec8aee23086105174aded646fc3f83f9"
  "departure-feed.log.old2:628afb5d761883cd38596b9b11f1795af8fa1cae4139f5ee8f437a75d9d4ab44"
  "ho2-withdrawn-183634-copy.md:042d2d5f9eaeec8ce781b3fc30cd17f9b98da805c4d339afaa7e510ce8292e1a"
  "183634-atlas-to-mack-travel-vdh-unparsed.md:042d2d5f9eaeec8ce781b3fc30cd17f9b98da805c4d339afaa7e510ce8292e1a"
)
for e in "${FILES[@]}"; do
  n=${e%%:*}; want=${e#*:}; p="$T/$n"
  [ -f "$p" ] && [ ! -L "$p" ] || { echo "refused: $n missing or not a regular file"; exit 2; }
  got=$(shasum -a 256 "$p" | cut -d' ' -f1)
  [ "$got" = "$want" ] || { echo "refused: $n sha mismatch"; exit 2; }
done
echo "would remove: ${FILES[*]%%:*}"
[ "${1:-}" = --yes ] || exit 0
before=$(ls -A "$T" | wc -l | tr -d " ")
for e in "${FILES[@]}"; do n=${e%%:*}; /bin/rm -f -- "${T:?}/${n:?}"; done
for e in "${FILES[@]}"; do n=${e%%:*}; [ ! -e "$T/$n" ] && [ ! -L "$T/$n" ] || { echo "FAILED: $n still present"; exit 1; }; done
after=$(ls -A "$T" | wc -l | tr -d " ")
[ "$after" -eq $((before - ${#FILES[@]})) ] || { echo "FAILED: entry count $before -> $after"; exit 1; }
echo "removed ${#FILES[@]} files from $T ($before -> $after entries)"
(cd "$REPO" && ./ops/ops change event chg-2026-11-21-009 executed --actor infra-ops \
  --payload-json '{"step":"purge feed logs + withdrawn handoff (Argus a886e0e C3)","summary":"removed 4 sha-pinned files from team-trash 2026-11-21; readback: none present, entry count down by 4"}' >/dev/null) \
  || echo "WARNING: ops change event failed; log it by hand"
