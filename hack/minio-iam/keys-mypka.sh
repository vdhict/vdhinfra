#!/usr/bin/env bash
# Keys of IAM set volsync-mypka (the kitchen board backup, tsk-2026-12-22-515). Run on the Mini.
#   hack/minio-iam/keys-mypka.sh create    1Password item keukenbord-backup (vault mypka-cluster); refuses to overwrite
#   hack/minio-iam/keys-mypka.sh stage     temporary Secret storage/minio-iam-keys-volsync-mypka for run.sh
#   hack/minio-iam/keys-mypka.sh unstage   removes that Secret again
# Needs OP_SERVICE_ACCOUNT_TOKEN in the environment (create, stage). Values go python -> op and op -> python -> kubectl
# through pipes: never printed, never in argv, never in a file. Output is names and lengths.
set -euo pipefail
VAULT=mypka-cluster ITEM=keukenbord-backup NS=storage SECRET=minio-iam-keys-volsync-mypka
case "${1:-}" in
  create)
    # Only a clear "not there" may continue: an op error must not end in a second item.
    titles=$(op item list --vault "$VAULT" --format json | /usr/bin/python3 -I -c 'import json,sys; print("\n".join(i["title"] for i in json.load(sys.stdin)))')
    if grep -qx "$ITEM" <<<"$titles"; then echo "item $ITEM exists; not overwritten" >&2; exit 3; fi
    /usr/bin/python3 -I -c '
import json, secrets, string, sys
def rnd(n): return "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(n))
f = lambda i, t, v: {"id": i, "type": t, "label": i, "value": v}
print(json.dumps({"title": sys.argv[1], "category": "API_CREDENTIAL", "fields": [
  f("ACCESS_KEY", "STRING", "volsync-keukenbord"),
  f("SECRET_KEY", "CONCEALED", rnd(40)),
  f("RESTIC_PASSWORD", "CONCEALED", rnd(48)),
  {"id": "notesPlain", "type": "STRING", "purpose": "NOTES", "value":
   "Backup of the PRD kitchen board (vdhinfra hack/minio-iam/keys-mypka.sh). Do not delete: without RESTIC_PASSWORD the backup cannot be read."}]}))
' "$ITEM" | op item create --vault "$VAULT" - >/dev/null
    op item get "$ITEM" --vault "$VAULT" --format json --reveal | /usr/bin/python3 -I -c '
import json, sys
v = {f["label"]: f.get("value", "") for f in json.load(sys.stdin)["fields"]}
want = {"ACCESS_KEY": 18, "SECRET_KEY": 40, "RESTIC_PASSWORD": 48}
print("written:", {k: len(v.get(k, "")) for k in want})
sys.exit(0 if all(len(v.get(k, "")) == n for k, n in want.items()) else 1)' ;;
  stage)
    op item get "$ITEM" --vault "$VAULT" --format json --reveal | /usr/bin/python3 -I -c '
import json, sys
v = {f["label"]: f.get("value", "") for f in json.load(sys.stdin)["fields"]}
assert v["ACCESS_KEY"] == "volsync-keukenbord" and len(v["SECRET_KEY"]) == 40, "unexpected item"
print(json.dumps({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": sys.argv[1], "namespace": sys.argv[2]},
  "stringData": {"VS_KEUKENBORD_ACCESS_KEY": v["ACCESS_KEY"], "VS_KEUKENBORD_SECRET_KEY": v["SECRET_KEY"]}}))' "$SECRET" "$NS" \
      | kubectl create -f - ;;
  unstage) kubectl -n "$NS" delete secret "$SECRET" --ignore-not-found ;;
  *) echo "usage: $0 create|stage|unstage" >&2; exit 1 ;;
esac
