#!/usr/bin/env bash
# Tests for the twin gates (Argus V1-V6, tsk-2026-12-19-109). No cluster contact: a fake kubectl runs the in-pod
# shell snippets against a temp dir. Run: bash hack/ha-twin/test-gates.sh   (bash 3.2 and 5 safe)
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
export HOME=$T/home FAKE_CFG=$T/cfg FAKE_LOG=$T/log; mkdir -p "$HOME/.ha-twin/pass" "$FAKE_CFG/packages" "$T/bin"
cat > "$T/bin/kubectl" <<'FK'
#!/usr/bin/env bash
echo "$*" >> "$FAKE_LOG"
[ "${FAKE_KUBECTL_FAIL:-0}" = 1 ] && exit 1
ns=; [ "$1" = -n ] && { ns=$2; shift 2; }
verb=$1; shift
[ "$verb" = exec ] || exit 0
while [ "$1" != -- ]; do shift; done; shift
if [ "$1" = sh ] && [ "$2" = -c ]; then
  script=${3//\/config/$FAKE_CFG}; rel=$4
  if [ "$ns" = home-automation ] && [ "${FAKE_RACE:-0}" = 1 ] && [[ $script == *"cur=new"* ]]; then echo race >> "$FAKE_CFG/$rel"; fi
  shift 3; exec sh -c "$script" "$@"
fi
if [ "$1" = python3 ] && [ "$2" = -m ]; then [ "$ns" = ha-twin ] && exit "${FAKE_TWIN_CC_RC:-0}"; exit "${FAKE_CC_RC:-0}"; fi
if [ "$1" = python3 ] && [ "$2" = -c ]; then cat >/dev/null; echo '{"state": "RUNNING", "location_name": "TWIN", "version": "x", "entities": 10, "unavailable_or_unknown": 1}'; exit 0; fi
exit 0
FK
chmod +x "$T/bin/kubectl"; export PATH=$T/bin:$PATH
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
reset() { : > "$FAKE_LOG"; rm -f "$HOME"/.ha-twin/pass/* "$HOME/.ha-twin/seed.json"; rm -rf "$FAKE_CFG"; mkdir -p "$FAKE_CFG/packages"; unset FAKE_RACE FAKE_KUBECTL_FAIL FAKE_CC_RC FAKE_TWIN_CC_RC; }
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
! grep -E "rollout|restart|ha-twin" "$FAKE_LOG" >/dev/null; ok "apply never restarts or touches the twin" $?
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
echo "passed=$pass failed=$failn"; [ "$failn" -eq 0 ]
