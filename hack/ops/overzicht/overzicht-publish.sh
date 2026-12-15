#!/bin/bash
# chg-2026-12-15-008 (wq-395, tsk-2026-12-12-202): Mini side of Sander's overview page. launchd every 30 min
# (net.vdhict.sander-overzicht.plist). NOT INSTALLED until the writer token exists (Sander's yes) and Argus reviewed.
#
# 1 generate  sander-open overzicht.py (deployed tree ~/pka-sander-open, must carry bin/termfilter.py = e5b59f9 or
#             later) WITHOUT --lokaal, with the client + family term filter (PKA_CLIENT_FILTER_DIR, PKA_CLIENT_TERMS,
#             PKA_FAMILY_TERMS) on the Mini's vault copy. Lists not loadable -> the generator shows counts only.
# 2 gate      our own check over the HTML: client_filter hits 0 (keyed v2 list) and family-term hits 0 (markers
#             stripped, owner word allowed) via hack/ops/chg-2026-12-15-008-page-gate.py. Any hit or gate error:
#             STOP, nothing leaves the Mini.
# 3 scope     the kubeconfig must be the narrow writer: can patch configmap/sander-overzicht-page in pka-overzicht,
#             can NOT update it, create configmaps, get secrets, list anything, or touch mypka. Broader = refused.
# 4 patch     merge patch {data: {overzicht.html, generated}} on pka-overzicht/sander-overzicht-page, then read back
#             `generated`; only an equal readback counts as success.
# 5 health    ~/.local/state/pka-overzicht/health.json {last_success, consecutive_failures} for pka-heartbeat-check
#             (wires.conf line Sanders-Mini|sander-overzicht|7200|jsonfield:...:last_success = "page older than 2 h").
# Prints counts and status only, never page content or a token. No rm (AGR-121): files are overwritten in place.
set -uo pipefail
umask 077
REPO="$(cd "$(dirname "$0")/../../.." && pwd)"
GEN="${OVERZICHT_GEN_DIR:-$HOME/pka-sander-open}"
VAULT="${OVERZICHT_VAULT:-$HOME/mypka-larry/vault}"
KCFG="${OVERZICHT_KUBECONFIG:-$HOME/.config/pka-overzicht/kubeconfig}"
PY="${OVERZICHT_PYTHON:-/usr/bin/python3}"
KUBECTL="${OVERZICHT_KUBECTL:?absolute kubectl path from the plist}"
STATE="$HOME/.local/state/pka-overzicht"; mkdir -p "$STATE"; chmod 700 "$STATE"
HEALTH="$STATE/health.json"; PAGE="$STATE/page/overzicht.html"; FAM="$STATE/family-terms.stripped"
export PKA_CLIENT_FILTER_DIR="${PKA_CLIENT_FILTER_DIR:-$HOME/Code/pka-wires/chase/bin}"
export PKA_CLIENT_TERMS="${PKA_CLIENT_TERMS:-$HOME/.config/pka-chase/v2/client-terms.sha256}"
export PKA_FAMILY_TERMS="${PKA_FAMILY_TERMS:-$HOME/.config/pka-overzicht/family-terms.sha256}"

health() {  # $1 = ok|fail ; keeps last_success on failure
  "$PY" -I - "$HEALTH" "$1" <<'PYEOF'
import json, sys, datetime, os
p, st = sys.argv[1], sys.argv[2]
try: h = json.load(open(p))
except Exception: h = {}
now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
if st == "ok": h["last_success"], h["consecutive_failures"] = now, 0
else: h["consecutive_failures"] = int(h.get("consecutive_failures", 0)) + 1
h["last_run"] = now
t = p + ".tmp"; open(t, "w").write(json.dumps(h)); os.chmod(t, 0o600); os.replace(t, p)
PYEOF
}
stop() { echo "overzicht: STOP $*"; health fail; exit 1; }

# 1 generate
[ -f "$GEN/bin/overzicht.py" ] && [ -f "$GEN/bin/termfilter.py" ] || stop "generator without term filter at $GEN"
[ -d "$VAULT/Team Knowledge/tasks" ] || stop "vault copy missing"
"$PY" -I -B "$GEN/bin/overzicht.py" --vault "$VAULT" --out "$PAGE" >/dev/null || stop "generator failed"
[ -s "$PAGE" ] || stop "empty page"

# 2 gate (our lists, independent of the generator's own filter)
FAMSRC="${OVERZICHT_FAMILY_SRC:-$HOME/.config/family-ai-eval/prompt-termen.txt}"
[ -s "$FAMSRC" ] || stop "family term list missing"
sed -E 's/^[[:space:]]*([Aa]chternaam|[Ss]chool)[[:space:]]*:[[:space:]]*//' "$FAMSRC" > "$FAM"
counts="$("$PY" -I "$REPO/hack/ops/chg-2026-12-15-008-page-gate.py" "$PAGE" "$FAM" 2>&1)" || stop "gate: $counts"
echo "overzicht: gate $counts"

# 3 scope of the kubeconfig
[ -f "$KCFG" ] || stop "no writer kubeconfig (token not issued yet)"
[ "$(stat -f %Lp "$KCFG")" = "600" ] || stop "kubeconfig not 0600"
k() { "$KUBECTL" --kubeconfig "$KCFG" --request-timeout=20s "$@"; }
[ "$(k auth can-i patch configmap/sander-overzicht-page -n pka-overzicht 2>/dev/null)" = "yes" ] || stop "writer cannot patch the page"
for probe in "update configmap/sander-overzicht-page -n pka-overzicht" "create configmaps -n pka-overzicht" "list configmaps -n pka-overzicht" "get secrets -n pka-overzicht" "get configmaps -n mypka" "get pods -n kube-system"; do
  # shellcheck disable=SC2086
  [ "$(k auth can-i $probe 2>/dev/null)" = "no" ] || stop "kubeconfig broader than the writer ($probe)"
done

# 4 patch + readback
TS="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
"$PY" -I - "$PAGE" "$TS" "$STATE/patch.json" <<'PYEOF' || stop "patch build failed"
import json, sys, os
page, ts, out = sys.argv[1], sys.argv[2], sys.argv[3]
body = open(page, encoding="utf-8").read()
if len(body.encode()) > 900_000: sys.exit("page too large for a ConfigMap")
t = out + ".tmp"; open(t, "w").write(json.dumps({"data": {"overzicht.html": body, "generated": ts}})); os.chmod(t, 0o600); os.replace(t, out)
PYEOF
k -n pka-overzicht patch configmap sander-overzicht-page --type merge --patch-file "$STATE/patch.json" >/dev/null || stop "patch refused"
[ "$(k -n pka-overzicht get configmap sander-overzicht-page -o jsonpath='{.data.generated}')" = "$TS" ] || stop "readback mismatch"
health ok
echo "overzicht: published generated=$TS bytes=$(wc -c < "$PAGE" | tr -d ' ')"
