#!/usr/bin/env bash
# wq-284 plan B (chg-2026-12-03-004): canary post-check + automatic rollback for 1Password Connect TLS.
# Design: docs/design/onepassword-connect-tls-20261205.md (section "Plan B").
#
#   hack/ops/connect-tls-check.sh baseline                         read-only capture, run BEFORE the plan-B push
#   hack/ops/connect-tls-check.sh planB --sha <sha> --baseline <file> [--revert] [--settle <min>] [--window <min>]
#
# planB:
#   0. Not applied (sha not on origin/main, or the cluster shows no https store and no Connect TLS env): prints
#      "RESULT NOT-APPLIED", writes nothing to the cluster, exit 3. This is also the dry run.
#   1. Settle (default 15 min): Flux source at or past <sha>; every Kustomization that carries a file of <sha>
#      (+ the Connect/ESO chain) has applied a revision containing <sha> and is Ready; Connect HelmRelease Ready.
#   2. Checks: PKI Ready + CA nameConstraints (critical, exactly the 4 Connect names); Connect and ESO rolled out;
#      ESO has SSL_CERT_DIR; probe Job: https with the CA 200 + verified, without the CA refused (rc 60), plain
#      HTTP :80 refused; the live CA (hashed INSIDE the probe Job, where the kubelet projects ca.crt only) = both
#      pinned public ConfigMaps (security/onepassword-connect-ca-public, devtenant-build/onepassword-connect-ca);
#      Connect token untouched: the commit changes no *.sops.yaml (git proof, Argus C2); every 1Password store Ready
#      on https; forced sync of ONE ExternalSecret per store (fresh refreshTime, Ready=True) = the token works.
#   3. Window (default 10 min, poll 30 s): trigger on any 1Password store Ready!=True, or any ExternalSecret on a
#      1Password store with Ready=False / SecretSyncedError that was healthy in the baseline.
#   4. On FAIL with --revert: `git revert <sha>` on a detached checkout of origin/main (dedicated worktree), push
#      to main (normal pre-push gate, never --no-verify), Flux reconcile, readback: stores Ready on http again +
#      forced sync per store. Without --revert: report only.
#   Existing target Secrets stay during the whole window: ESO keeps them on provider errors; only refreshes pause.
#
# Reads status, labels, env NAMES, public ConfigMaps and TLS handshakes. Never reads a Secret from this client
# (Argus C1/C2): the CA Secret is only projected (ca.crt) into the probe Job. Evidence is write-once:
# $OUT_DIR/connect-tls-check-<mode>-<UTC>.txt (noclobber). Exit: 0 PASS, 1 FAIL (rolled back or report-only),
# 2 usage/precondition, 3 not applied (nothing done), 4 FAIL and the rollback itself failed (page Atlas).
set -uo pipefail
set -o noclobber

MODE=${1:-}; shift || true
SHA=""; BASELINE=""; REVERT=0; SETTLE_MIN=15; WINDOW_MIN=10; POLL_S=30
while [ $# -gt 0 ]; do
  case "$1" in
    --sha) SHA=${2:?}; shift 2 ;;
    --baseline) BASELINE=${2:?}; shift 2 ;;
    --revert) REVERT=1; shift ;;
    --settle) SETTLE_MIN=${2:?}; shift 2 ;;
    --window) WINDOW_MIN=${2:?}; shift 2 ;;
    *) echo "unknown argument $1" >&2; exit 2 ;;
  esac
done
case "$MODE" in baseline|planB) ;; *) sed -n '2,8p' "$0" >&2; exit 2 ;; esac

NS=security
HOST=onepassword-connect.security.svc.cluster.local
CURL_IMAGE='docker.io/curlimages/curl:8.17.0@sha256:935d9100e9ba842cdb060de42472c7ca90cfe9a7c96e4dacb55e79e560b3ff40'
REPO=${REPO:-$(cd "$(dirname "$0")/../.." && pwd)}
REVERT_WT=${REVERT_WT:-$HOME/Code/homelab-migration/vdhinfra-connect-revert}
CTX_WANT=${CTX_WANT:-admin@vdhinfra-local}
KEEP="hack/ops/connect-tls-check.sh docs/design/onepassword-connect-tls-20261205.md"
CHAIN_KS="onepassword-connect-pki external-secrets onepassword-connect external-secrets-stores external-secrets-stores-mypka external-secrets-stores-devtenant"
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
OUT_DIR=${OUT_DIR:-.}
OUT="$OUT_DIR/connect-tls-check-$MODE-$STAMP.txt"
: > "$OUT" || exit 2
T0=$(date +%s)
FAIL=0
ts() { date -u +%H:%M:%SZ; }
el() { echo "+$(( ($(date +%s) - T0) / 60 ))m$(( ($(date +%s) - T0) % 60 ))s"; }
pass() { echo "PASS $(ts) $*" | tee -a "$OUT"; }
fail() { echo "FAIL $(ts) $*" | tee -a "$OUT"; FAIL=1; }
note() { echo "INFO $(ts) $*" | tee -a "$OUT"; }
k() { kubectl "$@"; }

[ "$(k config current-context)" = "$CTX_WANT" ] || { note "kube context is not $CTX_WANT; stop"; exit 2; }
note "mode $MODE at $STAMP (sha ${SHA:-none}, revert $REVERT, settle ${SETTLE_MIN}m, window ${WINDOW_MIN}m)"

# ---- shared readers ---------------------------------------------------------------------------------------------
# 1Password stores: "<kind> <ns|-> <name> <scheme> <ready>"
stores() {
  { k get clustersecretstore -o jsonpath='{range .items[*]}ClusterSecretStore - {.metadata.name} {.spec.provider.onepassword.connectHost} {.status.conditions[?(@.type=="Ready")].status}{"\n"}{end}'
    k get secretstore -A -o jsonpath='{range .items[*]}SecretStore {.metadata.namespace} {.metadata.name} {.spec.provider.onepassword.connectHost} {.status.conditions[?(@.type=="Ready")].status}{"\n"}{end}'
  } | awk 'NF>=4 && $4 ~ /^https?:/ {split($4,u,":"); print $1, $2, $3, u[1], (NF>=5 ? $5 : "none")}'
}
# ExternalSecrets on a 1Password store:
#   "<ns> <name> <storeKind> <storeName> <ready> <reason> <refreshTime> <refreshInterval> <refreshPolicy> <syncable>"
# syncable=yes only for refreshPolicy Periodic with a non-zero refreshInterval: a force-sync never refreshes the
# others (devtenant-dev-write-tokens, refreshInterval 0, gave the false FAIL of the 2026-12-08 08:08Z run).
ess() {
  local sk
  sk=$(stores | awk '{print $1"/"($1=="SecretStore"?$2"/":"")$3}' | tr '\n' ' ')
  k get externalsecret -A -o json | jq -r --arg sk " $sk" '.items[]
    | (.spec.secretStoreRef.kind // "SecretStore") as $k
    | ($k + "/" + (if $k == "SecretStore" then .metadata.namespace + "/" else "" end) + (.spec.secretStoreRef.name // "")) as $key
    | select($sk | contains(" " + $key + " "))
    | ((.status.conditions // []) | map(select(.type == "Ready")) | .[0] // {}) as $c
    | (.spec.refreshInterval // "1h") as $ri | (.spec.refreshPolicy // "Periodic") as $rp
    | [.metadata.namespace, .metadata.name, $k, .spec.secretStoreRef.name, ($c.status // "?"), ($c.reason // "?"),
       (.status.refreshTime // "-"), $ri, $rp, (if $rp == "Periodic" and ($ri | test("^[0hms.]+$") | not) then "yes" else "no" end)]
    | @tsv' | tr '\t' ' '
}
canary_pick() { # <kind> <ns|-> <store> -> "<es_ns> <es_name>" or empty
  ess | awk -v k="$1" -v n="$2" -v s="$3" '$3==k && $4==s && (k=="ClusterSecretStore" || $1==n) && $5=="True" && $10=="yes" {print ($1=="security"?0:1), $1, $2}' \
    | sort | head -n 1 | cut -d' ' -f2-
}
# Pinned public CA (ConfigMaps only). body_hash = sha256 of the PEM body without armour lines, the same formula the
# probe Job applies to the projected live ca.crt.
cm_pem() { k -n "$1" get configmap "$2" -o 'jsonpath={.data.ca\.crt}' 2>/dev/null; }
body_hash() { grep -v -- ----- | tr -d '\n' | shasum -a 256 | cut -d' ' -f1; }
# NB: never combine -fingerprint with -ext (OpenSSL 4.1.1 then prints a different digest, measured 2026-12-08).
fp() { openssl x509 -noout -fingerprint -sha256 2>/dev/null | cut -d= -f2; }

# ---- baseline ---------------------------------------------------------------------------------------------------
if [ "$MODE" = baseline ]; then
  note "flux source $(k -n flux-system get gitrepository flux-system -o jsonpath='{.status.artifact.revision}')"
  stores | sed 's/^/STORE /' | tee -a "$OUT" >/dev/null
  ess | awk '{print "ES", $1, $2, $3, $4, $5, $6, $8, $9, $10}' | tee -a "$OUT" >/dev/null
  # Canary per store, recorded here and used unchanged by planB and by the rollback readback:
  # Ready ExternalSecret with syncable=yes, security namespace first, then by name. None -> store-Ready check only.
  while read -r kind ns name scheme ready; do
    c=$(canary_pick "$kind" "$ns" "$name")
    if [ -n "$c" ]; then echo "CANARY $kind $ns $name $c"
    else echo "CANARY $kind $ns $name - - none: no Ready ExternalSecret with a periodic non-zero refresh on this store"; fi
  done < <(stores) | tee -a "$OUT"
  note "stores $(stores | wc -l | tr -d ' ') (not Ready: $(stores | awk '$5!="True"' | wc -l | tr -d ' ')), ES on them $(ess | wc -l | tr -d ' ') (not Ready: $(ess | awk '$5!="True"' | wc -l | tr -d ' '))"
  note "RESULT BASELINE written $OUT"
  exit 0
fi

# ---- planB: applied? --------------------------------------------------------------------------------------------
git -C "$REPO" fetch -q origin main 2>/dev/null || note "git fetch failed; using the local origin/main"
ON_MAIN=0
if [ -n "$SHA" ] && git -C "$REPO" cat-file -e "$SHA^{commit}" 2>/dev/null && git -C "$REPO" merge-base --is-ancestor "$SHA" origin/main; then ON_MAIN=1; fi
LIVE_HTTPS=$(stores | awk '$4=="https"' | wc -l | tr -d ' ')
LIVE_TLSENV=$(k -n $NS get deploy onepassword-connect-web -o jsonpath='{.spec.template.spec.containers[*].env[*].name}' | tr ' ' '\n' | grep -c '^OP_HTTPS_PORT$')
note "applied? sha on origin/main=$ON_MAIN, https stores live=$LIVE_HTTPS, Connect OP_HTTPS_PORT=$LIVE_TLSENV"
if [ "$ON_MAIN" = 0 ]; then
  note "plan B not applied (${SHA:-no --sha} is not on origin/main): nothing done (no Job, no sync, no revert)"
  note "RESULT NOT-APPLIED"
  exit 3
fi
[ -n "$BASELINE" ] && [ -s "$BASELINE" ] || { note "plan B is on main but --baseline <file> is missing; stop"; exit 2; }
grep -q '^STORE ' "$BASELINE" || { note "baseline $BASELINE has no STORE lines; stop"; exit 2; }
grep -q '^CANARY ' "$BASELINE" || { note "baseline $BASELINE has no CANARY lines (older format): take a fresh baseline; stop"; exit 2; }
if [ "$REVERT" = 1 ]; then  # validate the rollback route BEFORE anything else, so a FAIL can always be reverted
  if [ -d "$REVERT_WT" ]; then
    [ -z "$(git -C "$REVERT_WT" status --porcelain --untracked-files=no)" ] || { note "revert worktree $REVERT_WT is dirty; stop"; exit 2; }
  else
    git -C "$REPO" worktree add --detach "$REVERT_WT" origin/main >/dev/null 2>&1 || { note "cannot create revert worktree $REVERT_WT; stop"; exit 2; }
  fi
  note "rollback route ready: worktree $REVERT_WT"
fi
SHORT=$(git -C "$REPO" rev-parse --short "$SHA")

# Kustomizations carrying a file of the commit (longest spec.path prefix per file) + the Connect/ESO chain.
KS_PATHS=$(k -n flux-system get kustomization -o jsonpath='{range .items[*]}{.metadata.name} {.spec.path}{"\n"}{end}' | sed 's# \./# #')
KS=$CHAIN_KS
for f in $(git -C "$REPO" diff-tree --no-commit-id --name-only -r "$SHA" -- kubernetes/main); do
  best=$(echo "$KS_PATHS" | awk -v f="$f" '{p=$2"/"} index(f,p)==1 && length(p)>L {L=length(p); n=$1} END{print n}')
  [ -n "$best" ] && [ "$best" != cluster-apps ] && KS="$KS $best"
done
KS=$(echo "$KS" | tr ' ' '\n' | awk 'NF && !s[$0]++' | tr '\n' ' ')
note "Kustomizations to settle: $KS"

applied_ok() { # $1 ks name -> 0 when its last applied revision contains SHA and it is Ready
  local r rev
  r=$(k -n flux-system get kustomization "$1" -o jsonpath='{.status.lastAppliedRevision} {.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null) || return 1
  rev=${r%% *}; rev=${rev##*:}
  [ "${r##* }" = True ] && [ -n "$rev" ] && git -C "$REPO" merge-base --is-ancestor "$SHA" "$rev" 2>/dev/null
}

# ---- rollback ---------------------------------------------------------------------------------------------------
readback_http() { # after the revert: stores Ready on http + one forced sync per store
  local deadline=$(( $(date +%s) + 600 )) bad
  while :; do
    bad=$(stores | awk '$4!="http" || $5!="True"' | wc -l | tr -d ' ')
    [ "$bad" = 0 ] && break
    [ "$(date +%s)" -lt "$deadline" ] || { note "readback: $bad store(s) not Ready on http after 10 min"; return 1; }
    sleep 15
  done
  note "readback $(el): every 1Password store Ready on http"
  FAIL=0; force_sync_all; [ "$FAIL" = 0 ]
}
rollback() {
  local tr rsha i
  tr=$(date +%s)
  note "ROLLBACK START $(el): git revert $SHORT on origin/main"
  for i in 1 2 3; do
    git -C "$REVERT_WT" fetch -q origin main && git -C "$REVERT_WT" checkout -q --detach origin/main || { note "rollback: fetch/checkout failed"; return 1; }
    # The revert keeps the check tooling and its design note as they are on main ($KEEP): they are not part of the
    # cluster change, and a later commit may have modified them (modify/delete conflict otherwise). Any other
    # conflict aborts.
    git -C "$REVERT_WT" revert --no-commit "$SHA" >/dev/null 2>&1
    for kp in $KEEP; do
      git -C "$REVERT_WT" cat-file -e "HEAD:$kp" 2>/dev/null && git -C "$REVERT_WT" checkout HEAD -- "$kp" >/dev/null 2>&1
    done
    if [ -n "$(git -C "$REVERT_WT" diff --name-only --diff-filter=U)" ] || git -C "$REVERT_WT" diff --cached --quiet; then
      git -C "$REVERT_WT" revert --abort >/dev/null 2>&1 || git -C "$REVERT_WT" reset -q --hard HEAD
      note "rollback: git revert $SHORT does not apply cleanly on origin/main; aborted; revert by hand"; return 1
    fi
    git -C "$REVERT_WT" commit -q -m "revert(onepassword-connect): wq-284 plan B ($SHORT) - connect-tls-check FAIL

Automatic rollback by hack/ops/connect-tls-check.sh planB --revert (chg-2026-12-03-004).
Evidence $(basename "$OUT")." || return 1
    rsha=$(git -C "$REVERT_WT" rev-parse HEAD)
    gitleaks git --log-opts="-1 $rsha" --no-banner --redact "$REVERT_WT" >/dev/null 2>&1 || note "rollback: gitleaks flagged the revert or is missing; pushing anyway (a revert restores reviewed main content)"
    if git -C "$REVERT_WT" push -q origin "$rsha:refs/heads/main" 2>>"$OUT"; then note "rollback: pushed revert $rsha (try $i) $(el)"; break; fi
    note "rollback: push try $i refused (main moved or hook); retrying"; rsha=""
  done
  [ -n "$rsha" ] || { note "rollback: push failed 3x"; return 1; }
  flux reconcile source git flux-system -n flux-system >/dev/null 2>&1 || true
  SHA_BACK=$SHA; SHA=$rsha
  for ks in $KS; do k -n flux-system annotate --overwrite kustomization "$ks" reconcile.fluxcd.io/requestedAt="$(date +%s)" >/dev/null 2>&1 || true; done
  local deadline=$(( $(date +%s) + 900 )) left
  while :; do
    left=""; for ks in $CHAIN_KS; do [ "$ks" = onepassword-connect-pki ] && continue; applied_ok "$ks" || left="$left $ks"; done
    [ -z "$left" ] && break
    [ "$(date +%s)" -lt "$deadline" ] || { note "rollback: not applied after 15 min:$left"; SHA=$SHA_BACK; return 1; }
    sleep 15
  done
  SHA=$SHA_BACK
  note "rollback: Flux applied the revert $(el)"
  k -n $NS rollout status deploy/onepassword-connect-web --timeout=300s >/dev/null 2>&1 && note "rollback: Connect rolled out" || note "rollback: Connect rollout not complete"
  readback_http || return 1
  note "ROLLBACK DONE in $(( $(date +%s) - tr ))s (trigger to readback OK), total $(el)"
}
finish_fail() {
  note "RESULT FAIL plan B $SHORT ($1)"
  if [ "$REVERT" = 1 ]; then
    if rollback; then note "RESULT ROLLED-BACK"; exit 1; fi
    note "RESULT ROLLBACK-FAILED: Atlas must revert $SHORT by hand (git revert + push + flux reconcile)"; exit 4
  fi
  note "report only (no --revert)"; exit 1
}

# ---- forced sync: one ExternalSecret per store (Ready in the baseline, security namespace preferred) ---------------
force_sync_all() { # one forced sync per store, on the canary recorded in the baseline (same choice in the readback)
  local kind ns name scheme ready line e_ns e_name before after ok
  while read -r kind ns name scheme ready <&3; do
    line=$(grep "^CANARY $kind $ns $name " "$BASELINE" | head -n 1)
    [ -n "$line" ] || { fail "$kind $ns/$name has no CANARY line in the baseline"; continue; }
    set -- $line; e_ns=$5; e_name=$6
    if [ "$e_ns" = - ]; then
      # No syncable ExternalSecret on this store: store-Ready only. The annotation re-triggers the store's
      # validation (vault list through Connect); this is NOT a secret-sync proof and is logged as such.
      if [ "$kind" = ClusterSecretStore ]; then k annotate clustersecretstore "$name" connect-tls-check/validate="$(date +%s)" --overwrite >/dev/null
      else k -n "$ns" annotate secretstore "$name" connect-tls-check/validate="$(date +%s)" --overwrite >/dev/null; fi
      sleep 20
      r=$(stores | awk -v k="$kind" -v n="$ns" -v s="$name" '$1==k && $2==n && $3==s {print $5}')
      [ "$r" = True ] && pass "$kind $ns/$name: no syncable canary ExternalSecret; store Ready after a re-validate (store check only, no sync proof)" \
                     || fail "$kind $ns/$name: no canary ExternalSecret and store Ready=$r after a re-validate"
      continue
    fi
    before=$(k -n "$e_ns" get externalsecret "$e_name" -o jsonpath='{.status.refreshTime}')
    k -n "$e_ns" annotate externalsecret "$e_name" force-sync="$(date +%s)" --overwrite >/dev/null
    ok=""
    for _ in $(seq 1 45); do
      after=$(k -n "$e_ns" get externalsecret "$e_name" -o jsonpath='{.status.refreshTime} {.status.conditions[?(@.type=="Ready")].status} {.status.conditions[?(@.type=="Ready")].reason}')
      set -- $after
      if [ "${1:-}" != "$before" ] && [ "${2:-}" = True ]; then ok=1; break; fi
      sleep 2
    done
    [ -n "$ok" ] && pass "forced sync $e_ns/$e_name via $kind $ns/$name: fresh refreshTime, Ready" \
                 || fail "forced sync $e_ns/$e_name via $kind $ns/$name: no fresh Ready (${2:-?}/${3:-?})"
  done 3< <(stores)
}

# ---- 1. settle --------------------------------------------------------------------------------------------------
flux reconcile source git flux-system -n flux-system >/dev/null 2>&1 || true
deadline=$(( T0 + SETTLE_MIN * 60 )); bad_since=""
while :; do
  left=""; for ks in $KS; do applied_ok "$ks" || left="$left $ks"; done
  hr=$(k -n $NS get helmrelease onepassword-connect -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}')
  [ -z "$left" ] && [ "$hr" = True ] && break
  # early trigger: a store already on https that stays not Ready for 5 min will not heal by waiting longer
  if [ -n "$(stores | awk '$4=="https" && $5!="True"')" ]; then
    bad_since=${bad_since:-$(date +%s)}
    [ $(( $(date +%s) - bad_since )) -lt 300 ] || { fail "settle $(el): https store(s) not Ready for 5 min: $(stores | awk '$4=="https" && $5!="True" {printf "%s/%s ", $2, $3}')"; finish_fail settle-early; }
  else bad_since=""; fi
  [ "$(date +%s)" -lt "$deadline" ] || { fail "not settled after ${SETTLE_MIN}m:${left:- (Kustomizations ok)} HelmRelease Ready=$hr"; finish_fail settle; }
  sleep 15
done
pass "settled $(el): every Kustomization applied $SHORT and is Ready; Connect HelmRelease Ready"

# ---- 2. checks --------------------------------------------------------------------------------------------------
for c in onepassword-connect-ca onepassword-connect-tls; do
  r=$(k -n $NS get certificate "$c" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null || true)
  [ "$r" = True ] && pass "certificate $c Ready" || fail "certificate $c Ready=${r:-missing}"
done
PUB_PEM=$(cm_pem $NS onepassword-connect-ca-public)
CA_TXT=$(printf '%s\n' "$PUB_PEM" | openssl x509 -noout -text 2>/dev/null || true)
echo "$CA_TXT" | grep -q 'X509v3 Name Constraints: critical' && pass "CA Name Constraints critical" || fail "CA Name Constraints not critical/missing"
for n in onepassword-connect.security.svc.cluster.local onepassword-connect.security.svc onepassword-connect.security onepassword-connect; do
  echo "$CA_TXT" | grep -Eq "DNS:$n\$" || fail "CA permitted name missing: $n"
done
[ "$(echo "$CA_TXT" | grep -c 'DNS:')" = 4 ] && pass "CA permits exactly 4 DNS names" || fail "CA permitted DNS count is not 4"
PUB_H=$(printf '%s\n' "$PUB_PEM" | body_hash)
DT_H=$(cm_pem devtenant-build onepassword-connect-ca | body_hash)
note "pinned CA fingerprint $(printf '%s\n' "$PUB_PEM" | fp)"
k -n $NS rollout status deploy/onepassword-connect-web --timeout=180s >/dev/null 2>&1 && pass "deploy/onepassword-connect-web rolled out" || fail "deploy/onepassword-connect-web rollout not complete"
k -n $NS rollout status deploy/external-secrets --timeout=180s >/dev/null 2>&1 && pass "deploy/external-secrets rolled out" || fail "deploy/external-secrets rollout not complete"
case " $(k -n $NS get deploy external-secrets -o jsonpath='{.spec.template.spec.containers[0].env[*].name}') " in
  *" SSL_CERT_DIR "*) pass "ESO controller has SSL_CERT_DIR" ;; *) fail "ESO controller lacks SSL_CERT_DIR" ;; esac
for d in external-secrets onepassword-connect; do
  case " $(k -n $NS get deploy "$d" -o jsonpath='{.spec.template.spec.containers[*].env[*].name}') " in
    *" GODEBUG "*) note "$d sets GODEBUG (check tlsmlkem)" ;; *) note "$d sets no GODEBUG" ;; esac
done
# Argus C2: token proof offline. The commit must not touch any SOPS file (the Connect token and credentials live in
# security/external-secrets/app/secret.sops.yaml); the forced syncs below prove the token still works.
NSOPS=$(git -C "$REPO" diff-tree --no-commit-id --name-only -r "$SHA" | grep -c '\.sops\.yaml$')
[ "$NSOPS" = 0 ] && pass "commit $SHORT touches 0 *.sops.yaml (Connect token unchanged by this change)" || fail "commit $SHORT touches $NSOPS *.sops.yaml file(s)"

JOB=connect-tls-check-$(echo "$STAMP" | tr 'A-Z' 'a-z')
k -n $NS apply -f - >/dev/null <<EOF
apiVersion: batch/v1
kind: Job
metadata:
  name: $JOB
spec:
  backoffLimit: 0
  ttlSecondsAfterFinished: 900
  template:
    metadata:
      labels: {app.kubernetes.io/name: onepassword-connect-tls-check}
    spec:
      restartPolicy: Never
      automountServiceAccountToken: false
      securityContext: {runAsNonRoot: true, runAsUser: 65534, runAsGroup: 65534, seccompProfile: {type: RuntimeDefault}}
      containers:
        - name: check
          image: $CURL_IMAGE
          securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: ["ALL"]}}
          command: ["/bin/sh", "-c"]
          args:
            - |
              curl -sS -v --max-time 10 --cacert /ca/ca.crt -o /dev/null -w 'TLS code=%{http_code} verify=%{ssl_verify_result}\n' https://$HOST/heartbeat 2>&1 | grep -E '^TLS code=|SSL connection using'
              curl -sS --max-time 10 -o /dev/null https://$HOST/heartbeat 2>/dev/null; echo "NOCA rc=\$?"
              curl -sS --max-time 5 -o /dev/null -w 'HTTP code=%{http_code}\n' http://$HOST/heartbeat 2>/dev/null || echo "HTTP refused"
              echo "CAHASH \$(grep -v -- ----- /ca/ca.crt | tr -d '\\n' | sha256sum | cut -d' ' -f1)"
          volumeMounts: [{name: ca, mountPath: /ca, readOnly: true}]
      volumes:
        - name: ca
          secret: {secretName: onepassword-connect-ca, items: [{key: ca.crt, path: ca.crt}]}
EOF
k -n $NS wait --for=condition=complete "job/$JOB" --timeout=120s >/dev/null 2>&1 || note "probe job did not complete cleanly"
LOG=$(k -n $NS logs "job/$JOB" 2>/dev/null || true)
echo "$LOG" | sed 's/^/LOG /' >> "$OUT"
echo "$LOG" | grep -q '^TLS code=200 verify=0' && pass "https with CA: 200, verified" || fail "https with CA not 200/verified"
echo "$LOG" | grep -q '^NOCA rc=60' && pass "https without CA refused (rc 60)" || fail "https without CA not refused with rc 60"
echo "$LOG" | grep -q '^HTTP code=200' && fail "plain HTTP :80 still answers" || pass "plain HTTP :80 refused (Service has no port 80)"
LIVE_H=$(echo "$LOG" | sed -n 's/^CAHASH //p' | head -n 1)
[ -n "$LIVE_H" ] && [ "$LIVE_H" = "$PUB_H" ] && pass "live CA (in-Job hash) = ConfigMap security/onepassword-connect-ca-public" \
  || fail "live CA hash ${LIVE_H:-missing} != security public pin ${PUB_H:-missing}"
[ -n "$LIVE_H" ] && [ "$LIVE_H" = "$DT_H" ] && pass "live CA (in-Job hash) = ConfigMap devtenant-build/onepassword-connect-ca" \
  || fail "live CA hash ${LIVE_H:-missing} != devtenant-build pin ${DT_H:-missing}"
note "TLS as negotiated: $(echo "$LOG" | sed -n 's/.*SSL connection using //p' | head -n 1) (measured 12-05: Connect offers no X25519MLKEM768)"

while read -r kind ns name scheme ready; do
  [ "$ready" = True ] && [ "$scheme" = https ] && pass "$kind $ns/$name Ready on https" || fail "$kind $ns/$name Ready=$ready scheme=$scheme"
done < <(stores)
[ "$(stores | wc -l | tr -d ' ')" = "$(grep -c '^STORE ' "$BASELINE")" ] && pass "store count = baseline" || fail "store count differs from baseline"
force_sync_all
[ "$FAIL" = 0 ] || finish_fail checks

# ---- 3. window --------------------------------------------------------------------------------------------------
note "window ${WINDOW_MIN}m starts $(el)"
wend=$(( $(date +%s) + WINDOW_MIN * 60 ))
while [ "$(date +%s)" -lt "$wend" ]; do
  bad_s=$(stores | awk '$5!="True" || $4!="https" {print $1"/"$2"/"$3}' | tr '\n' ' ')
  bad_e=$(ess | awk '$5=="False" || $6=="SecretSyncedError" {print $1, $2}' | while read -r n e; do grep -q "^ES $n $e .* True " "$BASELINE" && printf '%s/%s ' "$n" "$e"; done)
  if [ -n "$bad_s$bad_e" ]; then fail "window $(el): stores [${bad_s}] ExternalSecrets [${bad_e}]"; finish_fail window; fi
  sleep "$POLL_S"
done
pass "window ${WINDOW_MIN}m clean: every store Ready on https, no baseline-healthy ExternalSecret went Ready=False/SecretSyncedError"
note "RESULT PASS plan B $SHORT total $(el)"
exit 0
