#!/usr/bin/env bash
# chg-2026-12-15-008 (wq-395): post-check + automatic rollback for pka-overzicht/sander-overzicht (AGR-109: tests are the gate).
#
#   chg-2026-12-15-008-overzicht-postcheck.sh <landing-commit-sha> [--no-rollback]
#
# Checks (each prints PASS/FAIL and a count, never page content):
#   1 flux      Kustomization flux-system/pka-overzicht Ready=True at the landing commit or later
#   2 rollout   Deployment pka-overzicht/sander-overzicht available, 1/1 ready (nginx only)
#   2b rbac     writer SA pka-writers/overzicht-writer: patch configmap/sander-overzicht-page yes; update it, create/list
#               configmaps, get secrets in pka-overzicht, anything in mypka/kube-system: no.
#               mypka tenant (Argus C1): create httproutes/deployments/pods, get configmaps in pka-overzicht: no
#   3 noauth    GET https://overzicht-sander.<domain>/ without a session through envoy-internal -> 302 or 401
#   4 counts    the page in ConfigMap pka-overzicht/sander-overzicht-page (placeholder or the Mini's): client_filter hits 0, active content 0 (keyed term list
#               ~/.config/pka-chase/v2), family-term hits 0 (owner word 88a1092514 allowed); page bytes in a 0600
#               scratch file only, never printed
# Any FAIL -> `git revert --no-edit <sha>` on a clean main checkout + push (Flux prunes the objects), unless
# --no-rollback. Exit 0 all pass, 1 fail (rolled back or not), 2 missing input. No rm (AGR-121).
set -euo pipefail
SHA="${1:?landing commit sha}"; ROLLBACK=1; [ "${2:-}" = "--no-rollback" ] && ROLLBACK=0
REPO="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
SCR="${TMPDIR:?set TMPDIR to the session scratchpad}/chg-2026-12-15-008-postcheck"; mkdir -p "$SCR"; chmod 700 "$SCR"
FAM="${HOME}/.config/family-ai-eval/prompt-termen.txt"; TERMS="${HOME}/.config/pka-chase/v2/client-terms.sha256"
[ -s "$FAM" ] && [ -s "$TERMS" ] || { echo "missing term lists" >&2; exit 2; }
fail=0; ok() { echo "PASS $*"; }; bad() { echo "FAIL $*"; fail=1; }

# 1 flux
rev="$(kubectl -n flux-system get kustomization pka-overzicht -o jsonpath='{.status.lastAppliedRevision}' 2>/dev/null || true)"
ready="$(kubectl -n flux-system get kustomization pka-overzicht -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null || true)"
if [ "$ready" = "True" ] && git -C "$REPO" merge-base --is-ancestor "$SHA" "${rev##*:}" 2>/dev/null; then ok "1 flux ready at ${rev##*:}"; else bad "1 flux ready=$ready rev=${rev##*:}"; fi

# 2 rollout
if kubectl -n pka-overzicht rollout status deploy/sander-overzicht --timeout=600s >/dev/null 2>&1; then ok "2 rollout"; else bad "2 rollout"; fi

# 2b rbac (impersonation by the admin running this check; no writer token needed)
W=system:serviceaccount:pka-writers:overzicht-writer
r="$(kubectl auth can-i patch configmap/sander-overzicht-page -n pka-overzicht --as=$W 2>/dev/null)"
n=0; for q in "update configmap/sander-overzicht-page -n pka-overzicht" "create configmaps -n pka-overzicht" "list configmaps -n pka-overzicht" "get secrets -n pka-overzicht" "delete configmap/sander-overzicht-page -n pka-overzicht" "get configmaps -n mypka" "get pods -n kube-system"; do
  # shellcheck disable=SC2086
  [ "$(kubectl auth can-i $q --as=$W 2>/dev/null)" = "no" ] || n=$((n+1)); done
if [ "$r" = yes ] && [ "$n" = 0 ]; then ok "2b rbac patch=yes broader=0"; else bad "2b rbac patch=$r broader=$n"; fi
T=system:serviceaccount:mypka:mypka-tenant; m=0
for q in "create httproutes.gateway.networking.k8s.io -n pka-overzicht" "create deployments -n pka-overzicht" "create pods -n pka-overzicht" "get configmaps -n pka-overzicht" "patch httproutes.gateway.networking.k8s.io/sander-overzicht -n pka-overzicht"; do
  # shellcheck disable=SC2086
  [ "$(kubectl auth can-i $q --as=$T 2>/dev/null)" = "no" ] || m=$((m+1)); done
[ "$m" = 0 ] && ok "2c tenant rights in pka-overzicht=0" || bad "2c tenant rights in pka-overzicht=$m"

# 3 noauth
dom="$(kubectl -n flux-system get secret cluster-secrets -o jsonpath='{.data.SECRET_DOMAIN}' | base64 -d)"
code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 "https://overzicht-sander.${dom}/" || true)"
case "$code" in 302|401) ok "3 noauth http=$code" ;; *) bad "3 noauth http=$code" ;; esac

# 4 counts on the served file
umask 077; page="$SCR/page-$(date -u +%Y%m%dT%H%M%SZ).html"
if kubectl -n pka-overzicht get configmap sander-overzicht-page -o jsonpath='{.data.overzicht\.html}' > "$page" 2>/dev/null && [ -s "$page" ]; then
  if out="$(python3 -I "$REPO/hack/ops/chg-2026-12-15-008-page-gate.py" "$page" \
        <(sed -E 's/^[[:space:]]*([Aa]chternaam|[Ss]chool)[[:space:]]*:[[:space:]]*//' "$FAM"))"; then ok "4 counts $out"; else bad "4 counts $out"; fi
else bad "4 counts page unreadable"; fi

[ "$fail" = 0 ] && { echo "post-check PASS"; exit 0; }
if [ "$ROLLBACK" = 1 ]; then
  wt="$SCR/revert-$(date -u +%s)"; git -C "$REPO" fetch -q origin main
  git -C "$REPO" worktree add -q --detach "$wt" origin/main
  git -C "$wt" revert --no-edit "$SHA" && git -C "$wt" push -q origin HEAD:main && echo "ROLLED BACK: reverted $SHA on main"
fi
exit 1
