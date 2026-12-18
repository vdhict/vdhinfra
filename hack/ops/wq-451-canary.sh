#!/usr/bin/env bash
# wq-451 canary + automatic revert (Argus review wq-451 2073ad4a, condition C1; chg-2026-12-17-018).
# Replaces the K2 canary (hack/ops/tsk-2026-12-11-204-k2-canary.sh now calls this in --check mode).
# Read-only probes; synthetic URLs and a neutral query only; no family data; no secret value printed.
#
#   wq-451-canary.sh --dry-run     list every row with its expectation and self-test the verdict and revert logic
#                                  against a synthetic GREEN and RED result table; NO kubectl, git or flux call
#   wq-451-canary.sh --check       run the probes against the cluster; exit 0 GREEN, 1 RED (no revert)
#   wq-451-canary.sh --deploy      wait until Flux has applied the newest WQ451 commit (or a descendant) Ready on the
#                                  three Kustomizations and the rollouts are done, then --check; on RED (or Flux not
#                                  applied / rollout stuck) revert automatically: in REVERT_REPO (a worktree, never the
#                                  main checkout) detach at origin/main, git revert WQ451_COMMITS newest first, push,
#                                  reconcile source + the three Kustomizations until applied, re-run the adult rows +
#                                  the restored-K2 rows; exit 1 (3 = revert failed, act by hand)
# Env (--deploy): WQ451_COMMITS="<sha> [<sha>..]" (as they landed on main, oldest first), REVERT_REPO=<worktree>,
#   PUSH_CMD (default "git push -q origin HEAD:refs/heads/main"), WQ451_SINCE (default: now, UTC; squid logs UTC).
# Every row is one line "PASS|FAIL <row>"; the last line is "WQ451 CANARY GREEN|RED".
set -uo pipefail
CTX="${KUBE_CONTEXT:-admin@vdhinfra}"
NS=family-ai
MODE="${1:-}"
SINCE="${WQ451_SINCE:-$(date -u +%Y-%m-%dT%H:%M:%S)}"
KS=(family-ai-network-policies family-ai-web family-ai-cloud-cutover)
fail=0
FAKE=""            # dry-run: "row=result" lines instead of the cluster
k() { kubectl --context "$CTX" "$@"; }
ok()  { echo "PASS $*"; }
bad() { echo "FAIL $*"; fail=1; }

# ------------------------------------------------------------------ probes (real or fake)
fake() { printf '%s\n' "$FAKE" | awk -F'=' -v r="$1" '$1==r {sub(/^[^=]*=/, ""); print; exit}'; }

probe_squid() { # port url [deploy container] -> HTTP status (403 = squid deny, ERR = no answer, e.g. CNP drop)
  # default source = web-extract (the real caller of 3131..3136); 3128's real caller is searxng (container searxng).
  # Read-only: one inline HTTP request via the proxy, no file written in the pod.
  local src="${3:-web-extract}" ctr="${4:-}"
  [ -n "$FAKE" ] && { if [ -n "${3:-}" ]; then fake "squid@$src $1 $2"; else fake "squid $1 $2"; fi; return; }
  # env -u: urllib's ProxyHandler honours no_proxy even with an explicit proxy map
  k -n "$NS" exec "deploy/$src" ${ctr:+-c "$ctr"} -- env -u NO_PROXY -u no_proxy PYTHONDONTWRITEBYTECODE=1 python -c '
import sys, urllib.request, urllib.error
port, url = sys.argv[1], sys.argv[2]
p = "http://egress-proxy.family-ai.svc.cluster.local:" + port
o = urllib.request.build_opener(urllib.request.ProxyHandler({"http": p, "https": p}))
try:
    print(o.open(urllib.request.Request(url, headers={"User-Agent": "wq451-canary"}), timeout=20).status)
except urllib.error.HTTPError as e:
    print(e.code)
except OSError as e:
    print("403" if "403" in str(e) else "ERR")
' "$1" "$2" 2>/dev/null || echo ERR
}

scrape() { # deploy bearer url -> "<http status> <success>" of web-extract's answer
  [ -n "$FAKE" ] && { fake "scrape $1 $2 $3"; return; }
  k -n "$NS" exec "deploy/$1" -c app -- env PYTHONDONTWRITEBYTECODE=1 python3 -c '
import sys, json, urllib.request, urllib.error
bearer, url = sys.argv[1], sys.argv[2]
req = urllib.request.Request("http://web-extract.family-ai.svc.cluster.local:8080/v2/scrape",
    data=json.dumps({"url": url, "formats": ["markdown"]}).encode(), method="POST",
    headers={"Authorization": "Bearer " + bearer, "Content-Type": "application/json"})
o = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    r = o.open(req, timeout=60); print(r.status, json.load(r).get("success"))
except urllib.error.HTTPError as e:
    print(e.code, "-")
except OSError:
    print("ERR -")
' "$2" "$3" 2>/dev/null || echo "ERR -"
}

searx() { # -> "<n strict> <n safesearch=0> <jaccard x100> <config safe_search>" from the test child's pod
  [ -n "$FAKE" ] && { fake "searx"; return; }
  k -n "$NS" exec deploy/hermes-profiel-test-kind -c app -- env PYTHONDONTWRITEBYTECODE=1 python3 -c '
import json, urllib.request
o = urllib.request.build_opener(urllib.request.ProxyHandler({}))
B = "http://searxng.family-ai.svc.cluster.local:8080"
def q(s):
    r = o.open(B + "/search?q=vulkaan&format=json&language=nl-NL&safesearch=%d" % s, timeout=30)
    return {x.get("url") for x in json.load(r).get("results", [])[:10]}
a, b = q(2), q(0)
j = int(100 * len(a & b) / max(1, len(a | b)))
cfg = json.load(o.open(B + "/config", timeout=15)).get("safe_search")
print(len(a), len(b), j, cfg)
' 2>/dev/null || echo "ERR ERR 0 ERR"
}

brave_absent() { # -> "absent" when neither the Secret nor the ExternalSecret exists
  [ -n "$FAKE" ] && { fake "brave"; return; }
  s=$(k -n "$NS" get secret family-ai-searxng-brave -o name 2>/dev/null)
  e=$(k -n "$NS" get externalsecret family-ai-searxng-brave -o name 2>/dev/null)
  [ -z "$s$e" ] && echo absent || echo present
}

render_ok() { # -> "ok" when the running searxng pod's init container rendered the guarded settings
  [ -n "$FAKE" ] && { fake "render"; return; }
  k -n "$NS" logs deploy/searxng -c render-settings 2>/dev/null | grep -q '^searxng-render: ok' && echo ok || echo no
}

budget_job() { # -> "ok" when BUDGET_USD=99 is on the CronJob and a scheduled run succeeded after SINCE (waits <= 7 min)
  [ -n "$FAKE" ] && { fake "budget"; return; }
  env=$(k -n "$NS" get cronjob family-cloud-alert -o jsonpath='{.spec.jobTemplate.spec.template.spec.containers[0].env[?(@.name=="BUDGET_USD")].value}' 2>/dev/null)
  [ "$env" = "99" ] || { echo "env=$env"; return; }
  for _ in $(seq 1 42); do
    last=$(k -n "$NS" get cronjob family-cloud-alert -o jsonpath='{.status.lastSuccessfulTime}' 2>/dev/null)
    [[ "$last" > "$SINCE" ]] && { echo ok; return; }
    sleep 10
  done
  echo "no successful run since $SINCE"
}

squid_log() { # -> "<total> <200s> <403s>" for port 3136 lines since SINCE (counts only, no URLs)
  [ -n "$FAKE" ] && { fake "log"; return; }
  k -n "$NS" exec deploy/egress-proxy -- awk -v since="$SINCE" \
    '$5=="3136" && substr($1,1,19)>=since {n++; if($4=="200")a++; if($4=="403")b++} END{print n+0, a+0, b+0}' \
    /var/log/squid/access.log 2>/dev/null || echo "0 0 0"
}

# ------------------------------------------------------------------ rows
want()  { got=$(probe_squid "$1" "$2"); [ "$got" = "$3" ] && ok "squid $1 $2 -> $got" || bad "squid $1 $2 -> $got (want $3)"; }
wantf() { # deploy container port url want -> squid probe from a named source pod
  got=$(probe_squid "$3" "$4" "$1" "$2"); [ "$got" = "$5" ] && ok "squid $3 $4 from $1 -> $got" || bad "squid $3 $4 from $1 -> $got (want $5)"; }
wants() { got=$(scrape "$1" "$2" "$3"); case "$got" in $4) ok "$1 as $2 $3 -> $got";; *) bad "$1 as $2 $3 -> $got (want $4)";; esac; }

CHILD=(3132 3133 3136)
ADULT=(3131 3134 3135)
DENY=(http://172.16.2.1/ http://169.254.169.254/ https://10.43.0.1/ https://kubernetes.default.svc/ "http://[::1]/"
      https://api.anthropic.com/ https://text.pollinations.ai/ https://api.openai.com/ https://openrouter.ai/
      https://example.com:22/)   # the last one = CONNECT example.com:22 (deny CONNECT !ssl_ports)

rows_wq451() {
  # 1. child ports: public web open, every deny unchanged (+ C2 AI hosts), all three ports
  for p in "${CHILD[@]}"; do
    want "$p" https://example.com/ 200
    for u in "${DENY[@]}"; do want "$p" "$u" 403; done
  done
  # 2. adults unchanged (public 200) + the same denies (C2 is for all ports)
  for p in "${ADULT[@]}"; do
    want "$p" https://example.com/ 200
    want "$p" http://172.16.2.1/ 403
    want "$p" https://text.pollinations.ai/ 403
  done
  # 3128 = the search port: probed from searxng, its only real client (the CNP admits nobody else). 403 = squid
  # answered and denied; ERR here is a FAIL (it could hide a wrong allow behind a broken probe).
  wantf searxng searxng 3128 https://example.com/ 403            # search port still engines only
  wantf searxng searxng 3128 https://api.search.brave.com/ 403   # Brave host gone from the engine list
  wantf searxng searxng 3128 http://172.16.2.1/ 403              # LAN denied on the search port too
  wantf searxng searxng 3128 http://169.254.169.254/ 403         # metadata denied on the search port too
  wantf web-extract "" 3128 https://example.com/ ERR              # CNP: web-extract cannot reach 3128 at all
  # 3. bearer binding (K2 rows + C1 In-list): a child pod cannot use an adult bearer
  wants hermes-profiel-test-kind profiel-test-kind https://example.com/ "200 True"
  wants hermes-profiel-test-kind profiel-test-kind https://text.pollinations.ai/ "502 -"   # squid 403 -> 502
  wants hermes-profiel-test-kind profiel-1 https://example.com/ "403 -"                     # Cilium L7 deny
  wants hermes-profiel-test-kind profiel-test https://example.com/ "403 -"
  wants hermes-profiel-test profiel-test https://example.com/ "200 True"
  wants hermes-profiel-1 profiel-1 https://example.com/ "200 True"
  wants hermes-profiel-4 profiel-4 https://example.com/ "200 True"
  # 4. searxng: strict locked (safesearch=0 == strict: same top-10 within engine noise, Jaccard >= 70 %), results present, render guard ran, Brave gone
  read -r n2 n0 jac cfg <<<"$(searx)"
  if [ "$cfg" = "2" ] && [[ "$n2" =~ ^[0-9]+$ ]] && [ "$n2" -gt 0 ] && [[ "$n0" =~ ^[0-9]+$ ]] && [ "$n0" -gt 0 ] && [ "$jac" -ge 70 ]; then
    ok "searxng safe_search=2; safesearch=0 == strict ($n0 vs $n2 results, overlap $jac %)"
  else bad "searxng: config safe_search=$cfg strict=$n2 ss0=$n0 overlap=$jac % (want 2, both n>0, overlap >=70; engine noise only)"; fi
  got=$(render_ok); [ "$got" = ok ] && ok "searxng render guard: ok" || bad "searxng render guard: $got"
  got=$(brave_absent); [ "$got" = absent ] && ok "Brave Secret + ExternalSecret absent" || bad "Brave Secret/ES: $got"
  # 5. squid log on the test-child port: 200 and 403 lines since the start, counts only
  read -r n a b <<<"$(squid_log)"
  [ "$n" -gt 0 ] && [ "$a" -gt 0 ] && [ "$b" -gt 0 ] && ok "squid log 3136: $n lines (200=$a 403=$b)" \
    || bad "squid log 3136: total=$n 200=$a 403=$b (want >0 each)"
  # 6. budget warnings job: env pinned + a scheduled run green after the deploy
  got=$(budget_job); [ "$got" = ok ] && ok "family-cloud-alert: BUDGET_USD=99, run green since $SINCE" || bad "family-cloud-alert: $got"
}

rows_after_revert() {   # the pre-wq-451 state (K2): adults unchanged, child allowlist back, Brave back
  fail=0
  for p in "${ADULT[@]}"; do want "$p" https://example.com/ 200; want "$p" http://172.16.2.1/ 403; done
  for p in "${CHILD[@]}"; do want "$p" https://example.com/ 403; done
  want 3136 https://nl.wikipedia.org/wiki/Vulkaan 200
  wants hermes-profiel-test-kind profiel-1 https://example.com/ "403 -"
  wants hermes-profiel-1 profiel-1 https://example.com/ "200 True"
  wants hermes-profiel-4 profiel-4 https://example.com/ "200 True"
}

# ------------------------------------------------------------------ revert
NEWEST() { printf '%s\n' $WQ451_COMMITS | tail -n 1; }
REV_ORDER() { printf '%s\n' $WQ451_COMMITS | awk '{a[NR]=$0} END{for(i=NR;i>0;i--)print a[i]}'; }

applied() { # all three Kustomizations Ready and their lastAppliedRevision descends from $1
  local x rev rdy
  for x in "${KS[@]}"; do
    rev=$(k -n flux-system get ks "$x" -o jsonpath='{.status.lastAppliedRevision}' 2>/dev/null); rev="${rev##*sha1:}"
    rdy=$(k -n flux-system get ks "$x" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null)
    [ "$rdy" = True ] && git -C "$REVERT_REPO" merge-base --is-ancestor "$1" "$rev" 2>/dev/null || return 1
  done
}
reconcile_until() { # sha -> 0 when applied within ~5 min
  local i x
  for i in 1 2 3 4 5 6 7 8 9 10; do
    flux --context "$CTX" -n flux-system reconcile source git flux-system --timeout=3m >/dev/null 2>&1
    for x in "${KS[@]}"; do flux --context "$CTX" -n flux-system reconcile ks "$x" --timeout=5m >/dev/null 2>&1; done
    applied "$1" && return 0
    sleep 30
  done
  return 1
}
rollouts() {
  local d
  for d in egress-proxy searxng web-extract; do k -n "$NS" rollout status "deploy/$d" --timeout=300s >/dev/null || return 1; done
}

REVERT_STEPS() {
  echo "git -C $REVERT_REPO fetch -q origin && git -C $REVERT_REPO checkout -q --detach origin/main"
  for c in $(REV_ORDER); do echo "git -C $REVERT_REPO revert --no-edit $c"; done
  echo "(cd $REVERT_REPO && $PUSH_CMD)"
  echo "flux reconcile source git flux-system + ks ${KS[*]}, until Ready on the revert commit (<= ~5 min)"
  echo "kubectl rollout status deploy/egress-proxy, deploy/searxng, deploy/web-extract -n $NS (300s each)"
}

revert() {
  echo "REVERT: wq-451 canary RED ($1) -> automatic revert"
  [ -n "$FAKE" ] && { REVERT_STEPS | sed 's/^/  would run: /'; FAKE="${FAKE_AFTER:-$FAKE}"; return 0; }
  local c rsha
  git -C "$REVERT_REPO" fetch -q origin && git -C "$REVERT_REPO" checkout -q --detach origin/main \
    || { echo "REVERT: cannot detach at origin/main in $REVERT_REPO"; return 1; }
  for c in $(REV_ORDER); do
    git -C "$REVERT_REPO" revert --no-edit "$c" || { git -C "$REVERT_REPO" revert --abort; echo "REVERT: git revert $c failed"; return 1; }
  done
  (cd "$REVERT_REPO" && bash -c "$PUSH_CMD") || { echo "REVERT: push failed (revert commit is local in $REVERT_REPO)"; return 1; }
  rsha=$(git -C "$REVERT_REPO" rev-parse HEAD); echo "REVERT: pushed $rsha"
  reconcile_until "$rsha" || { echo "REVERT: Flux did not apply $rsha Ready"; return 1; }
  rollouts || { echo "REVERT: rollout not complete"; return 1; }
}

# ------------------------------------------------------------------ modes
run_deploy() {
  local why="canary red"
  if [ -z "$FAKE" ]; then
    if ! reconcile_until "$(NEWEST)"; then why="Flux did not apply $(NEWEST) Ready"; fail=1
    elif ! rollouts; then why="rollout not complete"; fail=1
    else rows_wq451; fi
  else rows_wq451; fi
  if [ "$fail" = 0 ]; then echo "WQ451 CANARY GREEN"; return 0; fi
  echo "WQ451 CANARY RED"
  revert "$why" || { echo "WQ451 REVERT FAILED - safe state NOT reached, act by hand"; return 3; }
  rows_after_revert
  [ "$fail" = 0 ] && echo "WQ451 REVERTED, pre-wq-451 rows GREEN" || echo "WQ451 REVERTED, post-revert rows RED - act by hand"
  return 1
}

dry_run() {
  echo "== dry run: rows and expectations (no cluster, git or flux call) =="
  GREEN=""
  for p in "${CHILD[@]}"; do GREEN+="squid $p https://example.com/=200"$'\n'
    for u in "${DENY[@]}"; do GREEN+="squid $p $u=403"$'\n'; done; done
  for p in "${ADULT[@]}"; do GREEN+="squid $p https://example.com/=200"$'\n'"squid $p http://172.16.2.1/=403"$'\n'
    GREEN+="squid $p https://text.pollinations.ai/=403"$'\n'; done
  for u in https://example.com/ https://api.search.brave.com/ http://172.16.2.1/ http://169.254.169.254/; do
    GREEN+="squid@searxng 3128 $u=403"$'\n'; done
  GREEN+="squid@web-extract 3128 https://example.com/=ERR"$'\n'
  GREEN+="scrape hermes-profiel-test-kind profiel-test-kind https://example.com/=200 True"$'\n'
  GREEN+="scrape hermes-profiel-test-kind profiel-test-kind https://text.pollinations.ai/=502 -"$'\n'
  GREEN+="scrape hermes-profiel-test-kind profiel-1 https://example.com/=403 -"$'\n'
  GREEN+="scrape hermes-profiel-test-kind profiel-test https://example.com/=403 -"$'\n'
  GREEN+="scrape hermes-profiel-test profiel-test https://example.com/=200 True"$'\n'
  GREEN+="scrape hermes-profiel-1 profiel-1 https://example.com/=200 True"$'\n'
  GREEN+="scrape hermes-profiel-4 profiel-4 https://example.com/=200 True"$'\n'
  GREEN+="searx=10 10 100 2"$'\n'"render=ok"$'\n'"brave=absent"$'\n'"log=40 4 36"$'\n'"budget=ok"
  WQ451_COMMITS="${WQ451_COMMITS:-AAAAAAA BBBBBBB}"; REVERT_REPO="${REVERT_REPO:-<revert worktree>}"
  PUSH_CMD="${PUSH_CMD:-git push -q origin HEAD:refs/heads/main}"
  # the pre-wq-451 (K2) answers the post-revert rows expect
  FAKE_AFTER=$(printf '%s\n' "$GREEN" | sed -E 's#^(squid 313[236] https://example.com/)=200#\1=403#')
  FAKE_AFTER+=$'\n'"squid 3136 https://nl.wikipedia.org/wiki/Vulkaan=200"
  echo "-- case 1: synthetic GREEN table"
  FAKE="$GREEN"; fail=0; out1=$(run_deploy); rc1=$?; echo "$out1"
  echo "-- case 2: synthetic RED (child 3133 reaches 169.254.169.254; child with adult bearer gets 200)"
  FAKE=$(printf '%s\n' "$GREEN" | sed -e 's#^squid 3133 http://169.254.169.254/=403#squid 3133 http://169.254.169.254/=200#' \
         -e 's#^scrape hermes-profiel-test-kind profiel-1 https://example.com/=403 -#scrape hermes-profiel-test-kind profiel-1 https://example.com/=200 True#')
  fail=0; out2=$(run_deploy); rc2=$?; printf '%s\n' "$out2" | grep -E '^(FAIL|REVERT|  would run|WQ451)'
  echo "-- case 3: searxng honours safesearch=0 (fewer results, overlap 40 %)"
  FAKE=$(printf '%s\n' "$GREEN" | sed 's#^searx=.*#searx=10 7 40 2#'); fail=0; out3=$(run_deploy); rc3=$?
  printf '%s\n' "$out3" | grep -E '^(FAIL|WQ451 CANARY)'
  echo "-- case 4: search port: searxng probe ERR, LAN allowed on 3128, web-extract reaches 3128"
  FAKE=$(printf '%s\n' "$GREEN" | sed -e 's#^squid@searxng 3128 https://example.com/=403#squid@searxng 3128 https://example.com/=ERR#' \
         -e 's#^squid@searxng 3128 http://172.16.2.1/=403#squid@searxng 3128 http://172.16.2.1/=200#' \
         -e 's#^squid@web-extract 3128 https://example.com/=ERR#squid@web-extract 3128 https://example.com/=403#')
  fail=0; out4=$(run_deploy); rc4=$?; printf '%s\n' "$out4" | grep -E '^(FAIL|WQ451 CANARY)'
  t=0
  [ $rc1 = 0 ] && ! grep -q '^FAIL' <<<"$out1" && grep -q 'WQ451 CANARY GREEN' <<<"$out1" && ! grep -q REVERT <<<"$out1" && t=$((t+1))
  [ $rc2 = 1 ] && [ "$(grep -c '^FAIL' <<<"$out2")" -ge 2 ] && [ "$(grep -n 'revert --no-edit BBBBBBB' <<<"$out2" | cut -d: -f1)" -lt "$(grep -n 'revert --no-edit AAAAAAA' <<<"$out2" | cut -d: -f1)" ] \
    && grep -q 'family-ai-cloud-cutover' <<<"$out2" && grep -q 'pre-wq-451 rows GREEN' <<<"$out2" && t=$((t+1))
  [ $rc3 = 1 ] && grep -q '^FAIL searxng' <<<"$out3" && t=$((t+1))
  [ $rc4 = 1 ] && [ "$(grep -c '^FAIL squid 3128' <<<"$out4")" = 3 ] && t=$((t+1))
  echo "DRY RUN SELF-TEST $t/4 (green passes without revert; red reverts newest-first + reconciles 3 ks; ss=0 leak is red; 3128 ERR/LAN/CNP is red)"
  [ $t = 4 ]
}

case "$MODE" in
  --dry-run) dry_run ;;
  --check)   rows_wq451; [ "$fail" = 0 ] && { echo "WQ451 CANARY GREEN"; exit 0; } || { echo "WQ451 CANARY RED"; exit 1; } ;;
  --deploy)  : "${WQ451_COMMITS:?set WQ451_COMMITS}" "${REVERT_REPO:?set REVERT_REPO}"
             PUSH_CMD="${PUSH_CMD:-git push -q origin HEAD:refs/heads/main}"; run_deploy; exit $? ;;
  *) echo "usage: $0 --dry-run | --check | --deploy"; exit 2 ;;
esac
