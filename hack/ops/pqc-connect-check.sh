#!/usr/bin/env bash
# PQC spoor B (tsk-2026-12-20-111): check that the ESO -> 1Password Connect path negotiates X25519MLKEM768 and that
# every 1Password store and its ExternalSecrets stay healthy. Read-only except one force-sync annotation on one
# ExternalSecret. Prints counts and verdicts only, never Secret data.
#   pqc-connect-check.sh baseline | verify
# Exit 0 = PASS, 1 = FAIL (caller reverts), 2 = usage.
set -uo pipefail
MODE=${1:-}; case "$MODE" in baseline|verify) ;; *) sed -n 2,6p "$0" >&2; exit 2 ;; esac
OS=${OPENSSL:-/opt/homebrew/bin/openssl}
FAIL=0
say(){ echo "$(date -u +%H:%M:%SZ) $*"; }
bad(){ say "FAIL $*"; FAIL=1; }

# stores
NS=$(kubectl get clustersecretstore,secretstore -A --no-headers 2>/dev/null | grep -c .)
NOTREADY=$(kubectl get clustersecretstore,secretstore -A -o json | python3 -I -c 'import sys,json;d=json.load(sys.stdin);print(sum(1 for i in d["items"] if not any(c["type"]=="Ready" and c["status"]=="True" for c in i.get("status",{}).get("conditions",[]))))')
ES_BAD=$(kubectl get externalsecret -A -o json | python3 -I -c 'import sys,json;d=json.load(sys.stdin);print(sum(1 for i in d["items"] if not any(c["type"]=="Ready" and c["status"]=="True" for c in i.get("status",{}).get("conditions",[]))))')
ES_ALL=$(kubectl get externalsecret -A --no-headers | grep -c .)
say "stores=$NS notready=$NOTREADY externalsecrets=$ES_ALL notready=$ES_BAD"
[ "$MODE" = baseline ] && [ "$NOTREADY" != 0 ] && say "note: baseline has not-ready stores"

# PQ handshake against the live Connect pod (port-forward from this client)
POD=$(kubectl -n security get pod -l app.kubernetes.io/name=onepassword-connect -o jsonpath='{.items[0].metadata.name}')
PORT=$((20000 + RANDOM % 5000))
kubectl -n security port-forward "pod/$POD" "$PORT:8443" >/dev/null 2>&1 & PF=$!
trap 'kill $PF 2>/dev/null' EXIT
sleep 3
PQ=$(echo | timeout 10 "$OS" s_client -connect 127.0.0.1:$PORT -tls1_3 -groups X25519MLKEM768 2>&1 | grep -E "Negotiated TLS1.3 group" | sed 's/.*: *//')
CL=$(echo | timeout 10 "$OS" s_client -brief -connect 127.0.0.1:$PORT -tls1_3 -groups X25519 2>&1 | grep -E "^Protocol version" | sed 's/.*: *//')
say "connect pod=$POD pq-offer-negotiated=[$PQ] classic-only-offer-protocol=[$CL]"
if [ "$MODE" = verify ]; then
  [ "$PQ" = "X25519MLKEM768" ] || bad "Connect does not negotiate X25519MLKEM768"
  [ "$CL" = "TLSv1.3" ] || bad "classic clients no longer accepted (X25519-only offer gave [$CL])"
  [ "$NOTREADY" = 0 ] || bad "$NOTREADY stores not Ready"
  # force one sync on one ExternalSecret that uses a 1Password store
  ESN=$(kubectl get externalsecret -A -o json | python3 -I -c 'import sys,json;d=json.load(sys.stdin);c=[i for i in d["items"] if "onepassword" in i["spec"].get("secretStoreRef",{}).get("name","")];print(c[0]["metadata"]["namespace"]+" "+c[0]["metadata"]["name"]) if c else print("")')
  if [ -n "$ESN" ]; then
    set -- $ESN; T0=$(kubectl -n "$1" get externalsecret "$2" -o jsonpath='{.status.refreshTime}')
    kubectl -n "$1" annotate externalsecret "$2" force-sync="$(date +%s)" --overwrite >/dev/null
    OK=0; for i in $(seq 1 12); do sleep 5; T1=$(kubectl -n "$1" get externalsecret "$2" -o jsonpath='{.status.refreshTime}'); R=$(kubectl -n "$1" get externalsecret "$2" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}'); [ "$T1" != "$T0" ] && [ "$R" = True ] && { OK=1; break; }; done
    [ $OK = 1 ] && say "forced sync $1/$2 ok (fresh refreshTime, Ready=True)" || bad "forced sync $1/$2 did not refresh"
  else bad "no ExternalSecret on a 1Password store found"; fi
fi
[ $FAIL = 0 ] && say "RESULT PASS" || say "RESULT FAIL"
exit $FAIL
