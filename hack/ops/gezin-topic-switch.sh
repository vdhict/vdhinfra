#!/usr/bin/env bash
# gezin-topic-switch.sh: after GEZIN_NTFY_TOPIC was changed in 1Password item
# family-ai (vault home-infra), pull it into family-ai/family-ai-gezinsdienst,
# restart gezinsdienst, prove the topic changed (sha256 prefixes only, never a
# value) and optionally send ONE test through gezinsdienst's own ntfy_verstuur.
#   hack/ops/gezin-topic-switch.sh <old-sha256-prefix> [--send "<tekst>"]
# Exit 0 = new topic live (and test sent if asked). Values never printed.
set -euo pipefail
OLD="${1:?old sha256 prefix}"; SEND="${2:-}"; TEKST="${3:-}"
NS=family-ai; SEC=family-ai-gezinsdienst
pfx() { kubectl -n "$NS" get secret "$SEC" -o "jsonpath={.data.$1}" | base64 -d | shasum -a 256 | cut -c1-12; }

kubectl -n "$NS" annotate externalsecret "$SEC" force-sync="$(date +%s)" --overwrite >/dev/null
for _ in $(seq 1 24); do
  [ "$(pfx GEZIN_NTFY_TOPIC)" != "$OLD" ] && break; sleep 5
done
NEW="$(pfx GEZIN_NTFY_TOPIC)"; TST="$(pfx GEZIN_NTFY_TOPIC_TEST)"
echo "secret: live=$NEW test=$TST ($(kubectl -n "$NS" get externalsecret "$SEC" -o jsonpath='{.status.conditions[0].reason}'))"
[ "$NEW" != "$OLD" ] || { echo "FAIL: live topic still the old one (render guard or 1Password not updated)"; exit 1; }
[ "$NEW" != "$TST" ] || { echo "FAIL: live == test, gezinsdienst would refuse to start"; exit 1; }

DEP=$(kubectl -n "$NS" get deploy -o name | grep gezinsdienst | head -1)
kubectl -n "$NS" rollout restart "$DEP" >/dev/null
kubectl -n "$NS" rollout status "$DEP" --timeout=180s
POD=$(kubectl -n "$NS" get pod -l app.kubernetes.io/name=gezinsdienst --field-selector=status.phase=Running -o name | head -1)
INPOD=$(kubectl -n "$NS" exec "$POD" -- sh -c 'printf %s "$GEZIN_NTFY_TOPIC" | sha256sum | cut -c1-12')
echo "pod env live=$INPOD"
[ "$INPOD" = "$NEW" ] || { echo "FAIL: pod env not the new topic"; exit 1; }

if [ "$SEND" = "--send" ]; then
  [ -n "$TEKST" ] || { echo "no text"; exit 2; }
  kubectl -n "$NS" exec "$POD" -- env TEKST="$TEKST" python -I -c '
import json, os, sys
sys.path.insert(0, "/app"); import gezinsdienst as g
server = json.load(open(os.environ["GEZIN_CONFIG"]))["ntfy"]["server"]
titel = json.load(open(os.environ["GEZIN_TEKSTEN"]))["deurbel_titel"]
g.ntfy_verstuur(server, os.environ["GEZIN_NTFY_TOPIC"], titel, 3, os.environ["TEKST"])
print("sent ok via ntfy_verstuur to", server)'
  echo "sent at $(date '+%H:%M:%S %Z')"
fi
