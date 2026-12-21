#!/usr/bin/env bash
# Tests for the twin gates (Argus V1-V6, tsk-2026-12-19-109). No cluster contact: a fake kubectl runs the in-pod
# shell snippets against a temp dir. Run: bash hack/ha-twin/test-gates.sh   (bash 3.2 and 5 safe)
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
ORIG_HOME=$HOME
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
export HOME=$T/home FAKE_CFG=$T/cfg FAKE_LOG=$T/log; mkdir -p "$HOME/.ha-twin/pass" "$FAKE_CFG/packages" "$T/bin"
cat > "$T/bin/kubectl" <<'FK'
#!/usr/bin/env bash
echo "$*" >> "$FAKE_LOG"
[ "${FAKE_KUBECTL_FAIL:-0}" = 1 ] && exit 1
ns=; [ "$1" = -n ] && { ns=$2; shift 2; }
verb=$1; shift
if [ "$verb" = get ]; then
  [ "${FAKE_GET_FAIL:-0}" = 1 ] && exit 1
  case "$*" in
    *"deploy ha-twin"*) printf '%s' "${FAKE_TWIN_RUN:-}";;
    *"helmrelease ha-twin"*) printf '%s' "${FAKE_LASTDEPLOYED:-}";;
    *ha-twin-seed-state*"data.time"*) printf '%s' "${FAKE_CM_TIME:-}";;
    *ha-twin-seed-state*"data.loaded"*) printf '%s' "${FAKE_CM_LOADED:-}";;
  esac
  exit 0
fi
[ "$verb" = exec ] || exit 0
while [ "$1" != -- ]; do shift; done; shift
if [ "$1" = sh ] && [ "$2" = -c ]; then
  cfg=$FAKE_CFG; [ "$ns" = home-automation ] && [ -n "${FAKE_CFG_LIVE:-}" ] && cfg=$FAKE_CFG_LIVE
  script=${3//\/config/$cfg}; rel=$4
  if [ "$ns" = home-automation ] && [ "${FAKE_RACE:-0}" = 1 ] && [[ $script == *"cur=new"* ]]; then echo race >> "$FAKE_CFG/$rel"; fi
  shift 3
  # FAKE_TRUNC=N: the stream into the pod is cut after N bytes, like the real 196608-byte truncation
  if [ -n "${FAKE_TRUNC:-}" ] && [[ $script == *'.part'* ]]; then head -c "$FAKE_TRUNC" | sh -c "$script" "$@"; exit $?; fi
  exec sh -c "$script" "$@"
fi
if [ "$1" = python3 ] && [ "$2" = -m ]; then [ "$ns" = ha-twin ] && exit "${FAKE_TWIN_CC_RC:-0}"; exit "${FAKE_CC_RC:-0}"; fi
if [ "$1" = python3 ] && [ "$2" = -c ]; then cat >/dev/null; echo "${FAKE_CHECK_JSON:-$GOODJSON}"; exit 0; fi
exit 0
FK
chmod +x "$T/bin/kubectl"; export PATH=$T/bin:$PATH
export GOODJSON='{"state": "RUNNING", "location_name": "TWIN", "version": "x", "entities": 10, "unavailable_or_unknown": 1, "t4_automations_unavailable": [], "t4_nested_bare_condition": [], "t4_missing_refs": [], "t5_template_unavailable": [], "t5_template_errors": 0, "t6": []}'
pass=0; failn=0
ok() { if [ "$2" = 0 ]; then pass=$((pass+1)); echo "ok   $1"; else failn=$((failn+1)); echo "FAIL $1"; fi; }
sha() { sha256sum "$1" | cut -d' ' -f1; }
stamp() { # rel file base [age_s]
  python3 - "$1" "$2" "$3" "${4:-0}" <<'PY'
import hashlib, json, os, sys, time
rel, f, base, age = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
h = hashlib.sha256(open(f, "rb").read()).hexdigest()
json.dump({"rel": rel, "new_sha": h, "base_live_sha": base, "time": time.time() - age}, open(os.path.expanduser("~/.ha-twin/pass/%s.json" % h), "w"))
PY
}
seed() { python3 -c 'import json,os,sys,time;json.dump({"time":time.time()-int(sys.argv[1])},open(os.path.expanduser("~/.ha-twin/seed.json"),"w"))' "$1"; }
reset() { : > "$FAKE_LOG"; rm -f "$HOME"/.ha-twin/pass/* "$HOME/.ha-twin/seed.json"; rm -rf "$FAKE_CFG"; mkdir -p "$FAKE_CFG/packages"; unset FAKE_TRUNC FAKE_RACE FAKE_KUBECTL_FAIL FAKE_CC_RC FAKE_TWIN_CC_RC FAKE_CHECK_JSON FAKE_CM_TIME FAKE_CM_LOADED FAKE_GET_FAIL FAKE_CFG_LIVE FAKE_TWIN_RUN FAKE_LASTDEPLOYED; }
rc() { "$@" >"$T/out" 2>&1; echo $?; }

# --- V3 path allowlist
. "$HERE/gate-lib.sh"
for p in automations.yaml scripts.yaml packages/a.yaml packages/x/y_z.yaml blueprints/automation/a/b.yaml; do rel_ok "$p"; ok "allow $p" $?; done
for p in ./secrets.yaml secrets.yaml .storage/./auth .storage/auth .storage/core.config ../x.yaml /etc/passwd a//b.yaml packages/../secrets.yaml packages/.hidden.yaml .secrets.yaml '' automations.yaml/ packages/a.txt 'packages/a b.yaml'; do rel_ok "$p"; [ $? -ne 0 ]; ok "refuse '$p'" $?; done

# --- V2 live-gate
printf 'a: 1\n' > "$T/new.yaml"; printf 'old\n' > "$FAKE_CFG/automations.yaml"; OLD=$(sha "$FAKE_CFG/automations.yaml")
reset; printf 'old\n' > "$FAKE_CFG/automations.yaml"
[ "$(rc bash "$HERE/live-gate.sh" automations.yaml "$T/new.yaml")" = 1 ]; ok "gate closed without stamp" $?
seed 100; stamp automations.yaml "$T/new.yaml" "$OLD"
[ "$(rc bash "$HERE/live-gate.sh" automations.yaml "$T/new.yaml")" = 0 ]; ok "gate open: fresh stamp, fresh seed, same live hash" $?
FAKE_KUBECTL_FAIL=1 rc bash "$HERE/live-gate.sh" automations.yaml "$T/new.yaml" >"$T/r"; [ "$(FAKE_KUBECTL_FAIL=1 rc bash "$HERE/live-gate.sh" automations.yaml "$T/new.yaml")" = 1 ]; ok "gate closed: live unreachable (empty hash)" $?
stamp automations.yaml "$T/new.yaml" ""; [ "$(rc bash "$HERE/live-gate.sh" automations.yaml "$T/new.yaml")" = 1 ]; ok "gate closed: empty stamp base" $?
stamp automations.yaml "$T/new.yaml" "$OLD"; printf 'changed\n' > "$FAKE_CFG/automations.yaml"
[ "$(rc bash "$HERE/live-gate.sh" automations.yaml "$T/new.yaml")" = 1 ]; ok "gate closed: live hash changed" $?
printf 'old\n' > "$FAKE_CFG/automations.yaml"; stamp automations.yaml "$T/new.yaml" "$OLD" 90000
[ "$(rc bash "$HERE/live-gate.sh" automations.yaml "$T/new.yaml")" = 1 ]; ok "gate closed: stamp older than 24h" $?
stamp automations.yaml "$T/new.yaml" "$OLD"; seed 90000
[ "$(rc bash "$HERE/live-gate.sh" automations.yaml "$T/new.yaml")" = 1 ]; ok "gate closed: seed older than 24h (V5)" $?
rm -f "$HOME/.ha-twin/seed.json"; [ "$(rc bash "$HERE/live-gate.sh" automations.yaml "$T/new.yaml")" = 1 ]; ok "gate closed: seed age unknown (V5)" $?
seed 10; stamp scripts.yaml "$T/new.yaml" "$OLD"; [ "$(rc bash "$HERE/live-gate.sh" automations.yaml "$T/new.yaml")" = 1 ]; ok "gate closed: stamp for another path" $?
stamp packages/n.yaml "$T/new.yaml" new; [ "$(rc bash "$HERE/live-gate.sh" packages/n.yaml "$T/new.yaml")" = 0 ]; ok "gate open: base 'new' and file still absent" $?
printf 'x\n' > "$FAKE_CFG/packages/n.yaml"; [ "$(rc bash "$HERE/live-gate.sh" packages/n.yaml "$T/new.yaml")" = 1 ]; ok "gate closed: base 'new' but file now exists" $?

# --- V4 live-apply
reset; seed 10; printf 'old\n' > "$FAKE_CFG/automations.yaml"; stamp automations.yaml "$T/new.yaml" "$OLD"
[ "$(rc env -u HA_TARGET bash "$HERE/live-apply.sh" automations.yaml "$T/new.yaml")" = 2 ]; ok "apply refused without HA_TARGET" $?
[ ! -s "$FAKE_LOG" ]; ok "apply without HA_TARGET made no kubectl call" $?
[ "$(rc env HA_TARGET=twin bash "$HERE/live-apply.sh" automations.yaml "$T/new.yaml")" = 2 ]; ok "apply refused with HA_TARGET=twin" $?
[ "$(rc env HA_TARGET=live bash "$HERE/live-apply.sh" ./secrets.yaml "$T/new.yaml")" = 2 ]; ok "apply refused on a non-allowlisted path" $?
rm -f "$HOME"/.ha-twin/pass/*; : > "$FAKE_LOG"
[ "$(rc env HA_TARGET=live bash "$HERE/live-apply.sh" automations.yaml "$T/new.yaml")" = 1 ]; ok "apply refused: gate closed (no stamp)" $?
! grep -q "twin-new" "$FAKE_LOG"; ok "gate closed: nothing staged or written in live" $?
stamp automations.yaml "$T/new.yaml" "$OLD"; : > "$FAKE_LOG"
[ "$(rc env HA_TARGET=live bash "$HERE/live-apply.sh" automations.yaml "$T/new.yaml")" = 0 ]; ok "apply succeeds when the gate is open" $?
[ "$(sha "$FAKE_CFG/automations.yaml")" = "$(sha "$T/new.yaml")" ]; ok "live file now equals the tested file" $?
ls "$FAKE_CFG"/automations.yaml.pre-twin-* >/dev/null 2>&1; ok "snapshot kept" $?
! grep -E "rollout|restart|exec.*ha-twin|scale|-n ha-twin (delete|patch|apply)" "$FAKE_LOG" >/dev/null; ok "apply never restarts or touches the twin (reading the seed ConfigMap is allowed)" $?
# race: live changes between the gate and the swap
printf 'old\n' > "$FAKE_CFG/automations.yaml"; rm -f "$FAKE_CFG"/*.pre-twin-*; stamp automations.yaml "$T/new.yaml" "$OLD"
[ "$(FAKE_RACE=1 rc env HA_TARGET=live bash "$HERE/live-apply.sh" automations.yaml "$T/new.yaml")" = 1 ]; ok "race: hash re-check in the swap exec refuses" $?
grep -q race "$FAKE_CFG/automations.yaml" && ! grep -q "a: 1" "$FAKE_CFG/automations.yaml"; ok "race: live file kept as it was" $?
ls "$FAKE_CFG"/automations.yaml.twin-new >/dev/null 2>&1 && r=1 || r=0; ok "race: staged file removed" $r
# live check_config fails -> rollback
printf 'old\n' > "$FAKE_CFG/automations.yaml"; stamp automations.yaml "$T/new.yaml" "$OLD"
[ "$(FAKE_CC_RC=1 rc env HA_TARGET=live bash "$HERE/live-apply.sh" automations.yaml "$T/new.yaml")" = 1 ]; ok "live check_config fail: exit 1" $?
[ "$(cat "$FAKE_CFG/automations.yaml")" = old ]; ok "live check_config fail: rolled back to the old file" $?
# new file path
stamp packages/n.yaml "$T/new.yaml" new; rm -f "$FAKE_CFG/packages/n.yaml"
[ "$(rc env HA_TARGET=live bash "$HERE/live-apply.sh" packages/n.yaml "$T/new.yaml")" = 0 ] && [ -f "$FAKE_CFG/packages/n.yaml" ]; ok "apply of a new file" $?
rm -f "$FAKE_CFG/packages/n.yaml"; stamp packages/n.yaml "$T/new.yaml" new
[ "$(FAKE_CC_RC=1 rc env HA_TARGET=live bash "$HERE/live-apply.sh" packages/n.yaml "$T/new.yaml")" = 1 ] && [ ! -e "$FAKE_CFG/packages/n.yaml" ]; ok "failed new file is removed again" $?

# snapshot failure must not swap (cp fails: make the snapshot target a directory)
reset; seed 10; printf 'old\n' > "$FAKE_CFG/automations.yaml"; stamp automations.yaml "$T/new.yaml" "$OLD"
mkdir -p "$FAKE_CFG"/dummy; sed -i.bak 's/x/x/' /dev/null 2>/dev/null
cp "$HERE/live-apply.sh" "$T/la.sh"; sed -i.bak 's/cp -p "\$rel" /cp -p "\$rel.nonexistent" /' "$T/la.sh"; cp "$HERE/gate-lib.sh" "$HERE/live-gate.sh" "$T/"
[ "$(rc env HA_TARGET=live bash "$T/la.sh" automations.yaml "$T/new.yaml")" = 1 ] && [ "$(cat "$FAKE_CFG/automations.yaml")" = old ]; ok "snapshot failure: not swapped, live untouched" $?


# --- tsk-2026-12-21-911 copy step: hash check in the pod, gzip for big files
python3 -c 'import sys
for i in range(6000): sys.stdout.write("- id: auto_%05d\n  alias: test automation number %d with some padding text here\n" % (i, i*7919))' > "$T/big.yaml"
[ "$(wc -c < "$T/big.yaml")" -gt 300000 ]; ok "copy test file is 300 KB or more" $?
reset; kube_put home-automation home-assistant packages/big.yaml twin-new "$T/big.yaml"; r=$?
[ $r = 0 ] && [ "$(sha "$FAKE_CFG/packages/big.yaml.twin-new")" = "$(sha "$T/big.yaml")" ] && [ ! -e "$FAKE_CFG/packages/big.yaml.part" ]; ok "kube_put: 300 KB arrives intact, no .part left" $?
grep -q ' gz twin-new' "$FAKE_LOG"; ok "kube_put: a 300 KB file travels as a gzip stream" $?
reset; kube_put home-automation home-assistant packages/s.yaml twin-new "$T/new.yaml"; r=$?
[ $r = 0 ] && grep -q ' raw twin-new' "$FAKE_LOG" && [ "$(cat "$FAKE_CFG/packages/s.yaml.twin-new")" = "a: 1" ]; ok "kube_put: a small file goes raw" $?
reset; FAKE_TRUNC=1000 kube_put home-automation home-assistant packages/big.yaml twin-new "$T/big.yaml" 2>"$T/err"; r=$?
[ $r -ne 0 ] && [ ! -e "$FAKE_CFG/packages/big.yaml.twin-new" ] && [ ! -e "$FAKE_CFG/packages/big.yaml.part" ] && grep -q "HASH MISMATCH" "$T/err"; ok "kube_put: a truncated 300 KB stream fails and puts nothing in place" $?
reset; FAKE_TRUNC=3 kube_put home-automation home-assistant packages/s.yaml twin-new "$T/big.yaml" 2>/dev/null; [ $? -ne 0 ] && [ ! -e "$FAKE_CFG/packages/s.yaml.twin-new" ]; ok "kube_put: a truncated raw stream also fails" $?
cp "$T/big.yaml" "$T/big2.yaml"; echo "# x" >> "$T/big2.yaml"
reset; seed 10; printf 'old\n' > "$FAKE_CFG/automations.yaml"; OLD=$(sha "$FAKE_CFG/automations.yaml"); stamp automations.yaml "$T/big2.yaml" "$OLD"
[ "$(FAKE_TRUNC=1000 rc env HA_TARGET=live bash "$HERE/live-apply.sh" automations.yaml "$T/big2.yaml")" = 1 ] && [ "$(cat "$FAKE_CFG/automations.yaml")" = old ] && [ ! -e "$FAKE_CFG/automations.yaml.twin-new" ] && ! ls "$FAKE_CFG"/automations.yaml.pre-twin-* >/dev/null 2>&1; ok "live-apply: truncating copy fails, live file not replaced, no leftovers" $?
reset; seed 10; printf 'old\n' > "$FAKE_CFG/automations.yaml"; stamp automations.yaml "$T/big2.yaml" "$OLD"
[ "$(rc env HA_TARGET=live bash "$HERE/live-apply.sh" automations.yaml "$T/big2.yaml")" = 0 ] && [ "$(sha "$FAKE_CFG/automations.yaml")" = "$(sha "$T/big2.yaml")" ] && ls "$FAKE_CFG"/automations.yaml.pre-twin-* >/dev/null 2>&1; ok "live-apply: a 300 KB file is applied intact with a rollback snapshot" $?
reset; seed 10; printf 'old\n' > "$FAKE_CFG/automations.yaml"; stamp automations.yaml "$T/big2.yaml" "$OLD"
[ "$(FAKE_CC_RC=1 rc env HA_TARGET=live bash "$HERE/live-apply.sh" automations.yaml "$T/big2.yaml")" = 1 ] && [ "$(cat "$FAKE_CFG/automations.yaml")" = old ]; ok "live-apply: rollback after a failed check_config still restores a 300 KB apply" $?

# --- V3 twin-check: exit code and stdin password
reset; printf 'TWIN_USER=tu\nTWIN_PASS=s3cretpw-test\n' > "$HOME/.ha-twin/admin.env"
printf '{"state": "RUNNING", "entities": 10, "unavailable_or_unknown": 1}\n' > "$HOME/.ha-twin/baseline.json"
[ "$(rc bash "$HERE/twin-check.sh")" = 0 ]; ok "twin-check passes when check_config exits 0" $?
[ "$(FAKE_TWIN_CC_RC=1 rc bash "$HERE/twin-check.sh")" = 1 ]; ok "twin-check fails on check_config exit code 1 (clean text)" $?
! grep -q "s3cretpw-test" "$FAKE_LOG"; ok "password is in no kubectl argument" $?

# --- V1 policy and V5/V6 wiring
CNP=$HERE/../../kubernetes/main/apps/ha-twin/network-policies/app/ha-twin.yaml
if [ -f "$CNP" ]; then ! grep -v '^#' "$CNP" | grep -qi minio; ok "ha-twin CNP has no MinIO rule" $?; fi
grep -q seed.json "$HERE/seed-load.sh"; ok "seed-load.sh records the seed age" $?

# --- seed age from the cluster (reseed CronJob writes ConfigMap ha-twin-seed-state)
reset; . "$HERE/gate-lib.sh"
now=$(date +%s)
seed_fresh; [ $? -ne 0 ]; ok "seed unknown (no file, no ConfigMap): not fresh" $?
FAKE_CM_TIME=$((now-3600)) seed_fresh; ok "seed fresh from the cluster ConfigMap alone" $?
FAKE_CM_TIME=$((now-90000)) seed_fresh; [ $? -ne 0 ]; ok "ConfigMap seed older than 24h: not fresh" $?
FAKE_CM_TIME=notanumber seed_fresh; [ $? -ne 0 ]; ok "garbage in the ConfigMap: not fresh" $?
seed 90000; FAKE_CM_TIME=$((now-60)) seed_fresh; ok "stale local file, fresh ConfigMap (nightly reseed): fresh" $?
seed 60; FAKE_CM_TIME=$((now-200000)) seed_fresh; ok "fresh local file, stale ConfigMap (manual reseed): fresh" $?
FAKE_GET_FAIL=1 seed_fresh; ok "kubectl get failing does not hide a fresh local seed" $?
rm -f "$HOME/.ha-twin/seed.json"; FAKE_GET_FAIL=1 seed_fresh; [ $? -ne 0 ]; ok "kubectl get failing and no local seed: not fresh" $?
[ "$(seed_id)" = none ]; ok "seed_id unknown is 'none'" $?
[ "$(FAKE_CM_LOADED=1000 seed_id)" = 1000 ]; ok "seed_id from the ConfigMap" $?
printf '{"time": 1, "loaded": 2000}' > "$HOME/.ha-twin/seed.json"; [ "$(FAKE_CM_LOADED=1000 seed_id)" = 2000 ]; ok "seed_id: the newest load wins" $?

# --- V3 twin-check T4 to T7 (verdict made by twin-eval.py) and the baseline per seed generation
reset; printf 'TWIN_USER=tu\nTWIN_PASS=s3cretpw-test\n' > "$HOME/.ha-twin/admin.env"
printf '%s\n' "$GOODJSON" > "$HOME/.ha-twin/baseline.json"
jset() { python3 -c 'import json,sys;d=json.loads(sys.argv[1]);d[sys.argv[2]]=json.loads(sys.argv[3]);print(json.dumps(d))' "$GOODJSON" "$1" "$2"; }
[ "$(rc bash "$HERE/twin-check.sh")" = 0 ]; ok "twin-check passes with a clean T4 to T6 result" $?
grep -q "SKIP T7" "$T/out"; ok "T7 is reported as SKIP, never as pass" $?
FAKE_CHECK_JSON=$(jset t4_nested_bare_condition '["automations.yaml:x:action/0/then/0"]'); export FAKE_CHECK_JSON
[ "$(rc bash "$HERE/twin-check.sh")" = 1 ]; ok "T4b: a new nested bare condition closes the twin gate" $?
grep -q "FAIL T4b" "$T/out"; ok "T4b failure is named" $?
FAKE_CHECK_JSON=$(jset t6 '[{"id":"s","ok":false,"why":"reached action/1"}]')
[ "$(rc bash "$HERE/twin-check.sh")" = 1 ] && grep -q "FAIL T6" "$T/out"; ok "T6: a failed scenario closes the twin gate" $?
FAKE_CHECK_JSON=$(jset t4_automations_unavailable '["automation.x"]')
[ "$(rc bash "$HERE/twin-check.sh")" = 1 ] && grep -q "FAIL T4a" "$T/out"; ok "T4a: a new unavailable automation closes the gate" $?
FAKE_CHECK_JSON=$(jset t5_template_errors 4)
[ "$(rc bash "$HERE/twin-check.sh")" = 1 ] && grep -q "FAIL T5b" "$T/out"; ok "T5b: new TemplateError lines close the gate" $?
FAKE_CHECK_JSON='{"state": "RUNNING", "location_name": "TWIN", "version": "x", "entities": 10, "unavailable_or_unknown": 1}'
[ "$(rc bash "$HERE/twin-check.sh")" = 1 ]; ok "a result without T4 to T6 fields (old twin-check.py) fails closed" $?
unset FAKE_CHECK_JSON
# the nested-condition gate keeps live closed: a failed twin-apply stamps nothing
reset; seed 10; printf 'TWIN_USER=tu\nTWIN_PASS=s3cretpw-test\n' > "$HOME/.ha-twin/admin.env"; printf 'old\n' > "$FAKE_CFG/automations.yaml"
printf '%s\n' "$GOODJSON" > "$HOME/.ha-twin/baseline.json"
python3 -c 'import json,os;p=os.path.expanduser("~/.ha-twin/baseline.json");d=json.load(open(p));d["seed_loaded"]="none";json.dump(d,open(p,"w"))'
FAKE_CHECK_JSON=$(jset t4_nested_bare_condition '["a:b:action/0/then/0"]'); export FAKE_CHECK_JSON
printf 'new\n' > "$T/n2.yaml"; sed -i.bak 's/sleep 10/sleep 0/' /dev/null 2>/dev/null
cp "$HERE/twin-apply.sh" "$T/ta.sh"; sed -i.bak 's/sleep 10/sleep 0/' "$T/ta.sh"; cp "$HERE/gate-lib.sh" "$HERE/twin-check.sh" "$HERE/twin-eval.py" "$HERE/twin-check.py" "$HERE/live-gate.sh" "$T/"; mkdir -p "$T/scenarios"
[ "$(rc bash "$T/ta.sh" automations.yaml "$T/n2.yaml")" = 1 ]; ok "twin-apply: twin FAIL exits 1" $?
ls "$HOME/.ha-twin/pass/"* >/dev/null 2>&1 && r=1 || r=0; ok "twin-apply: no pass stamp after a T4b failure" $r
[ "$(rc bash "$HERE/live-gate.sh" automations.yaml "$T/n2.yaml")" = 1 ] && grep -q "GATE CLOSED" "$T/out"; ok "live gate stays CLOSED for the failed change" $?
unset FAKE_CHECK_JSON
# baseline per seed generation
reset; seed 10; printf 'TWIN_USER=tu\nTWIN_PASS=s3cretpw-test\n' > "$HOME/.ha-twin/admin.env"
rm -f "$HOME/.ha-twin/baseline.json"
[ "$(FAKE_CM_LOADED=5000 rc bash "$HERE/twin-check.sh" --baseline-only)" = 0 ] && [ -f "$HOME/.ha-twin/baseline.json" ]; ok "baseline-only: no baseline yet, taken on the clean twin" $?
python3 -c 'import json,os;print(json.load(open(os.path.expanduser("~/.ha-twin/baseline.json")))["seed_loaded"])' > "$T/sl"; [ "$(cat "$T/sl")" = 5000 ]; ok "baseline records the seed generation" $?
: > "$FAKE_LOG"; FAKE_CM_LOADED=5000 rc bash "$HERE/twin-check.sh" --baseline-only >/dev/null; ! grep -q "check_config" "$FAKE_LOG"; ok "baseline-only: same generation is a no-op (no check run)" $?
: > "$FAKE_LOG"; FAKE_CM_LOADED=6000 rc bash "$HERE/twin-check.sh" --baseline-only >/dev/null; grep -q "check_config" "$FAKE_LOG"; ok "baseline-only: a new seed generation retakes the baseline" $?
python3 -c 'import json,os;print(json.load(open(os.path.expanduser("~/.ha-twin/baseline.json")))["seed_loaded"])' > "$T/sl"; [ "$(cat "$T/sl")" = 6000 ]; ok "baseline now holds the new generation" $?
FAKE_TWIN_CC_RC=1 FAKE_CM_LOADED=7000 rc bash "$HERE/twin-check.sh" --baseline-only >/dev/null; [ $? -ne 0 ] || [ "$(FAKE_TWIN_CC_RC=1 FAKE_CM_LOADED=7000 rc bash "$HERE/twin-check.sh" --baseline-only)" = 1 ]; ok "baseline-only on an unhealthy twin fails (twin-apply then applies nothing)" $?

# --- step 7 promote.sh (no cluster: fake kubectl; a throw-away git repo)
OLDP="2026.12.2@sha256:$(printf 'a%.0s' $(seq 1 64))"; NEWP="2026.12.3@sha256:$(printf 'b%.0s' $(seq 1 64))"
LIVE_F=kubernetes/main/apps/home-automation/home-assistant/app/helmrelease.yaml; TWIN_F=kubernetes/main/apps/ha-twin/ha-twin/app/helmrelease.yaml
mkrepo() { # live_pin twin_pin branch
  rm -rf "$T/repo"; mkdir -p "$T/repo/$(dirname $LIVE_F)" "$T/repo/$(dirname $TWIN_F)"
  for p in "$LIVE_F:$1" "$TWIN_F:$2"; do printf 'spec:\n  containers:\n    app:\n      image:\n        repository: ghcr.io/home-operations/home-assistant\n        tag: %s\n      env:\n        TZ: x\n' "${p#*:}" > "$T/repo/${p%%:*}"; done
  git -C "$T/repo" init -q -b "${3:-promo}"; git -C "$T/repo" add -A; git -C "$T/repo" -c user.email=t@t -c user.name=t commit -qm init; }
printf '#!/bin/sh\nexit ${FAKE_TWINCHECK_RC:-0}\n' > "$T/twincheck.sh"
export PROMOTE_REPO=$T/repo TWIN_CHECK=$T/twincheck.sh
HOURS_AGO() { python3 -c 'import datetime,sys;print((datetime.datetime.now(datetime.timezone.utc)-datetime.timedelta(hours=float(sys.argv[1]))).strftime("%Y-%m-%dT%H:%M:%SZ"))' "$1"; }
runp() { : > "$FAKE_LOG"; rc bash "$HERE/promote.sh" "$@"; }
ready() { export FAKE_TWIN_RUN="ghcr.io/home-operations/home-assistant:$NEWP|1|1|1|3|3" FAKE_LASTDEPLOYED=$(HOURS_AGO 30); }
LIVE_SHA=; lsha() { sha "$T/repo/$LIVE_F"; }
reset; mkrepo "$OLDP" "$OLDP"; ready; L0=$(lsha)
[ "$(runp)" = 0 ] && grep -q "nothing to promote" "$T/out" && [ "$(lsha)" = "$L0" ]; ok "promote: live and twin on the same pin, nothing to do" $?
reset; mkrepo "$OLDP" "$NEWP"; ready; L0=$(lsha); T0=$(sha "$T/repo/$TWIN_F")
FAKE_TWIN_RUN="ghcr.io/home-operations/home-assistant:$OLDP|1|1|1|3|3" ; [ "$(runp)" = 1 ] && grep -q "does not run" "$T/out" && [ "$(lsha)" = "$L0" ]; ok "promote refused: the twin still runs the old image" $?
export FAKE_TWIN_RUN="ghcr.io/home-operations/home-assistant:$NEWP|0|1|1|3|3"; [ "$(runp)" = 1 ] && [ "$(lsha)" = "$L0" ]; ok "promote refused: twin pod not ready" $?
ready; export FAKE_LASTDEPLOYED=$(HOURS_AGO 1); [ "$(runp)" = 1 ] && grep -q "soak" "$T/out" && [ "$(lsha)" = "$L0" ]; ok "promote refused: soak not over (1h of 24h)" $?
ready; export FAKE_LASTDEPLOYED=; [ "$(runp)" = 1 ] && grep -q "unknown" "$T/out"; ok "promote refused: twin deploy time unknown" $?
ready; [ "$(PROMOTE_SOAK_HOURS=48 runp)" = 1 ]; ok "promote: soak hours are configurable (30h < 48h)" $?
ready; [ "$(FAKE_TWINCHECK_RC=1 runp)" = 1 ] && grep -q "twin-check fails" "$T/out" && [ "$(lsha)" = "$L0" ]; ok "promote refused: twin-check fails" $?
ready; [ "$(FAKE_GET_FAIL=1 runp)" = 1 ] && [ "$(lsha)" = "$L0" ]; ok "promote refused: twin unreadable (unknown is not ready)" $?
ready; [ "$(runp --check-only)" = 0 ] && [ "$(lsha)" = "$L0" ]; ok "promote --check-only: gates pass, live file untouched" $?
mkdir -p "$T/cfgtwin/.storage" "$T/cfglive/.storage"; printf '{"version": 2, "minor_version": 1}' > "$T/cfgtwin/.storage/core.config_entries"; printf '{"version": 1, "minor_version": 1}' > "$T/cfglive/.storage/core.config_entries"
printf '{"version": 1, "minor_version": 1}' > "$T/cfgtwin/.storage/lovelace"; printf '{"version": 1, "minor_version": 1}' > "$T/cfglive/.storage/lovelace"
ready; export FAKE_CFG=$T/cfgtwin FAKE_CFG_LIVE=$T/cfglive; [ "$(runp --check-only)" = 0 ] && grep -q "moved on the twin versus live: 1 file" "$T/out" && grep -q "core.config_entries" "$T/out"; ok "promote shows the .storage versions that moved (rollback route)" $?
export FAKE_CFG=$T/cfg; mkdir -p "$FAKE_CFG"
ready; [ "$(runp)" = 0 ]; ok "promote: all gates pass" $?
[ "$(grep -c "tag: $NEWP" "$T/repo/$LIVE_F")" = 1 ] && ! grep -q "$OLDP" "$T/repo/$LIVE_F"; ok "promote: live pin is exactly the twin pin (tag and digest)" $?
[ "$(diff "$T/repo/$LIVE_F" <(git -C "$T/repo" show HEAD:$LIVE_F) | grep -c '^>')" = 1 ]; ok "promote: exactly one line of the live file changed" $?
[ "$(sha "$T/repo/$TWIN_F")" = "$T0" ]; ok "promote: the twin file is untouched" $?
! grep -E "(^| )(apply|patch|scale|delete|rollout|annotate|create|replace|edit|label|set|restart)( |$)" "$FAKE_LOG"; ok "promote never applies or writes to a cluster (kubectl log: get and exec only)" $?
! grep -E "exec.*(rollout|restart|rm |cp |mv |> )" "$FAKE_LOG"; ok "promote: the live exec is read-only" $?
[ "$(git -C "$T/repo" rev-list --count HEAD)" = 1 ]; ok "promote without --commit makes no commit" $?
git -C "$T/repo" checkout -q -- .; git -C "$T/repo" checkout -q -b main 2>/dev/null; ready; [ "$(runp --commit)" = 1 ] && grep -q "refused" "$T/out" && [ "$(lsha)" = "$L0" ]; ok "promote --commit on main is refused" $?
git -C "$T/repo" checkout -q -b promo-ha; ready; [ "$(runp --commit)" = 0 ] && [ "$(git -C "$T/repo" rev-list --count HEAD)" = 2 ]; ok "promote --commit on a branch commits once" $?
git -C "$T/repo" log -1 --format=%s | grep -q "promote 2026.12.3 from the twin"; ok "promote commit message names the version" $?
git -C "$T/repo" remote | grep -q . && r=1 || r=0; ok "promote never adds a remote or pushes" $r
mkrepo "$OLDP" "$NEWP" promo; printf '# local edit\n' >> "$T/repo/$LIVE_F"; ready; [ "$(runp --commit)" = 1 ] && grep -q "local changes" "$T/out"; ok "promote --commit refuses a live file with local changes" $?
mkrepo "$NEWP" "$OLDP"; ready; [ "$(runp)" = 1 ] && grep -q "not newer" "$T/out"; ok "promote refused: a downgrade" $?
mkrepo "$OLDP" "2026.12.3"; ready; [ "$(runp)" = 1 ] && grep -q "exactly one pinned" "$T/out"; ok "promote refused: twin pin without a digest" $?
mkrepo "$OLDP" "$NEWP"; printf '        tag: %s\n' "$NEWP" >> "$T/repo/$LIVE_F"; ready; [ "$(runp)" = 1 ] && grep -q "exactly one pinned" "$T/out"; ok "promote refused: live file with two tag lines" $?
unset PROMOTE_REPO TWIN_CHECK

# --- (a) reseed manifests: static policy checks (no cluster, grep only; kubeconform and flux-local run in just validate)
RS=$HERE/../../kubernetes/main/apps/ha-twin/reseed/app; RC_=$HERE/../../kubernetes/main/apps/ha-twin/network-policies/app/ha-twin-reseed.yaml
nc() { grep -v '^[[:space:]]*#' "$@"; }
if [ -d "$RS" ]; then
  ! nc "$RS/cronjob.yaml" "$RS/rbac.yaml" "$RS/seed-state.yaml" "$RS"/*.sh "$RC_" | grep -q "home-automation"; ok "reseed: pod, RBAC, scripts and CNP never reference home-automation (the lag alert only reads metrics)" $?
  ! nc "$RS/rbac.yaml" | grep -E "secrets|ClusterRole|\\*|escalate|bind|impersonate|create|delete|update" >/dev/null; ok "reseed RBAC: no secrets, no ClusterRole, no wildcard, no create/delete/update" $?
  [ "$(nc "$RS/rbac.yaml" | grep -c '^kind: Role$')" = 1 ] && [ "$(nc "$RS/rbac.yaml" | grep -c 'resourceNames: \[ha-twin')" -ge 3 ]; ok "reseed RBAC: one namespaced Role, writes limited by resourceNames" $?
  nc "$RS/cronjob.yaml" | grep -q "runAsNonRoot: true" && nc "$RS/cronjob.yaml" | grep -q "seccompProfile: {type: RuntimeDefault}"; ok "reseed pod: PSA restricted fields (runAsNonRoot, seccomp)" $?
  [ "$(nc "$RS/cronjob.yaml" | grep -c 'image:')" = 4 ] && [ "$(nc "$RS/cronjob.yaml" | grep 'image:' | grep -c '@sha256:[0-9a-f]\{64\}')" = 4 ]; ok "reseed pod: all four images pinned by digest" $?
  nc "$RS/cronjob.yaml" | grep -q "allowPrivilegeEscalation: false" && nc "$RS/cronjob.yaml" | grep -q 'drop: \["ALL"\]' && nc "$RS/cronjob.yaml" | grep -q "readOnlyRootFilesystem: true"; ok "reseed pod: no escalation, caps dropped, read-only root" $?
  ! nc "$RS/cronjob.yaml" | grep -qE "hostNetwork|privileged: true|hostPath"; ok "reseed pod: no hostNetwork, no privileged, no hostPath" $?
  nc "$RS/cronjob.yaml" | grep -q "automountServiceAccountToken: false" && nc "$RS/cronjob.yaml" | grep -q "serviceAccountName: ha-twin-reseed"; ok "reseed pod: own ServiceAccount, pod automount off (token only via the projected volume)" $?
  nc "$RS/cronjob.yaml" | grep -q 'app.kubernetes.io/name: ha-twin-reseed'; ok "reseed pod label matches its CNP selector" $?
  nc "$RC_" | grep -q 'app.kubernetes.io/name: ha-twin-reseed' && ! nc "$RC_" | grep -qE "toCIDR|toFQDNs|world|0\\.0\\.0\\.0"; ok "reseed CNP: no CIDR, FQDN or world egress" $?
  [ "$(nc "$RC_" | grep -c 'toEntities')" = 1 ] && nc "$RC_" | grep -A2 toEntities | grep -q kube-apiserver; ok "reseed CNP: the only entity is kube-apiserver" $?
  grep -q "ha-twin-reseed.yaml" "$HERE/../../kubernetes/main/apps/ha-twin/network-policies/app/kustomization.yaml" && grep -q "reseed/install.yaml" "$HERE/../../kubernetes/main/apps/ha-twin/kustomization.yaml"; ok "reseed wired into the ha-twin Kustomizations" $?
  H=$(nc "$RS/cronjob.yaml" | sed -n 's/.*schedule: "\([0-9]*\) \([0-9]*\) .*/\2\1/p'); E=$(nc "$HERE/../../kubernetes/main/apps/ha-twin/export/app/cronjob.yaml" | sed -n 's/.*schedule: "\([0-9]*\) \([0-9]*\) .*/\2\1/p')
  [ -n "$H" ] && [ -n "$E" ] && [ "$H" -gt "$((E+25))" ] && [ "$H" -ge 800 ]; ok "reseed runs after the export (limit 25 min) and outside 01:00-08:00" $?
  ! nc "$RS/stop.sh" "$RS/start.sh" | grep -qE 'kubectl( -n "[$]NS")? (scale|wait|delete|exec|create|apply)'; ok "reseed scripts only use verbs the Role grants (patch, get; no scale, wait, exec, delete, secret)" $?
  nc "$RS/stop.sh" | grep -q -- "--replicas\|replicas\":0" && nc "$RS/start.sh" | grep -q 'replicas":1'; ok "reseed: scale down in stop.sh, scale up in start.sh" $?
  bash -n "$RS/fetch.sh" && bash -n "$RS/stop.sh" && bash -n "$RS/load.sh" && bash -n "$RS/start.sh"; ok "reseed scripts parse" $?
  # load.sh never fails the pod: start.sh must always scale the twin back up
  T2=$(mktemp -d); mkdir "$T2/work" "$T2/config"; sed "s#/work#$T2/work#g; s#/config#$T2/config#g" "$RS/load.sh" > "$T2/l.sh"
  printf 'garbage' > "$T2/work/seed.tar"; (bash "$T2/l.sh" >/dev/null 2>&1); r1=$?; [ "$r1" = 0 ] && [ "$(cat "$T2/work/status")" = failed ]; ok "reseed load.sh: a bad tar exits 0 and records 'failed'" $?
  mkdir "$T2/src"; echo x > "$T2/src/f"; tar cf "$T2/work/seed.tar" -C "$T2/src" f; mkdir -p "$T2/config/.storage"; (bash "$T2/l.sh" >/dev/null 2>&1); [ "$(cat "$T2/work/status")" = ok ] && [ -f "$T2/config/f" ]; ok "reseed load.sh: a good tar is extracted, status ok" $?
  rm -rf "$T2"
fi

# --- Argus findings on the reseed (dagploeg 2026-12-21): fail closed, no suspend, staging, token, seed age, promote
if [ -d "$RS" ]; then
  T3=$(mktemp -d); mkdir "$T3/bin"
  cat > "$T3/bin/kubectl" <<'FK'
#!/usr/bin/env bash
echo "$*" >> "$KLOG"
[ "$1" = -n ] && shift 2
verb=$1
[ "$verb" = get ] && { [ "${PODS_FAIL:-0}" = 1 ] && exit 1; printf '%s' "${PODS:-}"; exit 0; }
[ "$verb" = patch ] && [ "${PATCH0_FAIL:-0}" = 1 ] && [[ "$*" == *'"replicas":0'* ]] && exit 1
exit 0
FK
  chmod +x "$T3/bin/kubectl"
  runstop() { : > "$T3/log"; KLOG=$T3/log PATH=$T3/bin:$PATH STOP_POLL=${STOP_POLL:-0} bash "$RS/stop.sh" >"$T3/out" 2>&1; echo $?; }
  upped() { grep -q 'replicas":1' "$T3/log"; }
  # 1 fail closed
  r=$(PODS_FAIL=1 runstop); [ "$r" != 0 ] && ! grep -q "twin pod gone" "$T3/out"; ok "stop.sh: a failing kubectl get is not read as 'pod gone'" $?
  PODS_FAIL=1 runstop >/dev/null; upped; ok "stop.sh: a kubectl error scales the twin back up" $?
  r=$(PODS=pod/ha-twin-x runstop); [ "$r" != 0 ] && upped; ok "stop.sh: pod never goes away: exit 1 and the twin is scaled up again" $?
  r=$(PATCH0_FAIL=1 runstop); [ "$r" != 0 ]; ok "stop.sh: scale down failing is an error" $?
  r=$(PODS= runstop); [ "$r" = 0 ] && grep -q "twin pod gone" "$T3/out" && ! upped; ok "stop.sh: pod gone: exit 0, the twin stays down for the load" $?
  : > "$T3/log"; (KLOG=$T3/log PATH=$T3/bin:$PATH STOP_POLL=1 PODS=pod/x bash "$RS/stop.sh" >/dev/null 2>&1 & p=$!; sleep 1.5; kill -TERM $p; wait $p); upped; ok "stop.sh: SIGTERM (Job deadline) scales the twin back up" $?
  # 2 no suspend, no patch right on the HelmRelease, and why that is safe
  ! nc "$RS"/*.sh "$RS/rbac.yaml" "$RS/cronjob.yaml" | grep -qi 'helmrelease\|suspend'; ok "reseed: no HelmRelease suspend or patch right anywhere" $?
  ! grep -q driftDetection "$HERE/../../kubernetes/main/apps/ha-twin/ha-twin/app/helmrelease.yaml"; ok "twin HelmRelease has no driftDetection (so Flux never undoes the scale, suspend is not needed)" $?
  HOME=$ORIG_HOME python3 - "$RS/cronjob.yaml" <<'PY'
import sys
try:
    import yaml
except ImportError:
    sys.exit(3)
d = yaml.safe_load(open(sys.argv[1]))
s = d["spec"]["jobTemplate"]["spec"]["template"]["spec"]
aff = s["affinity"]["podAffinity"]
ok = "requiredDuringSchedulingIgnoredDuringExecution" not in aff and aff.get("preferredDuringSchedulingIgnoredDuringExecution")
ok = ok and s["automountServiceAccountToken"] is False
users = {c["name"] for c in s["initContainers"] + s["containers"] if any(m["name"] == "kube-api" for m in c.get("volumeMounts", []))}
ok = ok and users == {"stop", "start"}
sys.exit(0 if ok else 1)
PY
  r=$?; [ "$r" = 3 ] && echo "SKIP cronjob structure checks (no PyYAML)" || ok "reseed pod: affinity preferred (a twin at 0 cannot block the next run), token only in stop and start" $r
  # 3 staging
  T4=$(mktemp -d); mkdir "$T4/work" "$T4/config" "$T4/src" "$T4/bin"; sed "s#/work#$T4/work#g; s#/config#$T4/config#g" "$RS/load.sh" > "$T4/l.sh"
  echo new > "$T4/src/f"; echo new2 > "$T4/src/g"; tar cf "$T4/work/seed.tar" -C "$T4/src" f g; echo old > "$T4/config/f"; echo keep > "$T4/config/own"
  REALTAR=$(command -v tar); printf '#!/bin/sh\n%s "$@"; rc=$?\n[ "$1" = xf ] && exit 1\nexit $rc\n' "$REALTAR" > "$T4/bin/tar"; chmod +x "$T4/bin/tar"
  (PATH=$T4/bin:$PATH bash "$T4/l.sh" >/dev/null 2>&1); [ "$(cat "$T4/work/status")" = failed ] && [ "$(cat "$T4/config/f")" = old ] && [ ! -e "$T4/config/g" ]; ok "reseed load.sh: a tar that fails halfway leaves /config untouched (staging)" $?
  (bash "$T4/l.sh" >/dev/null 2>&1); [ "$(cat "$T4/work/status")" = ok ] && [ "$(cat "$T4/config/f")" = new ] && [ "$(cat "$T4/config/g")" = new2 ] && [ "$(cat "$T4/config/own")" = keep ]; ok "reseed load.sh: a good tar replaces seed files, keeps the twin's own files" $?
  rm -rf "$T3" "$T4"
fi
# 5 seed_fresh: the newest load decides
reset; . "$HERE/gate-lib.sh"; now=$(date +%s)
printf '{"time": %s, "loaded": %s}' "$((now-90000))" "$((now-10))" > "$HOME/.ha-twin/seed.json"
FAKE_CM_TIME=$((now-60)) FAKE_CM_LOADED=$((now-7200)) seed_fresh; [ $? -ne 0 ]; ok "seed_fresh: a fresh manual load of an old seed is not masked by an older nightly seed" $?
printf '{"time": %s, "loaded": %s}' "$((now-90000))" "$((now-7200))" > "$HOME/.ha-twin/seed.json"
FAKE_CM_TIME=$((now-60)) FAKE_CM_LOADED=$((now-30)) seed_fresh; ok "seed_fresh: the newer nightly load of a fresh seed wins over an older manual load" $?
printf '{"time": %s, "loaded": %s}' "$((now-60))" "$((now-30))" > "$HOME/.ha-twin/seed.json"
FAKE_CM_TIME=$((now-300000)) FAKE_CM_LOADED=$((now-9000)) seed_fresh; ok "seed_fresh: fresh manual load newer than a stale nightly one" $?
# 6 promote
grep -q 'mktemp' "$HERE/promote.sh" && ! grep -q '/tmp/promote-twin-check' "$HERE/promote.sh"; ok "promote.sh: twin-check output goes to mktemp, not a guessable /tmp name" $?
export PROMOTE_REPO=$T/repo TWIN_CHECK=$T/twincheck.sh
reset; mkrepo "$OLDP" "$NEWP" promo; ready
export FAKE_TWIN_RUN="ghcr.io/home-operations/home-assistant:$NEWP|1|1|2|4|4"; [ "$(runp --check-only)" = 1 ] && grep -q "not fully rolled out" "$T/out"; ok "promote refused: new image in the spec but a rollout is in progress (old pod ready, same revision not)" $?
export FAKE_TWIN_RUN="ghcr.io/home-operations/home-assistant:$NEWP|1|1|1|5|4"; [ "$(runp --check-only)" = 1 ]; ok "promote refused: the Deployment status is of an older generation" $?
mkrepo "$OLDP" "$NEWP" promo; printf '#!/bin/sh\nexit 1\n' > "$T/repo/.git/hooks/pre-commit"; chmod +x "$T/repo/.git/hooks/pre-commit"; ready
[ "$(runp --commit)" = 1 ] && grep -q "commit failed" "$T/out"; ok "promote --commit: a failing git commit gives a failure exit code" $?
unset PROMOTE_REPO TWIN_CHECK
echo "passed=$pass failed=$failn"; [ "$failn" -eq 0 ]
