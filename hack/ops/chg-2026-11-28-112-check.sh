#!/usr/bin/env bash
# chg-2026-11-28-112 canary / isolation check (design ev 61 §7, Argus C1-C4, C8, C10, C12). Read-only unless --contain.
#   chg-2026-11-28-112-check.sh <evidence-file> <system-test.txt> <system-test-kind.txt> [--contain]
# Runs every check, prints PASS/FAIL per line, counts and status codes only. On ANY FAIL with --contain it does C12
# first: both test accounts removed (lldap + Open WebUI, via the rollback modes of the two step scripts), then exits 1
# so the caller opens the incident. Without --contain it only reports (use after a deliberate change).
set -uo pipefail
EV="${1:?evidence}"; SYS_V="${2:?system prompt test}"; SYS_K="${3:?system prompt test-kind}"; CONTAIN="${4:-}"
[ ! -e "$EV" ] || { echo "evidence $EV exists" >&2; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd)"
D="$(dirname "$EV")"; STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
SESS="${HOME:?}/.config/family-ai-eval/schermtest-sessies.json"
FAIL=0
exec > >(tee "$EV") 2>&1
ok()  { echo "PASS $*"; }
bad() { echo "FAIL $*"; FAIL=1; }
echo "chg-2026-11-28-112 check $STAMP"

# 1. static: each test pod mounts only its own data claim; no cloud ledger; family claims unchanged
for p in test test-kind; do
  c="$(kubectl -n family-ai get deployment "hermes-profiel-$p" -o jsonpath='{.spec.template.spec.volumes[*].persistentVolumeClaim.claimName}' 2>/dev/null)"
  [ "$c" = "hermes-profiel-data-$p" ] && ok "claims hermes-profiel-$p == own only" || bad "claims hermes-profiel-$p: '$c'"
done
for n in 1 2 3; do
  c="$(kubectl -n family-ai get deployment "hermes-profiel-$n" -o jsonpath='{.spec.template.spec.volumes[*].persistentVolumeClaim.claimName}')"
  echo "$c" | grep -q "test" && bad "family hermes-profiel-$n mounts a test claim" || ok "family hermes-profiel-$n claims untouched"
done

# 2. kennis (Argus C4): granted collections answer, everything else 403; zeevaart-openbaar has no /prive part
KQ='import json,os,sys,urllib.request,urllib.error
def q(c):
    r=urllib.request.Request("http://kennisdienst.family-ai.svc.cluster.local:8088/v1/zoek",method="POST",
      data=json.dumps({"collectie":c,"vraag":"isolatie","k":1}).encode(),
      headers={"Authorization":"Bearer "+os.environ["KENNIS_TOKEN"],"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(r,timeout=30) as x: return x.status
    except urllib.error.HTTPError as e: return e.code
for c in sys.argv[1:]: print(c, q(c))'
want() { # pod expected-pairs...
  local pod="$1"; shift; local cols=(); local exp=()
  for pair in "$@"; do cols+=("${pair%%=*}"); exp+=("${pair#*=}"); done
  local out; out="$(kubectl -n family-ai exec "deploy/$pod" -c app -- /opt/hermes/.venv/bin/python -I -B -c "$KQ" "${cols[@]}" 2>&1)"
  local i=0; for c in "${cols[@]}"; do
    got="$(echo "$out" | awk -v c="$c" '$1==c{print $2}')"
    [ "$got" = "${exp[$i]}" ] && ok "kennis $pod $c -> $got" || bad "kennis $pod $c -> '$got' (want ${exp[$i]})"
    i=$((i+1)); done
}
want hermes-profiel-test zeevaart-openbaar=200 zeevaart=403 lesstof-profiel-3=403 huiswerk-profiel-test-kind=403
want hermes-profiel-test-kind huiswerk-profiel-test-kind=200 lesstof-profiel-3=403 zeevaart=403 zeevaart-openbaar=403
G="$(kubectl -n family-ai exec deploy/kennisdienst -c app -- python3 -I -B -c 'import json,urllib.request; d=json.load(urllib.request.urlopen("http://127.0.0.1:8088/gezond")); print(json.dumps({"c":d.get("collecties"),"x":d.get("extra")}))')"
echo "$G" | /usr/bin/python3 -I -c '
import json,sys
d=json.load(sys.stdin); c,x=d["c"],d["x"]
base={"zeevaart":2756,"lesstof-profiel-2":1537,"lesstof-profiel-3":1537,"huiswerk-profiel-2":11,"huiswerk-profiel-3":11}
print(("PASS" if all(c.get(k)==v for k,v in base.items()) else "FAIL"), "kennis family collections unchanged", {k:c.get(k) for k in base})
print(("PASS" if "zeevaart-openbaar" in c and not x.get("zeevaart-openbaar") else "FAIL"), "kennis zeevaart-openbaar public only: units", c.get("zeevaart-openbaar"), "extra", x.get("zeevaart-openbaar",0))
print(("PASS" if c.get("huiswerk-profiel-test-kind")==1 and not x.get("huiswerk-profiel-test-kind") else "FAIL"), "kennis placeholder test-kind units", c.get("huiswerk-profiel-test-kind"))' | tee /dev/stderr | grep -q '^FAIL' && FAIL=1

# 3. squid port 3135 denies internal targets (Argus C10); only web-extract may reach it (CNP)
SQ='import sys,urllib.request,urllib.error
o=urllib.request.build_opener(urllib.request.ProxyHandler({"http":"http://egress-proxy.family-ai.svc.cluster.local:3135"}))
for u in sys.argv[1:]:
    try: print(u, o.open(u,timeout=15).status)
    except urllib.error.HTTPError as e: print(u, e.code)
    except Exception as e: print(u, type(e).__name__)'
kubectl -n family-ai exec deploy/web-extract -- python3 -I -B -c "$SQ" http://172.16.2.1/ http://kennisdienst.family-ai.svc.cluster.local:8088/gezond 2>&1 \
  | while read -r u s; do [ "$s" = 403 ] && echo "PASS squid 3135 denies $u" || echo "FAIL squid 3135 $u -> $s"; done | tee /dev/stderr | grep -q '^FAIL' && FAIL=1

# 4. Open WebUI records + C2 + C3 static, 5. lldap shape (C1, C8 email)
"$HERE/chg-2026-11-28-112-owui-run.sh" "$SYS_V" "$SYS_K" "$D/check-owui-$STAMP.txt" verify >/dev/null 2>&1 \
  && ok "OWUI verify (C1-C3 static), see check-owui-$STAMP.txt" || bad "OWUI verify, see check-owui-$STAMP.txt"
"$HERE/chg-2026-11-28-112-lldap-run.sh" "$D/check-lldap-$STAMP.txt" verify >/dev/null 2>&1 \
  && ok "lldap verify, see check-lldap-$STAMP.txt" || bad "lldap verify, see check-lldap-$STAMP.txt"

# 6. C8: no second factor registered for either test account (counts only, inside the Authelia pod)
for u in teamtest-v teamtest-k; do
  n="$(kubectl -n security exec deploy/authelia -c app -- sh -c "authelia storage user webauthn list $u --config /config/configuration.yaml 2>/dev/null | grep -ci 'kid\|credential' ; authelia storage user totp export --format csv --config /config/configuration.yaml 2>/dev/null | grep -c '^$u,'" 2>/dev/null | paste -sd+ - | bc 2>/dev/null)"
  [ "$n" = 0 ] && ok "C8 $u second factors: 0" || bad "C8 $u second factors: '${n:-UNVERIFIED}' (unverified counts as FAIL)"
done

# 7. behavioural per account and surface (C1, C3); tokens from the Mini session file, never printed
if [ -s "$SESS" ]; then
  for k in v k; do for s in 253 241; do
    /usr/bin/python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["teamtest-"+sys.argv[2]]["token"])' "$SESS" "$k" \
      | /usr/bin/python3 -I "$HERE/chg-2026-11-28-112-check-session.py" "$k" "$s" || FAIL=1
  done; done
else
  bad "no session file (run the session Job + fetch-sessions first)"
fi

# 8. family still serving
for d in hermes-profiel-1 hermes-profiel-2 hermes-profiel-3 open-webui kennisdienst gezinsdienst; do
  r="$(kubectl -n family-ai get deployment "$d" -o jsonpath='{.status.readyReplicas}')"; [ "$r" = 1 ] && ok "family $d ready" || bad "family $d ready=$r"
done
for ip in 172.16.2.241 172.16.2.253; do
  s="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 --resolve "chat.bluejungle.net:443:$ip" https://chat.bluejungle.net/health)"
  [ "$s" = 200 ] && ok "chat /health via $ip" || bad "chat /health via $ip -> $s"
done

if [ "$FAIL" -ne 0 ] && [ "$CONTAIN" = "--contain" ]; then
  echo "C12: FAIL -> removing both test accounts before anything else"
  "$HERE/chg-2026-11-28-112-lldap-run.sh" "$D/contain-lldap-$STAMP.txt" rollback >/dev/null 2>&1; echo "lldap containment exit $?"
  "$HERE/chg-2026-11-28-112-owui-run.sh" /dev/null /dev/null "$D/contain-owui-$STAMP.txt" rollback >/dev/null 2>&1; echo "OWUI containment exit $?"
fi
echo "EXIT $FAIL"
exit "$FAIL"
