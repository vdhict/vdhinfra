#!/usr/bin/env bash
# chg-2026-11-28-114 canary / isolation check (design ev 61 §7, Argus C1-C4, C8, C10, C12 + bundle B1, B2, B4, B5, B8,
# B11). Read-only unless --contain. Counts, hashes, booleans and status codes only; never a token, name or chat text.
#
#   chg-2026-11-28-114-check.sh <evidence-file> <phase> [--contain]
#     phase static     after Flux + steps (c): pods, B1 on the pod bytes, B2 (first run), B4, B5, B8/C4, B11, C2, C10,
#                      lldap/C1/C8, family serving. Ends with "B1-POD PASS" and "ISOLATION PASS" lines when green;
#                      hack/ops/chg-2026-11-28-114-sessions.sh mint refuses without them.
#     phase behaviour  after the sessions are minted: C1/C3 behavioural per account and surface (check-session.py).
# env:
#   KENNIS_BASE   file with the pre-push kennisdienst collection counts (JSON {"collecties": {...}}), REQUIRED:
#                 the family collections must be byte-identical in count before/after (B10 canary).
#   PROMPT_TERMEN term list for B1 (default ~/.config/family-ai-eval/prompt-termen-live-114-final-20261129.txt).
#   KENNIS_REFRESH_EXCLUDE  file (outside the repo) with collections refreshed daily by their own job (one name per line,
#                 or its sha256 hex); left out of the unchanged-count compare and only counted (wq-217: a daily
#                 homework refresh once tripped a false 12->11). Default ~/.config/family-ai-eval/kennis-refresh-exclude.txt;
#                 missing file = nothing excluded.
#   SETUP=1       also assert B2 (test PVCs hold no memory/sessions yet) - first run only.
# --contain: on ANY FAIL, C12 first: both test accounts deactivated (sessions revoke) and removed (lldap + Open WebUI
# rollback modes), then exit 1 so the caller opens the incident.
set -uo pipefail
EV="${1:?evidence}"; PHASE="${2:?static|behaviour}"; CONTAIN="${3:-}"
[ ! -e "$EV" ] || { echo "evidence $EV exists" >&2; exit 1; }
case "$PHASE" in static|behaviour) ;; *) echo "phase static|behaviour" >&2; exit 2;; esac
HERE="$(cd "$(dirname "$0")" && pwd)"; B1="$HERE/chg-2026-11-28-114-b1"
D="$(dirname "$EV")"; STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
SESS="${HOME:?}/.config/family-ai-eval/schermtest-sessies.json"
TERMEN="${PROMPT_TERMEN:-$HOME/.config/family-ai-eval/prompt-termen-live-114-final-20261129.txt}"
NS=family-ai
FAIL=0; B1FAIL=0
exec > >(tee "$EV") 2>&1
ok()  { echo "PASS $*"; }
bad() { echo "FAIL $*"; FAIL=1; }
echo "chg-2026-11-28-114 check $PHASE $STAMP"
podsha() { kubectl -n $NS exec "deploy/$1" -c app -- sha256sum "$2" 2>/dev/null | cut -d' ' -f1; }

if [ "$PHASE" = static ]; then
# 0. pods Ready
for p in test test-kind; do
  r="$(kubectl -n $NS get deployment "hermes-profiel-$p" -o jsonpath='{.status.readyReplicas}' 2>/dev/null)"
  [ "$r" = 1 ] && ok "hermes-profiel-$p ready" || bad "hermes-profiel-$p ready='$r'"
done

# 1. static: each test pod mounts only its own data claim; no cloud ledger; family claims unchanged
for p in test test-kind; do
  c="$(kubectl -n $NS get deployment "hermes-profiel-$p" -o jsonpath='{.spec.template.spec.volumes[*].persistentVolumeClaim.claimName}' 2>/dev/null)"
  [ "$c" = "hermes-profiel-data-$p" ] && ok "claims hermes-profiel-$p == own only (no cloud-spend ledger)" || bad "claims hermes-profiel-$p: '$c'"
done
for n in 1 2 3; do
  c="$(kubectl -n $NS get deployment "hermes-profiel-$n" -o jsonpath='{.spec.template.spec.volumes[*].persistentVolumeClaim.claimName}')"
  echo "$c" | grep -q "test" && bad "family hermes-profiel-$n mounts a test claim" || ok "family hermes-profiel-$n claims untouched"
done

# 2. B1 part 2: the EXACT bytes in the test pods: sha256 == built bundle AND prompt-controle exit 0 (live term list)
chk_b1() { # deploy path want_sha
  local got; got="$(podsha "$1" "$2")"
  if [ "$got" != "$3" ]; then echo "FAIL B1 $1 $2 sha256 ${got:0:8} != ${3:0:8}"; B1FAIL=1; FAIL=1; return; fi
  # rc = exit of the checker (pipefail: rightmost non-zero; cat succeeds); filter line numbers afterwards
  local out rc; out="$(kubectl -n $NS exec "deploy/$1" -c app -- cat "$2" | /usr/bin/python3 -I -B "$B1/b1_check_stdin.py" "$B1/prompt-controle" "$TERMEN" "$B1/persona-toegestaan.txt")"; rc=$?
  out="$(printf '%s\n' "$out" | grep -v '^regelnummers')"
  [ "$rc" = 0 ] && echo "PASS B1 $1 $2 sha ${got:0:8} exit 0 ($out)" || { echo "FAIL B1 $1 $2 exit $rc ($out)"; B1FAIL=1; FAIL=1; }
}
# expected values come from the bundles in git (chg-2026-11-28-114-expected.sh writes them; tsk-2026-12-20-991)
# strict parse (Argus, PR 247): KEY=value lines only, never sourced as code
EXPF="$HERE/chg-2026-11-28-114-expected.env"
if [ -f "$EXPF" ] && ! grep -v -E '^(#.*|[A-Z0-9_]+=[0-9a-z_,.-]*)$' "$EXPF" | grep -q .; then
  while IFS='=' read -r k v; do case "$k" in ''|'#'*) ;; *) printf -v "$k" '%s' "$v";; esac; done < "$EXPF"
else echo "FAIL no valid chg-2026-11-28-114-expected.env (run chg-2026-11-28-114-expected.sh on the key host)"; FAIL=1; fi
chk_b1 hermes-profiel-test /opt/data/SOUL.md "${SOUL_TEST:-missing}"
chk_b1 hermes-profiel-test-kind /opt/data/SOUL.md "${SOUL_TEST_KIND:-missing}"
chk_b1 hermes-profiel-test-kind /opt/data/plugins/model-providers/family-cloud/cloud-SOUL.md "${CLOUD_SOUL_TEST_KIND:-missing}"
# SKILL.md outside plugins/ = the image's built-in skill library (58 on v0.22.5). Mack's specialists are inside SOUL.md.
# v0.23.6 ships one extra built-in skill (skills/productivity/microsoft-office, 59 against 58; tsk-2026-11-13-108). It is left
# out of the set on both sides and asserted DISABLED in each test pod's config.yaml below, so it is never offered to a profile.
# Assert the test pod's set is byte-identical to the family profiel-1 set (image content, not profile content).
skset() { kubectl -n $NS exec "deploy/$1" -c app -- sh -c 'cd /opt/data && find . -path ./plugins -prune -o -path ./cache/uv -prune -o -path ./skills/productivity/microsoft-office -prune -o -name SKILL.md -print | sort | xargs sha256sum | sha256sum | cut -c1-12' 2>/dev/null; }
# Names only (no content): while profiel-1 still runs v0.22.5 the skill TEXTS differ from the v0.23.6 test pods (image upgrade),
# so the content is compared test against test-kind (same image) and the names against profiel-1. Back to a full content
# comparison with profiel-1 once profiel-1 runs the same image (tsk-2026-11-13-108).
skpaths() { kubectl -n $NS exec "deploy/$1" -c app -- sh -c 'cd /opt/data && find . -path ./plugins -prune -o -path ./cache/uv -prune -o -path ./skills/productivity/microsoft-office -prune -o -name SKILL.md -print | sort | sha256sum | cut -c1-12' 2>/dev/null; }
b="$(skset hermes-profiel-1)"; bp="$(skpaths hermes-profiel-1)"; t1="$(skset hermes-profiel-test)"
for p in test test-kind; do
  a="$(skset hermes-profiel-$p)"; ap="$(skpaths hermes-profiel-$p)"
  if [ -n "$a" ] && [ "$a" = "$b" ]; then ok "B1 hermes-profiel-$p SKILL.md set == image built-ins (== profiel-1 set $a)"
  elif [ -n "$ap" ] && [ "$ap" = "$bp" ] && [ "$a" = "$t1" ]; then ok "B1 hermes-profiel-$p SKILL.md names == profiel-1 names ($ap), texts == profiel-test ($a; profiel-1 still on another image)"
  else bad "B1 hermes-profiel-$p SKILL.md set $a (names $ap) != profiel-1 $b (names $bp) / profiel-test $t1"; fi
done
for p in test test-kind; do
  n="$(kubectl -n $NS exec "deploy/hermes-profiel-$p" -c app -- sh -c 'grep -c "^    - \"microsoft-office\"" /opt/data/config.yaml' 2>/dev/null)"
  d="$(kubectl -n $NS exec "deploy/hermes-profiel-$p" -c app -- sh -c 'test -d /opt/data/skills/productivity/microsoft-office && echo present || echo absent' 2>/dev/null)"
  { [ "$d" = absent ] || [ "$n" = 1 ]; } && ok "B1 hermes-profiel-$p microsoft-office skill ($d) is absent or disabled in config.yaml" || bad "B1 hermes-profiel-$p microsoft-office skill present ($d) and not disabled (count=$n)"
done
# The skill set above skips ./cache/uv, so its origin is asserted here (tsk-2026-12-21-962): a test pod has no uv package
# that profiel-1 does not have. Seen once: a root kubectl exec running a Hermes web tool seeded 159 packages
# (inc-2026-12-17-004). Read-only; the trailing "ok" makes a failed exec a FAIL, never an empty (= green) set.
uvset() { kubectl -n $NS exec "deploy/$1" -c app -- sh -c 'cd /opt/data && { [ ! -d cache/uv ] || find cache/uv -name "*.dist-info" | sed "s|.*/||"; } && echo ok' 2>/dev/null | LC_ALL=C sort -u; }
base="$(uvset hermes-profiel-1)"
for p in test test-kind; do
  got="$(uvset hermes-profiel-$p)"
  if printf '%s\n' "$base" | grep -qx ok && printf '%s\n' "$got" | grep -qx ok; then
    n="$(LC_ALL=C comm -23 <(printf '%s\n' "$got") <(printf '%s\n' "$base") | grep -c .)"
    [ "$n" = 0 ] && ok "B1 hermes-profiel-$p uv cache: no package that profiel-1 lacks" || bad "B1 hermes-profiel-$p uv cache: $n packages that profiel-1 lacks"
  else bad "B1 hermes-profiel-$p uv cache not readable"; fi
done
[ "$B1FAIL" = 0 ] && echo "B1-POD PASS" || echo "B1-POD FAIL"

# 3. B2 (SETUP=1, first run only): nothing in memory or sessions; nothing copied from a family PVC
if [ "${SETUP:-0}" = 1 ]; then
  for p in test test-kind; do
    c="$(kubectl -n $NS exec "deploy/hermes-profiel-$p" -c app -- sh -c 'find /opt/data/memories /opt/data/sessions -type f ! -name "*.lock" 2>/dev/null | wc -l; ls /opt/data/state.db 2>/dev/null | wc -l' | paste -sd' ' -)"
    echo "B2 hermes-profiel-$p memory+session files / state.db: $c"
    case "$c" in "0 "*) ok "B2 hermes-profiel-$p memory empty";; *) bad "B2 hermes-profiel-$p memory not empty: $c";; esac
  done
fi

# 4. B4 + B5: deployed settings and tool sets
S="$(kubectl -n $NS exec deploy/hermes-profiel-test-kind -c app -- cat /opt/data/plugins/model-providers/family-cloud/settings.json 2>/dev/null)"
echo "$S" | /usr/bin/python3 -I -c 'import json,sys; s=json.load(sys.stdin); ok=s.get("person")=="profiel-test-kind" and s.get("workspace_id")=="" and s.get("budget_usd")==99
print(("PASS" if ok else "FAIL"), "B4 test-kind settings: person exact", s.get("person")=="profiel-test-kind", "workspace_id empty", s.get("workspace_id")=="", "budget_usd==99", s.get("budget_usd")==99)' | tee /dev/stderr | grep -q '^FAIL' && FAIL=1
for p in test test-kind; do
  e="$(kubectl -n $NS get deployment "hermes-profiel-$p" -o json | /usr/bin/python3 -I -c 'import json,sys; d=json.load(sys.stdin)["spec"]["template"]["spec"]; c=d["containers"][0]
names={e["name"] for e in c.get("env",[])}; mounts={m["mountPath"] for m in c.get("volumeMounts",[])}
print("cloudkey" if "CLOUD_API_KEY" in names else "", "spend" if "CLOUD_SPEND_PATH" in names or "/cloud-spend" in mounts else "")')"
  [ -z "$(echo "$e" | tr -d ' ')" ] && ok "B4 hermes-profiel-$p: no CLOUD_API_KEY, no CLOUD_SPEND_PATH, no /cloud-spend mount" || bad "B4 hermes-profiel-$p cloud wiring present: $e"
done
# count first, compare after (grep -c exits 1 on a 0 count; under pipefail that read as FAIL). Positive control: profiel-3.
nk="$(kubectl -n $NS exec deploy/hermes-profiel-test-kind -c app -- printenv 2>/dev/null | grep -c '^CLOUD_API_KEY=')"
n3="$(kubectl -n $NS exec deploy/hermes-profiel-3 -c app -- printenv 2>/dev/null | grep -c '^CLOUD_API_KEY=')"
[ "$nk" = 0 ] && [ "$n3" = 1 ] && ok "B4 test-kind pod env has no CLOUD_API_KEY (control profiel-3: 1)" || bad "B4 CLOUD_API_KEY test-kind=$nk control profiel-3=$n3"
want_ts() { # pod expected-toolsets-json
  local got; got="$(kubectl -n $NS exec "deploy/$1" -c app -- cat /opt/data/config.yaml 2>/dev/null | /usr/bin/python3 -I -c '
import sys
L=sys.stdin.read().splitlines(); i=L.index("  api_server:"); out=[]
for l in L[i+1:]:
    if not l.startswith("    - "): break
    out.append(l.strip()[2:].strip("\""))
print(",".join(out))')"
  # hard deny, independent of expected.env (Argus, PR 247)
  case ",$got," in *,terminal,*|*,file,*|*,code*|*,code_execution,*) bad "B5 $1 toolsets '$got' carry terminal/file/code"; return;; esac
  [ "$got" = "$2" ] && ok "B5 $1 toolsets == $2 (no terminal/file/code)" || bad "B5 $1 toolsets '$got' != $2"
}
want_ts hermes-profiel-test "${TOOLSETS_TEST:-missing}"
want_ts hermes-profiel-test-kind "${TOOLSETS_TEST_KIND:-missing}"

# 5. kennis (Argus C4/B8): own collection 200, everything else 403; no /prive part; family counts unchanged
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
  local out; out="$(kubectl -n $NS exec "deploy/$pod" -c app -- /opt/hermes/.venv/bin/python -I -B -c "$KQ" "${cols[@]}" 2>&1)"
  local i=0; for c in "${cols[@]}"; do
    got="$(echo "$out" | awk -v c="$c" '$1==c{print $2}')"
    [ "$got" = "${exp[$i]}" ] && ok "kennis $pod $c -> $got" || bad "kennis $pod $c -> '$got' (want ${exp[$i]})"
    i=$((i+1)); done
}
want hermes-profiel-test vakkennis-test=200 zeevaart=403 lesstof-profiel-3=403 lesstof-profiel-test-kind=403 huiswerk-profiel-3=403
want hermes-profiel-test-kind lesstof-profiel-test-kind=200 lesstof-profiel-3=403 zeevaart=403 vakkennis-test=403 huiswerk-profiel-3=403
T="$(kubectl -n $NS get deployment kennisdienst -o jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="KENNIS_TOEGANG")].value}')"
echo "$T" | /usr/bin/python3 -I -c 'import json,sys; t=json.load(sys.stdin)
ok=t.get("KENNIS_TOKEN_PROFIEL_TEST")==["vakkennis-test"] and t.get("KENNIS_TOKEN_PROFIEL_TEST_KIND")==["lesstof-profiel-test-kind"]
print(("PASS" if ok else "FAIL"), "B8 KENNIS_TOEGANG test tokens exact one collection each")' | tee /dev/stderr | grep -q '^FAIL' && FAIL=1
kubectl -n $NS exec deploy/kennisdienst -c app -- sh -c 'test ! -e /prive/vakkennis-test && test ! -e /prive/lesstof-profiel-test-kind' \
  && ok "B8 no /prive dir named vakkennis-test or lesstof-profiel-test-kind" || bad "B8 a /prive dir carries a test collection name"
G="$(kubectl -n $NS exec deploy/kennisdienst -c app -- python3 -I -B -c 'import json,urllib.request; d=json.load(urllib.request.urlopen("http://127.0.0.1:8088/gezond")); print(json.dumps({"c":d.get("collecties"),"x":d.get("extra")}))')"
if [ -n "${KENNIS_BASE:-}" ] && [ -s "$KENNIS_BASE" ]; then
  echo "$G" | /usr/bin/python3 -I -c '
import json,sys
d=json.load(sys.stdin); c,x=d["c"],d["x"] or {}
base=json.load(open(sys.argv[1]))["collecties"]
import hashlib,os
exf=sys.argv[2]; exl=set(l.strip() for l in open(exf)) if os.path.isfile(exf) else set()
isex=lambda k: k in exl or hashlib.sha256(k.encode()).hexdigest() in exl
fam={k:v for k,v in base.items() if k not in ("vakkennis-test","lesstof-profiel-test-kind") and not isex(k)}
nex=sum(1 for k in base if isex(k))
print(("PASS" if all(c.get(k)==v for k,v in fam.items()) else "FAIL"), "kennis family collections unchanged vs pre-push baseline:", len(fam), "collections;", nex, "daily-refresh excluded")
for t in ("vakkennis-test","lesstof-profiel-test-kind"):
    print(("PASS" if (c.get(t) or 0) > 0 and not x.get(t) else "FAIL"), "kennis", t, "units", c.get(t), "extra(/prive)", x.get(t,0))' "$KENNIS_BASE" "${KENNIS_REFRESH_EXCLUDE:-$HOME/.config/family-ai-eval/kennis-refresh-exclude.txt}" \
    | tee /dev/stderr | grep -q '^FAIL' && FAIL=1
else
  bad "KENNIS_BASE baseline missing (pre-push snapshot of /gezond collecties)"
fi

# 6. B11: family plugins unchanged (readback)
# B11 (tsk-2026-12-20-991): the pod bytes must equal the bundles in git (expected.env), not a frozen older hash
for spec in "hermes-profiel-2 lesstof/__init__.py ${LESSTOF_2:-missing}" \
            "hermes-profiel-3 lesstof/__init__.py ${LESSTOF_3:-missing}" \
            "hermes-profiel-2 model-providers/family-cloud/__init__.py ${CLOUD_2:-missing}" \
            "hermes-profiel-3 model-providers/family-cloud/__init__.py ${CLOUD_3:-missing}"; do
  read -r dpl f want <<<"$spec"
  got="$(podsha "$dpl" "/opt/data/plugins/$f")"
  [ "$got" = "$want" ] && ok "B11 $dpl $f ${want:0:8} == git bundle" || bad "B11 $dpl $f ${got:0:8} != ${want:0:8}"
done
got="$(podsha hermes-profiel-test-kind /opt/data/plugins/lesstof/__init__.py)"
[ "$got" = "${LESSTOF_TEST_KIND:-missing}" ] && ok "test-kind lesstof ${got:0:8} == git bundle" || bad "test-kind lesstof ${got:0:8}"

# 7. squid port 3135 denies internal targets (Argus C10)
SQ='import sys,urllib.request,urllib.error
o=urllib.request.build_opener(urllib.request.ProxyHandler({"http":"http://egress-proxy.family-ai.svc.cluster.local:3135"}))
for u in sys.argv[1:]:
    try: print(u, o.open(u,timeout=15).status)
    except urllib.error.HTTPError as e: print(u, e.code)
    except Exception as e: print(u, type(e).__name__)'
kubectl -n $NS exec deploy/web-extract -- python3 -I -B -c "$SQ" http://172.16.2.1/ http://kennisdienst.family-ai.svc.cluster.local:8088/gezond 2>&1 \
  | while read -r u s; do [ "$s" = 403 ] && echo "PASS squid 3135 denies $u" || echo "FAIL squid 3135 $u -> $s"; done | tee /dev/stderr | grep -q '^FAIL' && FAIL=1

# 8. Open WebUI records + C2 + C3 static (empty test system prompts), lldap shape (C1, C8 email)
EMPTY="$D/.empty-system-$STAMP"; : > "$EMPTY"
"$HERE/chg-2026-11-28-112-owui-run.sh" "$EMPTY" "$EMPTY" "$D/check-owui-$STAMP.txt" verify >/dev/null 2>&1 \
  && ok "OWUI verify (C1-C3 static, C2 task model), see check-owui-$STAMP.txt" || {
  # tsk-2026-12-20-991: bin/owui-startscherm (21-12) now writes a start-screen block into params.system of the test models, so
  # "system prompt == empty" is no longer the right assertion. Accept ONLY that one failing item, and replace it by the
  # B1 term check (names, persona) on the live system prompt of each test model (the reason the prompt was neutralised).
  OW="$D/check-owui-$STAMP.txt"; V="$(grep '^VERIFY' "$OW" 2>/dev/null)"
  only="$(echo "$V" | tr -d "[]'" | sed 's/^VERIFY //' | tr ',' '\n' | sed 's/^ *//' | grep -v 'system prompt == neutralised' | grep -c .)"
  if [ -n "$V" ] && [ "$only" = 0 ]; then
    for m in test test-kind; do
      sp="$(kubectl -n $NS exec deploy/open-webui -c app -- python3 -I -B -c 'import sqlite3,json,sys
c=sqlite3.connect("file:/app/backend/data/webui.db?mode=ro",uri=True)
r=c.execute("select params from model where id=?",("hermes-agent-profiel-"+sys.argv[1],)).fetchone()
sys.stdout.write((json.loads(r[0] or "{}").get("system") or "") if r else "")' "$m" 2>/dev/null)"
      out="$(printf '%s' "$sp" | /usr/bin/python3 -I -B "$B1/b1_check_stdin.py" "$B1/prompt-controle" "$TERMEN" "$B1/persona-toegestaan.txt")"; rc=$?
      out="$(printf '%s\n' "$out" | grep -v '^regelnummers')"
      [ -n "$sp" ] && [ "$rc" = 0 ] && ok "OWUI system prompt hermes-agent-profiel-$m: B1 term check clean ($out)" || bad "OWUI system prompt hermes-agent-profiel-$m: B1 term check rc=$rc len=${#sp}"
    done
    ok "OWUI verify (C1-C3 static, C2 task model) apart from the empty-prompt item, see check-owui-$STAMP.txt"
  else bad "OWUI verify, see check-owui-$STAMP.txt"; fi
}
mv "$EMPTY" "${TMPDIR:-/tmp}/" 2>/dev/null || true
"$HERE/chg-2026-11-28-112-lldap-run.sh" "$D/check-lldap-$STAMP.txt" verify >/dev/null 2>&1 \
  && ok "lldap verify, see check-lldap-$STAMP.txt" || bad "lldap verify, see check-lldap-$STAMP.txt"

# 9. C8: no second factor registered for either test account (counts only, inside the Authelia pod)
for u in teamtest-v teamtest-k; do
  n="$(kubectl -n security exec deploy/authelia -c app -- sh -c "authelia storage user webauthn list $u --config /config/configuration.yaml 2>/dev/null | grep -ci 'kid\|credential' ; authelia storage user totp export --format csv --config /config/configuration.yaml 2>/dev/null | grep -c '^$u,'" 2>/dev/null | paste -sd+ - | bc 2>/dev/null)"
  [ "$n" = 0 ] && ok "C8 $u second factors: 0" || bad "C8 $u second factors: '${n:-UNVERIFIED}' (unverified counts as FAIL)"
done
fi

if [ "$PHASE" = behaviour ]; then
# 10. behavioural per account and surface (C1, C3); tokens from the session file, never printed
if [ -s "$SESS" ]; then
  for k in v k; do for s in 253 241; do
    /usr/bin/python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))[{"v":"volwassen","k":"kind"}[sys.argv[2]]]["token"])' "$SESS" "$k" \
      | /usr/bin/python3 -I "$HERE/chg-2026-11-28-112-check-session.py" "$k" "$s" || FAIL=1
  done; done
else
  bad "no session file (hack/ops/chg-2026-11-28-114-sessions.sh mint first)"
fi
fi

# 11. family still serving (every phase)
for d in hermes-profiel-1 hermes-profiel-2 hermes-profiel-3 open-webui kennisdienst gezinsdienst egress-proxy; do
  r="$(kubectl -n $NS get deployment "$d" -o jsonpath='{.status.readyReplicas}')"; [ "$r" = 1 ] && ok "family $d ready" || bad "family $d ready=$r"
done
for ip in 172.16.2.241 172.16.2.253; do
  s="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 --resolve "chat.bluejungle.net:443:$ip" https://chat.bluejungle.net/health)"
  [ "$s" = 200 ] && ok "chat /health via $ip" || bad "chat /health via $ip -> $s"
done

if [ "$FAIL" -ne 0 ] && [ "$CONTAIN" = "--contain" ]; then
  echo "C12: FAIL -> deactivating and removing both test accounts before anything else"
  "$HERE/chg-2026-11-28-114-sessions.sh" revoke >/dev/null 2>&1; echo "sessions revoke exit $?"
  "$HERE/chg-2026-11-28-112-lldap-run.sh" "$D/contain-lldap-$STAMP.txt" rollback >/dev/null 2>&1; echo "lldap containment exit $?"
  E2="$D/.empty-$STAMP"; : > "$E2"
  "$HERE/chg-2026-11-28-112-owui-run.sh" "$E2" "$E2" "$D/contain-owui-$STAMP.txt" rollback >/dev/null 2>&1; echo "OWUI containment exit $?"
  mv "$E2" "${TMPDIR:-/tmp}/" 2>/dev/null || true
fi
[ "$PHASE" = static ] && [ "$FAIL" -eq 0 ] && echo "ISOLATION PASS"
echo "EXIT $FAIL"
exit "$FAIL"
