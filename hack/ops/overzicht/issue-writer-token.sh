#!/bin/bash
# chg-2026-12-15-008 (Argus C3): mint the overview writer's bound token and write the Mini kubeconfig. ONLY after
# Sander's yes in the signing round; the reference to that yes is a required argument and goes into the change log.
#
#   issue-writer-token.sh <signing-round-ref> [--kubeconfig-out ~/.config/pka-overzicht/kubeconfig]
#
# Runs on the admin machine (the Mini) with the admin kubeconfig. `kubectl create token overzicht-writer
# -n pka-writers --duration=2160h` (90 d, bound TokenRequest; no Secret object). The token goes straight into the
# kubeconfig (0600, written to a .tmp and renamed), never to stdout, argv of another process, or a log. Prints only
# the granted expiry (exp claim decoded locally) and the register line for observability/aiops-token-expiry
# (warning at 14 d). Refuses if the apiserver granted less than 85 days. Then proves the scope with can-i.
# Rotate: run again (overwrites in place). Revoke: kubectl -n pka-writers delete sa overzicht-writer (Flux recreates
# it with a new UID, which voids every earlier token). No rm (AGR-121).
set -euo pipefail
REF="${1:?signing-round reference for Sander's yes}"
OUT="${3:-$HOME/.config/pka-overzicht/kubeconfig}"; [ "${2:-}" = "--kubeconfig-out" ] || OUT="$HOME/.config/pka-overzicht/kubeconfig"
KUBECTL="${KUBECTL:-kubectl}"
umask 077; mkdir -p "$(dirname "$OUT")"; chmod 700 "$(dirname "$OUT")"
SERVER="$("$KUBECTL" config view --minify -o jsonpath='{.clusters[0].cluster.server}')"
CA="$("$KUBECTL" config view --raw --minify -o jsonpath='{.clusters[0].cluster.certificate-authority-data}')"
[ -n "$SERVER" ] && [ -n "$CA" ] || { echo "no server/CA in the admin kubeconfig" >&2; exit 2; }
TMP="$OUT.tmp"
"$KUBECTL" create token overzicht-writer -n pka-writers --duration=2160h | python3 -I -c '
import sys, os, json, base64, datetime
tok = sys.stdin.read().strip(); out, server, ca = sys.argv[1], sys.argv[2], sys.argv[3]
p = tok.split(".")[1]; claims = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
exp = datetime.datetime.fromtimestamp(claims["exp"], datetime.timezone.utc)
days = (exp - datetime.datetime.now(datetime.timezone.utc)).days
cfg = ("apiVersion: v1\nkind: Config\nclusters:\n- name: vdhclu01\n  cluster:\n    server: %s\n"
       "    certificate-authority-data: %s\nusers:\n- name: overzicht-writer\n  user:\n    token: %s\n"
       "contexts:\n- name: overzicht-writer\n  context: {cluster: vdhclu01, user: overzicht-writer, namespace: pka-overzicht}\n"
       "current-context: overzicht-writer\n") % (server, ca, tok)
fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f: f.write(cfg)
print(exp.strftime("%Y-%m-%dT%H:%M:%SZ"), days)
if days < 85: sys.exit("apiserver granted less than 85 days")
' "$TMP" "$SERVER" "$CA" > "$TMP.exp"
read -r EXP DAYS < "$TMP.exp"; mv "$TMP" "$OUT"; chmod 600 "$OUT"
echo "issued: exp=$EXP days=$DAYS ref=$REF kubeconfig=$OUT (0600)"
k() { "$KUBECTL" --kubeconfig "$OUT" "$@"; }
echo "can-i patch page: $(k auth can-i patch configmap/sander-overzicht-page -n pka-overzicht)  update page: $(k auth can-i update configmap/sander-overzicht-page -n pka-overzicht)  get secrets: $(k auth can-i get secrets -n pka-overzicht)"
echo "register line (token-expiry-configmap.yaml):"
echo "  {\"name\": \"k8s/pka-writers/overzicht-writer bound token, vdhmini01 ~/.config/pka-overzicht/kubeconfig ($REF)\", \"kind\": \"kubernetes\", \"owner\": \"atlas\", \"expires\": \"$EXP\"},"
