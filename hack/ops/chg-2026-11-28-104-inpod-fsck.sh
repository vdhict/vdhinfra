#!/bin/sh
# chg-2026-11-28-104 C2: runs INSIDE the DRILL pod only. git fsck --full on
# every bare repo. Output is counts only: repos, ok, failed, and per fsck
# message class (msg-id or "missing-<type>"/"broken-link") a count. No repo
# names, no object ids, no fsck text.
set -u
cd /data/git/gitea-repositories
n=0; bad=0; : > /tmp/fsck.classes; dang=0
for repo in */*.git; do
  [ -d "$repo" ] || continue; n=$((n+1))
  if git -C "$repo" fsck --full --no-progress >/tmp/fsck.out 2>&1; then rc=0; else rc=1; bad=$((bad+1)); fi
  d=$(grep -c '^dangling' /tmp/fsck.out || true); dang=$((dang+d))
  grep -v '^dangling' /tmp/fsck.out | sed -nE \
    -e 's/^(error|warning) in [a-z]+ [0-9a-f]+: ([A-Za-z]+):.*/\1:\2/p' \
    -e 's/^missing ([a-z]+) .*/missing-\1/p' \
    -e 's/^broken link.*/broken-link/p' \
    -e 's/^error: .*/error-other/p' >> /tmp/fsck.classes
done
echo "FSCK repos=$n ok=$((n-bad)) failed=$bad dangling_total=$dang"
sort /tmp/fsck.classes | uniq -c | awk '{print "FSCK class "$2" count="$1}'
: > /tmp/fsck.out
[ "$bad" -eq 0 ]
