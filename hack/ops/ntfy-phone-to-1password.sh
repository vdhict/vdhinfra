#!/usr/bin/env bash
# ntfy-phone-to-1password.sh: write the owner-phone ntfy token into 1Password
# item `ntfy-phone` (vault home-infra), straight from the cluster Secret
# ntfy/ntfy-phone-token. Run BY SANDER on the Mini (op signs in with Touch ID):
#     ! hack/ops/ntfy-phone-to-1password.sh
# The token goes kubectl -> python (stdin) -> op (stdin). It is never printed,
# never in argv and never in a file, so it never reaches a model session or a
# handoff file (that is how inc-2026-10-13-002 leaked the previous token).
# Why not the PushSecret: the Connect token gets 403 on writes (chg-2026-10-13-005).
# Refuses if the item already exists (check it by hand, do not overwrite).
set -euo pipefail
VAULT="${VAULT:-home-infra}"
ITEM="${ITEM:-ntfy-phone}"

op whoami >/dev/null 2>&1 || op signin >/dev/null
if op item get "$ITEM" --vault "$VAULT" >/dev/null 2>&1; then
  echo "item $ITEM already exists in $VAULT; not overwritten" >&2; exit 3
fi

kubectl -n ntfy get secret ntfy-phone-token -o jsonpath='{.data.token}' | base64 -d \
| /usr/bin/python3 -I -c '
import json, sys
tok = sys.stdin.read().strip()
assert tok.startswith("tk_") and len(tok) == 32, "unexpected token shape"
print(json.dumps({
  "title": sys.argv[1],
  "category": "API_CREDENTIAL",
  "fields": [
    {"id": "username", "type": "STRING", "label": "username", "value": "owner-phone"},
    {"id": "credential", "type": "CONCEALED", "label": "credential", "value": tok},
    {"id": "hostname", "type": "STRING", "label": "hostname", "value": "https://ntfy.bluejungle.net"},
    {"id": "topics", "type": "STRING", "label": "topics (read-only)", "value": "alerts, gezin, gezin-test"},
  ],
  "urls": [{"primary": True, "href": "https://ntfy.bluejungle.net"}],
}))' "$ITEM" \
| op item create --vault "$VAULT" - >/dev/null

op item get "$ITEM" --vault "$VAULT" --fields label=username,label=hostname,label="topics (read-only)"
echo "written: $ITEM in $VAULT (token not shown)"
