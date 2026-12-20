#!/usr/bin/env bash
# G1 row a, step C: SSE canary on two throw-away MinIO instances (production untouched). CHANGES THE CLUSTER
# (creates and deletes namespace sse-canary only). Runs 08:00-22:59, by Larry.
#   10-canary.sh check       server-side dry run of canary.yaml (nothing created) + static checks
#   10-canary.sh run         create, run client Job, disk proof, evidence on stdout; leaves the namespace for inspection
#   10-canary.sh teardown    delete namespace sse-canary (no data of anyone lives there)
# PASS = T1, T2, T3 RESULT=PASS, negative controls refused, disk proof PASS with valid positive controls.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); . "$HERE/lib.sh"
MODE=${1:-check}; NS=sse-canary
case "$MODE" in
check)
  k apply --dry-run=server -f "$HERE/canary.yaml" >/dev/null 2>&1 && pass "canary.yaml accepted by the API server (dry run, nothing created)" \
    || fail "server dry run refused canary.yaml (admission policy? run it without redirect to read the reason)"
  say "RESULT: $FAILS failure(s)"; [ "$FAILS" = 0 ]; exit ;;
teardown)
  k delete namespace "$NS" --wait=true --timeout=180s; exit ;;
run) ;;
*) say "usage: $0 check|run|teardown"; exit 2 ;;
esac
refuse_frozen
k get namespace "$NS" >/dev/null 2>&1 && { say "refuse: namespace $NS exists; run teardown first"; exit 2; }
# namespace first, then the two Secrets from random bytes in pipes (values never printed, never in argv), then the rest
k create namespace "$NS" >/dev/null 2>&1 || true
python3 -I -c 'import secrets,string;a=string.ascii_letters+string.digits;print("".join(secrets.choice(a) for _ in range(40)),end="")' |
  k -n "$NS" create secret generic canary-root --from-literal=user=canaryroot --from-file=password=/dev/stdin >/dev/null && pass "Secret canary-root created" || { fail "canary-root"; exit 1; }
python3 -I -c 'import base64,os;print("canary-key:"+base64.b64encode(os.urandom(32)).decode(),end="")' |
  k -n "$NS" create secret generic canary-kms --from-file=MINIO_KMS_SECRET_KEY=/dev/stdin >/dev/null && pass "Secret canary-kms created" || { fail "canary-kms"; exit 1; }
k apply -f "$HERE/canary.yaml" >/dev/null && pass "canary manifests applied"
k -n "$NS" rollout status deploy/minio-nokms --timeout=180s >/dev/null && k -n "$NS" rollout status deploy/minio-kms --timeout=180s >/dev/null \
  && pass "both throw-away MinIO instances ready" || { fail "MinIO instances not ready"; exit 1; }
for _ in $(seq 120); do
  s=$(k -n "$NS" get job canary-client -o jsonpath='{.status.succeeded}{"/"}{.status.failed}' 2>/dev/null); case "$s" in 1/*|*/1) break;; esac; sleep 5
done
say "--- client Job result lines (only PASS/FAIL/INFO/RESULT lines are kept)"
for c in t1-mc t2-restic t3-barman; do k -n "$NS" logs job/canary-client -c "$c" 2>&1 | grep -E '^T[123] (PASS|FAIL|INFO|RESULT)'; done
res=$(for c in t1-mc t2-restic t3-barman; do k -n "$NS" logs job/canary-client -c "$c" 2>&1 | grep -c -E '^T[123] RESULT=PASS'; done | awk '{t+=$1} END{print t+0}')
[ "$res" = 3 ] && pass "T1 T2 T3 all RESULT=PASS" || fail "client steps passing: $res of 3"
# --- disk proof, from outside, read-only exec cat into a local python (content is never printed)
cat >"${TMPDIR:-/tmp}/forge-sse-canary-proof.py" <<'PY'
import os, subprocess, sys
K, NS = os.environ.get("KUBECTL", "kubectl"), "sse-canary"
def cat(dep, path):
    p = subprocess.run([K, "-n", NS, "exec", "deploy/" + dep, "--", "sh", "-c", "cat " + path], capture_output=True)
    return p.stdout if p.returncode == 0 else None
def ls(dep, path):
    p = subprocess.run([K, "-n", NS, "exec", "deploy/" + dep, "--", "sh", "-c", "ls " + path], capture_output=True)
    return p.stdout.decode().split() if p.returncode == 0 else []
def part(dep, bucket, obj):
    for d in ls(dep, "/data/%s/%s" % (bucket, obj)):
        if d != "xl.meta":
            b = cat(dep, "/data/%s/%s/%s/part.1" % (bucket, obj, d))
            if b: return b
    return None
M, S = b"FORGE-SSE-CANARY-MARKER", b"CANARYSECRETVALUE0123456789abcdef0123456789"
res = {}
res["control: plain bucket on kms instance holds the marker in clear"] = M in (part("minio-kms", "t-plain", "marker") or b"")
res["ciphertext: default-sse bucket part has NO marker"] = (lambda b: b is not None and M not in b)(part("minio-kms", "t-sse", "marker"))
res["ciphertext: per-request header part has NO marker"] = (lambda b: b is not None and M not in b)(part("minio-kms", "t-plain", "marker-hdr"))
meta = cat("minio-kms", "/data/t-sse/marker/xl.meta") or b""
res["sealed metadata present on the sse object"] = b"Server-Side-Encryption" in meta
res["sealed metadata absent on the plain object (control)"] = b"Server-Side-Encryption" not in (cat("minio-kms", "/data/t-plain/marker/xl.meta") or b"x")
iam_n = cat("minio-nokms", "/data/.minio.sys/config/iam/users/canaryuser/identity.json/xl.meta") or b""
iam_k = cat("minio-kms", "/data/.minio.sys/config/iam/users/canaryuser/identity.json/xl.meta") or b""
res["control: IAM secret in clear on the instance WITHOUT kms"] = S in iam_n
res["IAM secret NOT in clear on the instance WITH kms"] = len(iam_k) > 0 and S not in iam_k
bad = [k for k, v in res.items() if not v]
for k, v in res.items(): print("%s  %s" % ("PASS" if v else "FAIL", k))
sys.exit(1 if bad else 0)
PY
python3 -I "${TMPDIR:-/tmp}/forge-sse-canary-proof.py" && pass "disk proof (controls valid, ciphertext proven)" || fail "disk proof"
say "RESULT: $FAILS failure(s). Leave the namespace until the evidence is saved, then: $0 teardown"
[ "$FAILS" = 0 ]
