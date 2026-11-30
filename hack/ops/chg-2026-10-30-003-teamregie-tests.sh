#!/usr/bin/env bash
# chg-2026-10-30-003 (wq-145, card tsk-2026-10-30-122): teamregie flows platform part.
# Tests per docs/design/teamregie-metrics-proxy.md and Argus C1-C9 (2026-11-26T06:28:27Z).
#
#   pre:   vap-dryrun  live mypka objects vs the NEW mypka-platform-objects VAP (server diff + what it would deny)
#          p1          promtool check + test rules, plus mutation control (C5 matcher dropped -> T3 must FAIL)
#          n4          writer unit test (contract, C3 target refusal, C5, C6)
#   post (after Flux applied from main):
#          canary      kubectl create job --from=cronjob/teamregie-flows-writer, wait, log line + exit
#          p2          flows.json fresh (<5 min) and last-success values == CronJob .status.lastSuccessfulTime
#          n1          teamregie sync container cannot reach Prometheus :9090; control forgejo :2222 connects
#          n2          throwaway Job in mypka (no tenant CNP) cannot reach Prometheus: proves the CCNP
#          n3          flows.json: only the 7 names, no paths/IPs/instance/file/role/exported_
#          n5          VAP: tenant patch/delete of the CM Forbidden; control: unlabelled tenant CM update allowed (C1)
#          n5b         VAP: tenant create teamregie-flows Forbidden; create other name + platform label Forbidden (C2)
#          n6          writer SA rights: only get/patch/update on the one CM (C4)
#          c7          debug Job with the writer's labels: allowed targets connect, others drop (C7)
#          p4          Argus P4 (C9): the mypka-teamregie-flows prune set is exactly CM + Role + RoleBinding
#          post        all post tests in order (canary first)
# Argus canary P1 = n5, P2 = n5b (+ exact VAP message), P3 = c7 + n6 + canary "wrote N series", P4 = p4.
#
# Evidence: ops/evidence/chg-2026-10-30-003/<test>-<UTC>.txt, write-once (noclobber), client-term checked.
# Every kubectl write here is either --dry-run=server or a Job with ttlSecondsAfterFinished (no deletes).
# Never prints a secret: no Secret is read; the token never leaves the pod.
set -euo pipefail
set -C   # write-once evidence

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
EVD="$REPO/ops/evidence/chg-2026-10-30-003"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
PROMTOOL="${PROMTOOL:-promtool}"
IMG="docker.io/library/python:3.13.15-bookworm@sha256:227b6570d6ee07061ae6ca2eb04dedfb6d2b34045835f343065b9869e4d427ea"
TENANT="system:serviceaccount:mypka:mypka-tenant"
WRITER="system:serviceaccount:observability:teamregie-flows-writer"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/teamregie-tests.XXXXXX")"
FAIL=0

client_check() {
  python3 -I -c 'import sys,os; sys.path.insert(0,os.path.expanduser("~/Code/pka-wires/chase/bin")); from client_filter import load_terms,hits; t=load_terms(os.path.expanduser("~/.config/pka-chase/v2/client-terms.sha256")); sys.exit(1 if hits(open(sys.argv[1]).read(),t) else 0)' "$1" \
    || { echo "CLIENT-TERM CHECK FAILED or term list missing: $1 -> STOP"; exit 3; }
}

# ev <name>: start an evidence file; prints its path
ev() { local f="$EVD/$1-$TS.txt"; : > "$f"; echo "# $1 chg-2026-10-30-003 wq-145 $(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "$f"; echo "$f"; }
pass() { echo "PASS $*" | tee -a "$F"; }
fail() { echo "FAIL $*" | tee -a "$F"; FAIL=1; }
finish() { echo "RESULT $([ "$FAIL" = 0 ] && echo PASS || echo FAIL)" | tee -a "$F"; client_check "$F"; }

# expect_forbidden <label> <cmd...>
expect_forbidden() {
  local label="$1"; shift
  local out; out="$("$@" 2>&1 || true)"
  echo "\$ ${*}" >> "$F"; echo "$out" >> "$F"
  if grep -q "mypka-platform-objects" <<<"$out" && grep -qi "forbidden" <<<"$out"; then pass "$label"; else fail "$label"; fi
}
expect_allowed() {
  local label="$1"; shift
  local out rc=0; out="$("$@" 2>&1)" || rc=$?
  echo "\$ ${*}" >> "$F"; echo "$out" >> "$F"
  if [ "$rc" = 0 ]; then pass "$label"; else fail "$label"; fi
}

flows_json() { kubectl -n mypka get cm teamregie-flows -o jsonpath='{.data.flows\.json}'; }

# run_probe_job <ns> <name> <labels-json> <sa> <python-src>: Job (ttl 600), wait, print logs
run_probe_job() {
  local ns="$1" name="$2" labels="$3" sa="$4" src="$5"
  python3 -I - "$ns" "$name" "$labels" "$sa" "$src" "$IMG" >| "$WORK/$name.json" <<'PY'
import json, sys
ns, name, labels, sa, src, img = sys.argv[1:7]
labels = json.loads(labels)
pod = {
  "restartPolicy": "Never", "automountServiceAccountToken": False, "enableServiceLinks": False,
  "securityContext": {"runAsNonRoot": True, "runAsUser": 10000, "runAsGroup": 10000, "seccompProfile": {"type": "RuntimeDefault"}},
  "containers": [{"name": "probe", "image": img, "command": ["python3", "-I", "-c", src],
    "env": [{"name": "HOME", "value": "/tmp"}],
    "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}},
    "resources": {"requests": {"cpu": "10m", "memory": "32Mi"}, "limits": {"memory": "128Mi"}}}],
}
if sa:
  pod["serviceAccountName"] = sa
print(json.dumps({"apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": name, "namespace": ns, "labels": labels},
  "spec": {"backoffLimit": 0, "activeDeadlineSeconds": 120, "ttlSecondsAfterFinished": 600,
           "template": {"metadata": {"labels": labels}, "spec": pod}}}))
PY
  kubectl create -f "$WORK/$name.json" >/dev/null
  kubectl -n "$ns" wait --for=condition=complete --timeout=150s "job/$name" >/dev/null 2>&1 \
    || kubectl -n "$ns" wait --for=condition=failed --timeout=5s "job/$name" >/dev/null 2>&1 || true
  kubectl -n "$ns" logs "job/$name" 2>&1
}

# Python connect probe: prints "<label> OPEN|DROP <detail>" per target
PROBE_SRC='
import socket, sys, os
def probe(label, host, port, t=4):
    try:
        s = socket.create_connection((host, port), timeout=t); s.close(); print(label, "OPEN")
    except Exception as e:
        print(label, "DROP", type(e).__name__)
'

t_vap_dryrun() {
  F="$(ev vap-dryrun)"
  local new="$REPO/kubernetes/main/apps/mypka/boundary/app/admission-policy.yaml"
  yq 'select(.kind == "ValidatingAdmissionPolicy" and .metadata.name == "mypka-platform-objects")' "$new" >| "$WORK/vap.yaml"
  echo "## 1. server-side diff of VAP mypka-platform-objects (dry-run, API server compiles + type-checks the CEL)" >> "$F"
  local rc=0; kubectl diff --server-side --field-manager=kustomize-controller --force-conflicts -f "$WORK/vap.yaml" >> "$F" 2>&1 || rc=$?
  # kubectl diff: 0 = no diff, 1 = diff, >1 = error
  if [ "$rc" -le 1 ]; then pass "VAP accepted by API server dry-run (diff rc=$rc)"; else fail "VAP dry-run error rc=$rc"; fi
  if grep -qi "warning" "$F"; then fail "API server warning on CEL (see above)"; fi

  echo "## 2. the new rules evaluated against every live ConfigMap in mypka and the tenant's Flux inventory" >> "$F"
  kubectl -n mypka get cm -o json >| "$WORK/cms.json"
  kubectl -n mypka get kustomization mypka-wires -o json >| "$WORK/ks.json"
  kubectl -n mypka get sa,ciliumnetworkpolicies -o json >| "$WORK/sacnp.json"
  python3 -I - "$WORK/cms.json" "$WORK/ks.json" "$WORK/sacnp.json" >> "$F" <<'PY'
import json, sys
cms = json.load(open(sys.argv[1]))["items"]
inv = [e["id"] for e in json.load(open(sys.argv[2]))["status"]["inventory"]["entries"]]
other = json.load(open(sys.argv[3]))["items"]
def platform(m): return (m.get("labels") or {}).get("vdhinfra.io/boundary") == "platform"
# Same logic as the CEL (the tenant identity only; other requesters are not matched at all)
deny_upd_del = [c["metadata"]["name"] for c in cms if platform(c["metadata"])]
deny_create = [c["metadata"]["name"] for c in cms if c["metadata"]["name"] == "teamregie-flows" or platform(c["metadata"])]
inv_cms = [i.split("_")[1] for i in inv if i.endswith("_ConfigMap")]
print("live configmaps in mypka:", len(cms))
for c in cms:
    m = c["metadata"]
    print("  %-40s platform=%s ownerRefs=%s" % (m["name"], platform(m), bool(m.get("ownerReferences"))))
print("tenant (mypka-wires, as mypka-tenant) ConfigMaps in inventory:", len(inv_cms), inv_cms)
print("WOULD DENY tenant UPDATE/DELETE on configmaps:", deny_upd_del or "none")
print("WOULD DENY tenant CREATE on configmaps (re-create of a live name):", deny_create or "none")
bad_inv = [n for n in inv_cms if n == "teamregie-flows"]
print("tenant inventory names colliding with teamregie-flows:", bad_inv or "none")
# unchanged branch: SA + CNP UPDATE/DELETE (same verdict as before the change)
print("platform-labelled SA/CNP (already protected before this change, unchanged):",
      sorted(o["kind"] + "/" + o["metadata"]["name"] for o in other if platform(o["metadata"])))
print("VERDICT_TENANT_IMPACT", "NONE" if not deny_upd_del and not bad_inv else "BLOCKS")
PY
  if grep -q "VERDICT_TENANT_IMPACT NONE" "$F"; then pass "no existing tenant ConfigMap is denied"; else fail "VAP would deny an existing tenant object"; fi

  echo "## 3. tenant create of a hash-suffixed generated CM (the normal cluster-wires change path), current VAP" >> "$F"
  expect_allowed "tenant create cm school-config-dryrun (unlabelled) allowed" \
    kubectl --as="$TENANT" -n mypka create cm school-config-dryrun-"$(date +%s)" --from-literal=k=v --dry-run=server -o name
  finish
}

t_p1() {
  F="$(ev p1-promtool)"
  local d="$WORK/p1"; mkdir -p "$d"
  yq '.spec' "$REPO/kubernetes/main/apps/observability/teamregie-flows/app/prometheusrule.yaml" > "$d/rules.yaml"
  cp "$REPO/hack/promtool-tests/teamregie-flows.test.yaml" "$d/"
  "$PROMTOOL" --version 2>&1 | head -1 >> "$F"
  ( cd "$d" && "$PROMTOOL" check rules --lint=all --lint-fatal rules.yaml ) >> "$F" 2>&1 && pass "check rules" || fail "check rules"
  ( cd "$d" && "$PROMTOOL" test rules teamregie-flows.test.yaml ) >> "$F" 2>&1 && pass "test rules (T1-T4)" || fail "test rules"
  # mutation control: without the job="" matcher the look-alike gets through, T3 must FAIL
  sed 's/,job="",instance=""}/,instance!="x"}/' "$d/teamregie-flows.test.yaml" > "$d/mut.test.yaml"
  if ( cd "$d" && "$PROMTOOL" test rules mut.test.yaml ) >> "$F" 2>&1; then fail "mutation control: T3 still passes without job/instance matchers"; else pass "mutation control: T3 fails without job/instance matchers"; fi
  finish
}

t_n4() {
  F="$(ev n4-writer-unit)"
  python3 -I -W error::ResourceWarning "$REPO/hack/teamregie-flows/test_teamregie_flows_writer.py" >> "$F" 2>&1 && pass "writer unit tests" || fail "writer unit tests"
  finish
}

t_canary() {
  F="$(ev canary)"
  local job="teamregie-flows-canary-$(date -u +%H%M%S)"
  echo "rv before: $(kubectl -n mypka get cm teamregie-flows -o jsonpath='{.metadata.resourceVersion}')" >> "$F"
  kubectl -n observability create job --from=cronjob/teamregie-flows-writer "$job" >> "$F" 2>&1
  if kubectl -n observability wait --for=condition=complete --timeout=120s "job/$job" >> "$F" 2>&1; then pass "canary job $job complete"; else fail "canary job $job not complete"; fi
  kubectl -n observability logs "job/$job" >> "$F" 2>&1 || true
  grep -q "teamregie-flows-writer: wrote [0-9]* series" "$F" && pass "P3 writer run logs wrote N series" || fail "P3 writer run did not write"
  echo "rv after: $(kubectl -n mypka get cm teamregie-flows -o jsonpath='{.metadata.resourceVersion}')" >> "$F"
  finish
}

t_p2() {
  F="$(ev p2-fresh-and-equal)"
  flows_json >| "$WORK/flows.json"
  kubectl -n mypka get cronjobs -o json >| "$WORK/cj.json"
  python3 -I - "$WORK/flows.json" "$WORK/cj.json" >> "$F" <<'PY'
import json, sys, time, datetime
doc = json.load(open(sys.argv[1])); cjs = json.load(open(sys.argv[2]))["items"]
age = time.time() - doc["generated_at"]
print("generated_at age s:", int(age), "OK" if 0 <= age <= 300 else "STALE")
got = {s["labels"]["cronjob"]: s["value"] for s in doc["series"] if s["name"] == "teamregie:cronjob_last_success_timestamp_seconds"}
bad = 0
for c in cjs:
    n = c["metadata"]["name"]; t = (c.get("status") or {}).get("lastSuccessfulTime")
    want = int(datetime.datetime.fromisoformat(t.replace("Z", "+00:00")).timestamp()) if t else None
    have = int(got[n]) if n in got else None
    # a success newer than the document is not a mismatch (it happened after the snapshot)
    ok = (want == have) or (want is not None and want > doc["generated_at"] - 120 and (have is None or have < want))
    bad += not ok
    print("  %-22s cronjob=%s flows=%s %s" % (n, want, have, "OK" if ok else "MISMATCH"))
extra = sorted(set(got) - {c["metadata"]["name"] for c in cjs})
print("names in flows but not a CronJob:", extra or "none")
print("P2", "PASS" if age <= 300 and age >= 0 and not bad and not extra else "FAIL")
PY
  grep -q "^P2 PASS" "$F" && pass "P2" || fail "P2"
  finish
}

t_n1() {
  F="$(ev n1-teamregie-sync-no-prom)"
  local pod; pod="$(kubectl -n mypka get pods -l app.kubernetes.io/name=teamregie -o jsonpath='{.items[0].metadata.name}')"
  local prom_ip; prom_ip="$(kubectl -n observability get pod prometheus-kube-prometheus-stack-0 -o jsonpath='{.status.podIP}')"
  kubectl -n mypka exec "pod/$pod" -c sync -- python3 -I -c "$PROBE_SRC
probe('prom-svc', 'prometheus-operated.observability.svc.cluster.local', 9090)
probe('prom-pod-ip', '$prom_ip', 9090)
probe('control-forgejo', 'forgejo-ssh.devtools.svc.cluster.local', 22)
" >> "$F" 2>&1 || true
  grep -q "^prom-svc DROP" "$F" && grep -q "^prom-pod-ip DROP" "$F" && pass "teamregie sync -> Prometheus dropped" || fail "teamregie sync reached Prometheus"
  grep -q "^control-forgejo OPEN" "$F" && pass "control forgejo-ssh :22 (pod :2222) open" || fail "control forgejo-ssh :22 not open"
  finish
}

t_n2() {
  F="$(ev n2-mypka-throwaway-no-prom)"
  local prom_ip; prom_ip="$(kubectl -n observability get pod prometheus-kube-prometheus-stack-0 -o jsonpath='{.status.podIP}')"
  run_probe_job mypka "teamregie-n2-probe-$(date -u +%H%M%S)" '{"app.kubernetes.io/name":"teamregie-n2-probe"}' "" "$PROBE_SRC
probe('prom-svc', 'prometheus-operated.observability.svc.cluster.local', 9090)
probe('prom-pod-ip', '$prom_ip', 9090)
import socket
try:
    socket.getaddrinfo('prometheus-operated.observability.svc.cluster.local', 9090); print('control-dns OPEN')
except Exception as e:
    print('control-dns DROP', type(e).__name__)
" >> "$F" 2>&1
  grep -q "^prom-svc DROP" "$F" && grep -q "^prom-pod-ip DROP" "$F" && pass "mypka throwaway -> Prometheus dropped (CCNP)" || fail "mypka throwaway reached Prometheus"
  grep -q "^control-dns OPEN" "$F" && pass "control: DNS works in the probe" || fail "control DNS failed: probe inconclusive"
  finish
}

t_n3() {
  F="$(ev n3-flows-content)"
  flows_json >| "$WORK/flows.json"
  python3 -I - "$WORK/flows.json" >> "$F" <<'PY'
import json, re, sys
raw = open(sys.argv[1]).read(); doc = json.loads(raw)
names = {
 "teamregie:cronjob_last_success_timestamp_seconds", "teamregie:cronjob_last_schedule_timestamp_seconds",
 "teamregie:cronjob_suspended", "teamregie:cronjob_last_failed_job_timestamp_seconds",
 "teamregie:wires_heartbeat_last_run_timestamp_seconds", "teamregie:wires_heartbeat_checked", "teamregie:wires_heartbeat_stale"}
seen = {s["name"] for s in doc["series"]}
print("series:", len(doc["series"]), "bytes:", len(raw), "names:", sorted(seen))
print("names outside the 7:", sorted(seen - names) or "none")
pats = [r"/Users", r"/home", r"instance", r"\bfile\b", r"\brole\b", r"exported_", r"172\.", r"vdh[a-z]*@",
        r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"]
hits = [p for p in pats if re.search(p, raw)]
print("forbidden pattern hits:", hits or "none")
print("N3", "PASS" if not (seen - names) and not hits and len(raw) <= 16384 and len(doc["series"]) <= 64 else "FAIL")
PY
  grep -q "^N3 PASS" "$F" && pass "N3" || fail "N3"
  finish
}

t_n5() {
  F="$(ev n5-vap-update-delete)"
  echo "boundary=platform CMs in mypka: $(kubectl -n mypka get cm -l vdhinfra.io/boundary=platform -o name | tr '\n' ' ')" >> "$F"
  expect_forbidden "tenant patch cm teamregie-flows Forbidden" \
    kubectl --as="$TENANT" -n mypka patch cm teamregie-flows --type merge -p '{"data":{"flows.json":"{}"}}' --dry-run=server
  expect_forbidden "tenant delete cm teamregie-flows Forbidden" \
    kubectl --as="$TENANT" -n mypka delete cm teamregie-flows --dry-run=server
  local ctl; ctl="$(kubectl -n mypka get cm -o json | python3 -I -c 'import json,sys; print([c["metadata"]["name"] for c in json.load(sys.stdin)["items"] if c["metadata"]["name"].startswith("school-config-")][0])')"
  expect_allowed "control: tenant update of unlabelled cm $ctl allowed" \
    kubectl --as="$TENANT" -n mypka annotate cm "$ctl" chg-2026-10-30-003/n5-control=dryrun --overwrite --dry-run=server -o name
  finish
}

t_n5b() {
  F="$(ev n5b-vap-create)"
  expect_forbidden "tenant create cm teamregie-flows Forbidden (name branch)" \
    kubectl --as="$TENANT" -n mypka create cm teamregie-flows --from-literal=flows.json={} --dry-run=server -o name
  # Argus P2: while the platform CM exists the answer must be the VAP message, not AlreadyExists
  local msg; msg="$(kubectl --as="$TENANT" -n mypka create cm teamregie-flows --from-literal=flows.json={} --dry-run=server -o name 2>&1 || true)"
  if grep -q "the tenant may not create ConfigMap teamregie-flows" <<<"$msg" && ! grep -qi "already exists" <<<"$msg"; then
    pass "P2 message is the VAP create message (not AlreadyExists)"; else fail "P2 message is not the VAP create message"; fi
  kubectl create cm n5b-probe --from-literal=k=v --dry-run=client -o json \
    | python3 -I -c 'import json,sys; d=json.load(sys.stdin); d["metadata"]["namespace"]="mypka"; d["metadata"]["labels"]={"vdhinfra.io/boundary":"platform"}; print(json.dumps(d))' >| "$WORK/n5b.json"
  expect_forbidden "tenant create cm n5b-probe labelled platform Forbidden (label branch)" \
    kubectl --as="$TENANT" create -f "$WORK/n5b.json" --dry-run=server -o name
  expect_allowed "control: tenant create cm n5b-control (unlabelled) allowed" \
    kubectl --as="$TENANT" -n mypka create cm n5b-control --from-literal=k=v --dry-run=server -o name
  finish
}

t_n6() {
  F="$(ev n6-writer-rbac)"
  can() { local want="$1"; shift; local got; got="$(kubectl auth can-i --as="$WRITER" "$@" 2>/dev/null || true)"
          echo "can-i $* -> $got (want $want)" >> "$F"; [ "$got" = "$want" ] || fail "can-i $*"; }
  for v in get patch update; do can yes "$v" configmaps/teamregie-flows -n mypka; done
  can no update configmaps/other -n mypka
  can no delete configmaps/teamregie-flows -n mypka
  can no create configmaps -n mypka
  can no list configmaps -n mypka
  can no watch configmaps -n mypka
  can no get secrets -n mypka
  can no list pods --all-namespaces
  for ns in observability default kube-system flux-system family-ai; do can no patch configmaps -n "$ns"; done
  can no create serviceaccounts/token -n observability
  grep -q "^FAIL" "$F" || pass "N6 writer RBAC exact"
  # C4: token wiring on the live CronJob
  kubectl -n observability get cronjob teamregie-flows-writer -o json | python3 -I -c '
import json,sys
s=json.load(sys.stdin)["spec"]["jobTemplate"]["spec"]["template"]["spec"]
vols={v["name"]:v for v in s["volumes"]}
tok=[x["serviceAccountToken"] for v in vols.values() if "projected" in v for x in v["projected"]["sources"] if "serviceAccountToken" in x]
ok = s.get("automountServiceAccountToken") is False and tok and tok[0].get("expirationSeconds")==600 and len(s["containers"])==1 and not s.get("initContainers")
print("C4 automount=%s token_exp=%s containers=%d" % (s.get("automountServiceAccountToken"), tok[0].get("expirationSeconds") if tok else None, len(s["containers"])))
print("C4", "PASS" if ok else "FAIL")' >> "$F"
  kubectl -n observability get sa teamregie-flows-writer -o jsonpath='SA automountServiceAccountToken={.automountServiceAccountToken}{"\n"}' >> "$F"
  grep -q "^C4 PASS" "$F" && pass "C4 projected token" || fail "C4 projected token"
  finish
}

t_c7() {
  F="$(ev c7-writer-cnp)"
  local prom_ip; prom_ip="$(kubectl -n observability get pod prometheus-kube-prometheus-stack-0 -o jsonpath='{.status.podIP}')"
  local api; api="$(kubectl -n default get svc kubernetes -o jsonpath='{.spec.clusterIP}')"
  run_probe_job observability "teamregie-c7-probe-$(date -u +%H%M%S)" '{"app.kubernetes.io/name":"teamregie-flows-writer"}' teamregie-flows-writer "$PROBE_SRC
probe('allow-prom-svc', 'prometheus-operated.observability.svc.cluster.local', 9090)
probe('allow-prom-pod-ip', '$prom_ip', 9090)
probe('allow-apiserver', '$api', 443)
probe('deny-alertmanager', 'alertmanager-operated.observability.svc.cluster.local', 9093)
probe('deny-prom-other-port', '$prom_ip', 8080)
probe('deny-internet', '1.1.1.1', 443)
probe('deny-lan-gw', '172.16.2.1', 443)
import socket
try:
    socket.getaddrinfo('grafana.observability.svc.cluster.local', 80); print('deny-dns-other-name OPEN')
except Exception as e:
    print('deny-dns-other-name DROP', type(e).__name__)
" >> "$F" 2>&1
  for a in allow-prom-svc allow-prom-pod-ip allow-apiserver; do grep -q "^$a OPEN" "$F" && pass "$a" || fail "$a"; done
  for d in deny-alertmanager deny-prom-other-port deny-internet deny-lan-gw deny-dns-other-name; do grep -q "^$d DROP" "$F" && pass "$d" || fail "$d"; done
  finish
}

t_p4() {
  F="$(ev p4-prune-set)"
  local got; got="$(kubectl -n mypka get cm,role,rolebinding -l kustomize.toolkit.fluxcd.io/name=mypka-teamregie-flows -o name | sort)"
  echo "$got" >> "$F"
  local want; want="$(printf '%s\n' configmap/teamregie-flows role.rbac.authorization.k8s.io/teamregie-flows-writer rolebinding.rbac.authorization.k8s.io/teamregie-flows-writer | sort)"
  [ "$got" = "$want" ] && pass "P4 prune set is exactly CM + Role + RoleBinding" || fail "P4 prune set differs"
  kubectl -n flux-system get kustomization mypka-teamregie-flows -o jsonpath='{range .status.inventory.entries[*]}{.id}{"\n"}{end}' >> "$F"
  [ "$(kubectl -n flux-system get kustomization mypka-teamregie-flows -o jsonpath='{.status.inventory.entries[*].id}' | wc -w | tr -d ' ')" = 3 ] \
    && pass "P4 Flux inventory has 3 entries" || fail "P4 Flux inventory not 3 entries"
  finish
}

case "${1:-}" in
  vap-dryrun) t_vap_dryrun ;;
  p1) t_p1 ;;
  n4) t_n4 ;;
  pre) t_vap_dryrun; t_p1; t_n4 ;;
  canary) t_canary ;;
  p4) t_p4 ;;
  p2) t_p2 ;; n1) t_n1 ;; n2) t_n2 ;; n3) t_n3 ;; n5) t_n5 ;; n5b) t_n5b ;; n6) t_n6 ;; c7) t_c7 ;;
  post) t_canary; t_p2; t_n3; t_n5; t_n5b; t_n6; t_n1; t_n2; t_c7; t_p4 ;;
  *) sed -n '2,25p' "$0"; exit 2 ;;
esac
echo "OVERALL $([ "$FAIL" = 0 ] && echo PASS || echo FAIL) (evidence: $EVD/*-$TS.txt)"
exit "$FAIL"
