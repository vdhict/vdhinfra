#!/usr/bin/env bash
# Creates the scoped MinIO keys of one set WITHOUT 1Password (tsk-2026-12-16-104).
#   hack/minio-iam/keys-to-sops.sh volsync-canary|volsync-apps|volsync-photos|volsync-family|backup-infra
# volsync-family requires decryption and only appends missing pairs. Never remove the existing set.
# For other sets, per identity of sets/<set>/externalsecret.yaml: <PFX>_ACCESS_KEY (the user name) and
# <PFX>_SECRET_KEY (40 random [A-Za-z0-9], python secrets). They are encrypted with the
# age recipients of .sops.yaml (public keys only, no private key needed) into
# kubernetes/main/apps/storage/minio/app/minio-iam-keys-<set>.sops.yaml (Secret
# storage/minio-iam-keys-<set>). Plaintext lives only in a mode-600 temp file that is removed
# at once; output is counts only. Refuses to overwrite. Rollback: delete the file and its
# kustomization line (and `run.sh remove`).
set -euo pipefail
SET="${1:?usage: $0 volsync-canary|volsync-apps|backup-infra}"
DIR="$(cd "$(dirname "$0")" && pwd)"; REPO="$(cd "$DIR/../.." && pwd)"
# The family set is deployed. Only add missing identities in memory.
if [[ $SET == volsync-family ]]; then
  exec /usr/bin/python3 -I "$DIR/keysets.py" "$SET"
fi
ES="$DIR/sets/$SET/externalsecret.yaml"; [ -r "$ES" ] || ES="$DIR/sets/$SET/job.yaml"  # GitOps sets: names from the Job
[ -r "$ES" ] || { echo "no such set: $SET" >&2; exit 1; }
OUT="kubernetes/main/apps/storage/minio/app/minio-iam-keys-$SET.sops.yaml"
[ ! -e "$REPO/$OUT" ] || { echo "$OUT exists; not overwritten" >&2; exit 3; }
TMP="$(mktemp "$REPO/.keys-$SET.XXXXXX")"; chmod 600 "$TMP"; trap "rm -f \"$TMP\"" EXIT
/usr/bin/python3 -I - "$SET" "$ES" "$TMP" <<"PY"
import sys, secrets, string, re
alpha = string.ascii_letters + string.digits
name, es, out = sys.argv[1:4]
txt = open(es).read()
pairs = re.findall(r"- secretKey: (\S+)\s+remoteRef: \{key: (\S+), property: (\S+)\}", txt)
if not pairs:  # job.yaml: IDENTITIES is "policy:bucket:PREFIX:user ..."
    ids = re.search(r"name: IDENTITIES, value: \"([^\"]+)\"", txt).group(1).split()
    pairs = [(f"{p}_{f}", f"minio-{u}", f) for _, _, p, u in (i.split(":") for i in ids) for f in ("ACCESS_KEY", "SECRET_KEY")]
lines = ["apiVersion: v1", "kind: Secret", "metadata:", f"  name: minio-iam-keys-{name}", "  namespace: storage", "stringData:"]
n = 0
for sk, key, prop in pairs:
    val = key[len("minio-"):] if prop == "ACCESS_KEY" else "".join(secrets.choice(alpha) for _ in range(40))
    lines.append(f"  {sk}: {val}"); n += 1
open(out, "w").write("\n".join(lines) + "\n")
print(f"generated {n} values", file=sys.stderr)
PY
( cd "$REPO" && sops --encrypt --filename-override "$OUT" --input-type yaml --output-type yaml "$TMP" > "$OUT.tmp" && mv "$OUT.tmp" "$OUT" )
chmod 644 "$REPO/$OUT"
echo "written: $OUT ($(grep -c "ENC\[" "$REPO/$OUT") encrypted values, plaintext removed)"
