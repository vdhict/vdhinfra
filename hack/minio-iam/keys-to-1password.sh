#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# CREATES CREDENTIALS. Needs Sander's own yes (Atlas absolute: new
# credentials). Run BY SANDER on the Mini, op signs in with Touch ID:
#     ! hack/minio-iam/keys-to-1password.sh volsync-canary
#     ! hack/minio-iam/keys-to-1password.sh volsync-apps
#     ! hack/minio-iam/keys-to-1password.sh backup-infra
#
# For every identity of the set (sets/<set>/externalsecret.yaml) it creates
# 1Password item `minio-<access-key>` in vault home-infra with
#   ACCESS_KEY = <access-key>   (a name, not a secret; must match the Job)
#   SECRET_KEY = 40 random [A-Za-z0-9] from python `secrets` (CONCEALED)
# The secret is generated inside python and goes python -> op (stdin). It is
# never printed, never in argv, never in a file, never in a model session.
# Refuses an item that already exists (no overwrite; check it by hand).
# Read back: titles + ACCESS_KEY only, SECRET_KEY as length only.
# Same route as hack/ops/ntfy-phone-to-1password.sh (the Connect token is
# read-only, chg-2026-10-13-005).
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail
SET="${1:?usage: $0 volsync-canary|volsync-apps|backup-infra}"
VAULT="${VAULT:-home-infra}"
DIR="$(cd "$(dirname "$0")" && pwd)"
ES="$DIR/sets/$SET/externalsecret.yaml"
[ -r "$ES" ] || { echo "no such set: $SET" >&2; exit 1; }
command -v yq >/dev/null || { echo "yq not on PATH (mise install)" >&2; exit 1; }
op whoami >/dev/null 2>&1 || op signin >/dev/null
ITEMS=$(yq '.spec.data[].remoteRef.key' "$ES" | sort -u)
for item in $ITEMS; do
  if op item get "$item" --vault "$VAULT" >/dev/null 2>&1; then
    echo "item $item already exists in $VAULT; not overwritten" >&2; exit 3
  fi
done
for item in $ITEMS; do
  ak="${item#minio-}"
  /usr/bin/python3 -I -c '
import json, secrets, string, sys
alpha = string.ascii_letters + string.digits
sk = "".join(secrets.choice(alpha) for _ in range(40))
print(json.dumps({
  "title": sys.argv[1],
  "category": "API_CREDENTIAL",
  "fields": [
    {"id": "ACCESS_KEY", "type": "STRING", "label": "ACCESS_KEY", "value": sys.argv[2]},
    {"id": "SECRET_KEY", "type": "CONCEALED", "label": "SECRET_KEY", "value": sk},
    {"id": "notesPlain", "type": "STRING", "purpose": "NOTES",
     "value": "Scoped MinIO identity (inc-2026-09-20-002). Created by hack/minio-iam/keys-to-1password.sh; applied by hack/minio-iam/run.sh (IAM_SET=" + sys.argv[3] + ")."},
  ],
}))' "$item" "$ak" "$SET" | op item create --vault "$VAULT" - >/dev/null
  n=$(op item get "$item" --vault "$VAULT" --fields label=SECRET_KEY --reveal | tr -d '\n' | wc -c | tr -d ' ')
  echo "written: $item ACCESS_KEY=$(op item get "$item" --vault "$VAULT" --fields label=ACCESS_KEY) SECRET_KEY=<$n chars, not shown>"
done
