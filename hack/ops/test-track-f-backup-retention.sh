#!/usr/bin/env bash
# Fake-dir test for track-f-backup-retention.sh: the dry run and --apply must agree, and no plaintext may stay.
set -euo pipefail; export LC_ALL=C
here="$(cd "$(dirname "$0")" && pwd)"; t="$(mktemp -d)"; trap 'rm -rf -- "${t:?}"' EXIT
mkdir -p "$t/base" "$t/state/aside/render-x" "$t/state/work" "$t/repo/ops"
printf '#!/bin/sh\nexit 0\n' >"$t/repo/ops/ops"; chmod +x "$t/repo/ops/ops"
sed -e "s|^BASE=.*|BASE=\"$t/base\"|" -e "s|^STATE=.*|STATE=\"$t/state\"|" -e "s|^LOCKREPO=.*|LOCKREPO=\"$t/repo\"|" \
  "$here/track-f-backup-retention.sh" >"$t/r.sh"
grep -q "homelab-migration" <(grep -E '^(BASE|STATE|LOCKREPO)=' "$t/r.sh") && { echo "FAIL: real path left"; exit 1; }
i=0
for n in F3-a F3-b F3-c F3-d snapshot-s; do i=$((i + 1))
  f="$t/base/etcd-track-f-$n.db"; echo plain >"$f"; printf 'age-encryption.org/v1\nciphertext\n' >"$f.age"
  touch -t "20260101010$i" "$f" "$f.age"
done
echo plain >"$t/base/etcd-track-f-F3-nosibling.db"; echo x >"$t/base/RECIPIENT.age-pub"
want="$(bash "$t/r.sh" --keep 2 | sed -n 's/^would delete  *\([^ ]*\).*/\1/p' | grep "^/" | sort)"
got="$(bash "$t/r.sh" --keep 2 --apply | sed -n 's/^deleted  *\([^ ]*\).*/\1/p' | grep "^/" | sort)"
[ -n "$want" ] && [ "$want" = "$got" ] || { echo "FAIL: dry run and apply differ"; diff <(echo "$want") <(echo "$got") || true; exit 1; }
left="$(ls "$t/base" | sort | tr '\n' ' ')"
[ "$left" = "RECIPIENT.age-pub etcd-track-f-F3-c.db.age etcd-track-f-F3-d.db.age etcd-track-f-F3-nosibling.db " ] || { echo "FAIL left: $left"; exit 1; }
echo PASS
