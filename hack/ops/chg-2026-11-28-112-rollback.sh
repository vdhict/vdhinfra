#!/usr/bin/env bash
# chg-2026-11-28-112/114 rollback: remove every team-test object, by LITERAL name. Team data only; no family object is ever
# deleted or written. Reviewed script (AGR-121: deletes only here, explicit names, no globs on family resources).
#   chg-2026-11-28-112-rollback.sh <evidence-file> [dry|apply]      (default dry: prints what it would do + guards)
# Order (a later step never runs if an earlier guard fails):
#   0. guards: the Git side is reverted on origin/main (overlays unwired, kennisdienst/gezinsdienst/web/route edits
#      gone) - else Flux would recreate objects or a family pod would lose a Secret it still references
#   1. sessions revoked (role pending), then Open WebUI: test models, groups, connections, the two exact test users
#      (sessions.sh revoke; owui-run.sh rollback)
#   2. lldap: users teamtest-v/k, groups owui-profiel-test(-kind)                (lldap-run.sh rollback)
#   3. Flux Kustomizations family-ai-teamtest-hermes, family-ai-teamtest-tokens, lldap-teamtest suspended, then every
#      object below deleted explicitly (--ignore-not-found)
#   4. the Mini session file
#   5. readback: none of the names exists any more; family Hermes/OWUI/kennisdienst Ready
# The tailnet probe node was never created (Argus answer 7: deferred); nothing to remove.
set -uo pipefail
EV="${1:?evidence file}"; MODE="${2:-dry}"
[ "$MODE" = dry ] || [ "$MODE" = apply ] || { echo "mode dry|apply" >&2; exit 2; }
[ ! -e "$EV" ] || { echo "evidence $EV exists" >&2; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
exec > >(tee "$EV") 2>&1
echo "chg-2026-11-28-112/114 rollback $MODE $(date -u +%FT%TZ)"

FA_OBJS=(
  deployment/hermes-profiel-test deployment/hermes-profiel-test-kind
  service/hermes-profiel-test service/hermes-profiel-test-kind
  externalsecret/family-ai-hermes-profiel-test externalsecret/family-ai-hermes-profiel-test-kind
  secret/family-ai-hermes-profiel-test secret/family-ai-hermes-profiel-test-kind
  secret/family-ai-hermes-profiel-bundle-test secret/family-ai-hermes-profiel-bundle-test-kind
  configmap/hermes-seed-test configmap/hermes-seed-test-kind configmap/hermes-logscrub-test configmap/hermes-logscrub-test-kind
  ciliumnetworkpolicy/hermes-profiel-test-kennis ciliumnetworkpolicy/hermes-profiel-test-kind-kennis
  externalsecret/family-ai-teamtest-v-tokens externalsecret/family-ai-teamtest-k-tokens
  secret/family-ai-teamtest-v-tokens secret/family-ai-teamtest-k-tokens
  password.generators.external-secrets.io/teamtest-v-gateway password.generators.external-secrets.io/teamtest-v-kennis
  password.generators.external-secrets.io/teamtest-k-gateway password.generators.external-secrets.io/teamtest-k-kennis
  password.generators.external-secrets.io/teamtest-k-gezin
)
FA_PVCS=(persistentvolumeclaim/hermes-profiel-data-test persistentvolumeclaim/hermes-profiel-data-test-kind)
SEC_OBJS=(
  cronjob/teamtest-lldap-setpw cronjob/teamtest-login-check
  externalsecret/teamtest-login-v externalsecret/teamtest-login-k secret/teamtest-login-v secret/teamtest-login-k
  password.generators.external-secrets.io/teamtest-login-v password.generators.external-secrets.io/teamtest-login-k
)
FLUX_KS=(family-ai-teamtest-hermes family-ai-teamtest-tokens lldap-teamtest)
SESSION_FILE="${HOME:?}/.config/family-ai-eval/schermtest-sessies.json"

# ---- 0. guards (Git side reverted on main; family pods no longer reference test Secrets)
git -C "$REPO" fetch -q origin main
G=0
if git -C "$REPO" show origin/main:kubernetes/main/apps/family-ai/hermes/kustomization.yaml | grep -q 'profiel-test'; then
  echo "GUARD: hermes/kustomization.yaml on origin/main still wires a test overlay (revert it first)"; G=1; fi
if git -C "$REPO" show origin/main:kubernetes/main/apps/family-ai/kennisdienst/app/deployment.yaml | grep -q 'teamtest'; then
  echo "GUARD: kennisdienst on origin/main still references a teamtest Secret (revert it first)"; G=1; fi
if git -C "$REPO" show origin/main:kubernetes/main/apps/family-ai/kustomization.yaml | grep -q 'teamtest/install.yaml'; then
  echo "GUARD: family-ai/kustomization.yaml on origin/main still lists teamtest/install.yaml (revert it first)"; G=1; fi
if kubectl -n family-ai get deployment kennisdienst -o jsonpath='{.spec.template.spec.containers[*].env[*].valueFrom.secretKeyRef.name}' | grep -q 'teamtest'; then
  echo "GUARD: the LIVE kennisdienst still references a teamtest Secret (wait for Flux)"; G=1; fi
if kubectl -n family-ai get deployment gezinsdienst -o yaml | grep -q 'teamtest'; then
  echo "GUARD: the LIVE gezinsdienst still references a teamtest Secret (wait for Flux)"; G=1; fi
echo "guards: $([ "$G" -eq 0 ] && echo PASS || echo FAIL)"
if [ "$MODE" = dry ]; then
  echo "would run: owui-run.sh rollback; lldap-run.sh rollback; flux suspend ks ${FLUX_KS[*]}"
  echo "would delete in family-ai: ${#FA_OBJS[@]} objects + ${#FA_PVCS[@]} PVCs (after the Deployments are gone)"
  echo "would delete in security: ${#SEC_OBJS[@]} objects + jobs named teamtest-lldap-setpw-*/teamtest-login-check-* + configmap teamtest-login-check-code-* + kennisdienst-collectie-{vakkennis-test,lesstof-profiel-test-kind}-*"
  echo "would delete on the Mini: $SESSION_FILE (exists: $([ -e "$SESSION_FILE" ] && echo yes || echo no))"
  for o in "${FA_OBJS[@]}" "${FA_PVCS[@]}"; do kubectl -n family-ai get "$o" -o name 2>/dev/null; done | sed 's/^/  present family-ai: /'
  for o in "${SEC_OBJS[@]}"; do kubectl -n security get "$o" -o name 2>/dev/null; done | sed 's/^/  present security: /'
  echo "EXIT $G"; exit "$G"
fi
[ "$G" -eq 0 ] || { echo "EXIT 1 (guards)"; exit 1; }

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
D="$(dirname "$EV")"
# ---- 1 + 2
"$HERE/chg-2026-11-28-114-sessions.sh" revoke || echo "WARN: session revoke not clean"
"$HERE/chg-2026-11-28-112-owui-run.sh" /dev/null /dev/null "$D/rollback-owui-$STAMP.txt" rollback || echo "WARN: OWUI rollback not clean (see evidence)"
"$HERE/chg-2026-11-28-112-lldap-run.sh" "$D/rollback-lldap-$STAMP.txt" rollback || echo "WARN: lldap rollback not clean (see evidence)"
# ---- 3
for k in "${FLUX_KS[@]}"; do flux -n flux-system suspend kustomization "$k" 2>/dev/null || true; done
kubectl -n family-ai delete --ignore-not-found --wait=true "${FA_OBJS[@]}"
kubectl -n family-ai wait --for=delete pod -l 'app.kubernetes.io/instance in (hermes-profiel-test,hermes-profiel-test-kind)' --timeout=120s 2>/dev/null || true
kubectl -n family-ai delete --ignore-not-found "${FA_PVCS[@]}"
kubectl -n security delete --ignore-not-found "${SEC_OBJS[@]}"
for j in $(kubectl -n security get jobs -o name | grep -E '^job.batch/teamtest-(lldap-setpw|login-check)-'); do kubectl -n security delete --ignore-not-found "$j"; done
for c in $(kubectl -n security get configmap -o name | grep -E '^configmap/teamtest-login-check-code-'); do kubectl -n security delete --ignore-not-found "$c"; done
for c in $(kubectl -n family-ai get configmap -o name | grep -E '^configmap/kennisdienst-collectie-(vakkennis-test|lesstof-profiel-test-kind)-'); do kubectl -n family-ai delete --ignore-not-found "$c"; done
for k in "${FLUX_KS[@]}"; do kubectl -n flux-system delete --ignore-not-found kustomization.kustomize.toolkit.fluxcd.io/"$k"; done
# ---- 4
[ -e "${SESSION_FILE:?}" ] && rm -f "${SESSION_FILE:?}"
# ---- 5 readback
LEFT=0
for o in "${FA_OBJS[@]}" "${FA_PVCS[@]}"; do kubectl -n family-ai get "$o" >/dev/null 2>&1 && { echo "LEFT family-ai $o"; LEFT=1; }; done
for o in "${SEC_OBJS[@]}"; do kubectl -n security get "$o" >/dev/null 2>&1 && { echo "LEFT security $o"; LEFT=1; }; done
[ -e "$SESSION_FILE" ] && { echo "LEFT $SESSION_FILE"; LEFT=1; }
for d in hermes-profiel-1 hermes-profiel-2 hermes-profiel-3 open-webui kennisdienst gezinsdienst; do
  r="$(kubectl -n family-ai get deployment "$d" -o jsonpath='{.status.readyReplicas}')"
  echo "family $d ready=$r"; [ "$r" = 1 ] || LEFT=1
done
echo "EXIT $LEFT"
exit "$LEFT"
