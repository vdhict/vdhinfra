#!/usr/bin/env bash
# chg-2026-11-28-114 push canary (Argus B10/C11, argus-prepush-20261129T054106Z). Runs AFTER Atlas pushed the branch to
# main and Flux reconciled. The push restarts open-webui (overlay), kennisdienst (env + mounts) and egress-proxy (squid
# 3135): all family-facing. Any red -> automatic revert of the chg-112/114 commits (AGR-109: tests are the gate).
#
#   chg-2026-11-28-114-push-canary.sh <evidence-file> --dry              checks now + revert REHEARSAL on the local branch
#   chg-2026-11-28-114-push-canary.sh <evidence-file>                    wait for Flux, checks; red -> prepare the revert,
#                                                                        print the exact push command (no push)
#   chg-2026-11-28-114-push-canary.sh <evidence-file> --apply-rollback   same, and on red: push the revert, flux
#                                                                        reconcile, readback
# Checks (counts, status codes, hashes only; no chat text, no token, no name):
#   A  baseline ev 02: family deployments Ready, chat /health 200 on .241/.253, kennisdienst /gezond family counts ==
#      02-kennis-base, B11 plugin shas of profiel-2/-3 unchanged
#   1  family upload/attachment canary per group owui-profiel-1..3: hack/ops/chg-2026-10-20-010-canary-probe.py in the
#      open-webui pod (synthetic account, P1-P8, deleted after), must end "RESULT ... GREEN"/exit 0
#   2  family kennis QUERY per family token (in hermes-profiel-1..3): own collection -> 200 and >= 1 fragment
#   3  egress-proxy still denies internal targets on family ports 3131 and 3133 (403)
# Revert: fresh worktree from origin/main, `git revert --no-edit <sha>` per commit newest first (no -m: no merges),
# commits = BASE..origin/main whose subject names chg-2026-11-28-112 or -114.
set -uo pipefail
EV="${1:?evidence}"; MODE="${2:-}"
case "$MODE" in --dry|""|--apply-rollback) ;; *) echo "mode --dry | (none) | --apply-rollback" >&2; exit 2;; esac
[ ! -e "$EV" ] || { echo "evidence $EV exists" >&2; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd)"; REPO="$(cd "$HERE/../.." && pwd)"
NS=family-ai
BASE=1dc79915d8b2f0385f1d4793996aa697deb4d332          # origin/main when the branch was cut
E="$REPO/ops/evidence/chg-2026-11-28-114"
KB="${KENNIS_BASE:-$E/02-kennis-base-20261129T053300Z.json}"
[ -s "$KB" ] || KB="/Users/sheijden/Code/homelab-migration/vdhinfra/ops/evidence/chg-2026-11-28-114/02-kennis-base-20261129T053300Z.json"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
RED=0
exec > >(tee "$EV") 2>&1
ok()  { echo "PASS $*"; }
bad() { echo "FAIL $*"; RED=1; }
echo "chg-2026-11-28-114 push canary ${MODE:-post-push} $STAMP"

# ---- 0. post-push: wait until Flux applied origin/main for every touched Kustomization (15 min max)
if [ "$MODE" != --dry ]; then
  git -C "$REPO" fetch -q origin main; WANT="$(git -C "$REPO" rev-parse origin/main)"
  KS=(family-ai-teamtest-tokens family-ai-kennisdienst family-ai-teamtest-hermes family-ai-open-webui family-ai-web family-ai-network-policies lldap-teamtest)
  flux -n flux-system reconcile source git flux-system >/dev/null 2>&1 || true
  END=$(( $(date +%s) + 900 )); pending=1
  while [ "$(date +%s)" -lt "$END" ]; do
    pending=0
    for k in "${KS[@]}"; do
      r="$(kubectl -n flux-system get ks "$k" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status} {.status.lastAppliedRevision}' 2>/dev/null)"
      case "$r" in "True "*"$WANT") ;; *) pending=1;; esac
    done
    [ "$pending" = 0 ] && break; sleep 20
  done
  [ "$pending" = 0 ] && ok "Flux applied ${WANT:0:8} on ${#KS[@]} Kustomizations" || bad "Flux not Ready on ${WANT:0:8} within 15 min"
  for d in open-webui kennisdienst egress-proxy; do
    kubectl -n $NS rollout status "deployment/$d" --timeout=600s >/dev/null 2>&1 && ok "rollout $d complete" || bad "rollout $d not complete"
  done
fi

# ---- A. baseline 02
for d in hermes-profiel-1 hermes-profiel-2 hermes-profiel-3 hermes-profiel-4 open-webui kennisdienst gezinsdienst egress-proxy web-extract; do
  r="$(kubectl -n $NS get deployment "$d" -o jsonpath='{.status.readyReplicas}')"; [ "$r" = 1 ] && ok "A family $d ready" || bad "A family $d ready='$r'"
done
for ip in 172.16.2.241 172.16.2.253; do
  s="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 --resolve "chat.bluejungle.net:443:$ip" https://chat.bluejungle.net/health)"
  [ "$s" = 200 ] && ok "A chat /health via $ip" || bad "A chat /health via $ip -> $s"
done
G="$(kubectl -n $NS exec deploy/kennisdienst -c app -- python3 -I -B -c 'import json,urllib.request; d=json.load(urllib.request.urlopen("http://127.0.0.1:8088/gezond")); print(json.dumps(d.get("collecties")))' 2>/dev/null)"
echo "$G" | /usr/bin/python3 -I -c '
import json,sys
c=json.load(sys.stdin) or {}; base=json.load(open(sys.argv[1]))["collecties"]
same=all(c.get(k)==v for k,v in base.items())
print(("PASS" if same else "FAIL"), "A kennis family collection counts == baseline 02 (%d collections)" % len(base))' "$KB" | tee /dev/stderr | grep -q '^FAIL' && RED=1
for spec in "hermes-profiel-2 lesstof/__init__.py 372a47adaf8cd27bdaa80c2428d0dfea9cc673759d812e702dc7fa974d7ec2ad" \
            "hermes-profiel-3 lesstof/__init__.py 372a47adaf8cd27bdaa80c2428d0dfea9cc673759d812e702dc7fa974d7ec2ad" \
            "hermes-profiel-2 model-providers/family-cloud/__init__.py 82fafe60ce93a8173f600fb095fb47a2f63ae2ca370a2d301dc6a33b09b757ae" \
            "hermes-profiel-3 model-providers/family-cloud/__init__.py baba6f5b002498da6fe88dbf11a0e6352ab2540b0c6f657202903f667772e1aa"; do
  read -r dpl f want <<<"$spec"
  got="$(kubectl -n $NS exec "deploy/$dpl" -c app -- sha256sum "/opt/data/plugins/$f" 2>/dev/null | cut -d' ' -f1)"
  [ "$got" = "$want" ] && ok "A B11 $dpl $f ${want:0:8}" || bad "A B11 $dpl $f ${got:0:8} != ${want:0:8}"
done

# ---- 1. family upload/attachment canary (existing reviewed probe), one group at a time
for n in 1 2 3; do
  out="$(kubectl -n $NS exec -i deploy/open-webui -c app -- python3 - "owui-profiel-$n" "hermes-agent-profiel-$n" \
          < "$HERE/chg-2026-10-20-010-canary-probe.py" 2>/dev/null)"; rc=$?
  echo "$out" | grep -E '^(PASS|FAIL|RESULT)' | sed "s/^/  p$n /"
  if [ "$rc" = 0 ] && ! echo "$out" | grep -q '^FAIL'; then ok "1 attachment canary owui-profiel-$n (exit 0)"; else bad "1 attachment canary owui-profiel-$n (exit $rc)"; fi
done

# ---- 2. family kennis query: own collections, status + fragment count only
KQ='import json,os,sys,urllib.request,urllib.error
for c in sys.argv[1:]:
    r=urllib.request.Request("http://kennisdienst.family-ai.svc.cluster.local:8088/v1/zoek",method="POST",
      data=json.dumps({"collectie":c,"vraag":"wat staat er in deze bron","k":3}).encode(),
      headers={"Authorization":"Bearer "+os.environ["KENNIS_TOKEN"],"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(r,timeout=60) as x: print(c, x.status, len(json.load(x).get("fragmenten") or []))
    except urllib.error.HTTPError as e: print(c, e.code, 0)
    except Exception as e: print(c, type(e).__name__, 0)'
kq() { # deploy collections...
  local d="$1"; shift
  kubectl -n $NS exec "deploy/$d" -c app -- /opt/hermes/.venv/bin/python -I -B -c "$KQ" "$@" 2>&1 \
    | while read -r c s n; do
        if [ "$s" = 200 ] && [ "${n:-0}" -ge 1 ] 2>/dev/null; then echo "PASS 2 kennis $d $c -> 200, $n fragments"; else echo "FAIL 2 kennis $d $c -> $s, ${n:-?}"; fi
      done
}
{ kq hermes-profiel-1 zeevaart; kq hermes-profiel-2 lesstof-profiel-2 huiswerk-profiel-2; kq hermes-profiel-3 lesstof-profiel-3 huiswerk-profiel-3; } \
  | tee /dev/stderr | grep -q '^FAIL' && RED=1

# ---- 3. squid still denies internal targets on family ports
SQ='import sys,urllib.request,urllib.error
port=sys.argv[1]
o=urllib.request.build_opener(urllib.request.ProxyHandler({"http":"http://egress-proxy.family-ai.svc.cluster.local:"+port}))
for u in sys.argv[2:]:
    try: print(port, u, o.open(u,timeout=15).status)
    except urllib.error.HTTPError as e: print(port, u, e.code)
    except Exception as e: print(port, u, type(e).__name__)'
for p in 3131 3133; do
  kubectl -n $NS exec deploy/web-extract -- python3 -I -B -c "$SQ" "$p" http://172.16.2.1/ http://kennisdienst.family-ai.svc.cluster.local:8088/gezond 2>&1
done | while read -r p u s; do [ "$s" = 403 ] && echo "PASS 3 squid $p denies $u" || echo "FAIL 3 squid $p $u -> $s"; done \
  | tee /dev/stderr | grep -q '^FAIL' && RED=1

echo "canary: $([ "$RED" = 0 ] && echo GREEN || echo RED)"

# ---- rollback: revert the chg-112/114 commits individually in a fresh worktree
revert_in() { # $1 = start ref; prints the worktree path on success
  local wt="${TMPDIR:-/tmp}/rb114-$STAMP-$RANDOM"
  git -C "$REPO" worktree add -q --detach "$wt" "$1" || return 1
  local shas; shas="$(git -C "$wt" log --format='%H %s' "$BASE..HEAD" | grep -E 'chg-2026-11-28-11[24]' | cut -d' ' -f1)"
  [ -n "$shas" ] || { echo "no chg-112/114 commits in $BASE..$1" >&2; return 1; }
  local s; for s in $shas; do   # git log lists newest first
    git -C "$wt" -c user.name="Sander van der Heijden" -c user.email="sheijden@vdhmini01.vdh.lan" revert --no-edit "$s" >/dev/null 2>&1 \
      || { echo "revert $s failed (conflict); worktree left at $wt" >&2; return 1; }
  done
  echo "reverted $(echo "$shas" | wc -l | tr -d ' ') commits" >&2
  echo "$wt"
}
if [ "$MODE" = --dry ]; then
  BR="$(git -C "$REPO" rev-parse HEAD)"
  wt="$(revert_in "$BR")" && {
    left="$(git -C "$wt" diff --stat "$BASE" HEAD -- kubernetes hack/family-ai | tail -1)"
    [ -z "$left" ] && ok "R rehearsal: reverting the branch commits on ${BR:0:8} restores kubernetes/ + hack/family-ai to base ${BASE:0:8}" \
                   || bad "R rehearsal: tree differs from base after revert: $left"
    git -C "$REPO" worktree remove --force "$wt" >/dev/null 2>&1 || true
  } || bad "R rehearsal: revert failed"
  echo "EXIT $RED"; exit "$RED"
fi
[ "$RED" = 0 ] && { echo "EXIT 0"; exit 0; }

echo "RED -> automatic rollback (AGR-109)"
git -C "$REPO" fetch -q origin main
wt="$(revert_in origin/main)" || { echo "ROLLBACK PREP FAILED: revert by hand, then incident"; echo "EXIT 1"; exit 1; }
PUSH="git -C $wt push origin HEAD:main"
if [ "$MODE" != --apply-rollback ]; then
  echo "revert ready in $wt; run NOW:"; echo "  $PUSH && flux -n flux-system reconcile source git flux-system && flux -n flux-system reconcile ks cluster-apps --with-source"
  echo "EXIT 1"; exit 1
fi
$PUSH && ok "R revert pushed $(git -C "$wt" rev-parse --short HEAD)" || { bad "R push failed"; echo "EXIT 1"; exit 1; }
flux -n flux-system reconcile source git flux-system >/dev/null 2>&1
for k in family-ai-open-webui family-ai-kennisdienst family-ai-web family-ai-network-policies; do
  flux -n flux-system reconcile ks "$k" --timeout=10m >/dev/null 2>&1 && ok "R reconciled $k" || bad "R reconcile $k"
done
# readback: overlay pin back to base, kennis env without teamtest, family serving
o="$(kubectl -n $NS exec deploy/open-webui -c app -- sh -c 'find / -path /proc -prune -o -path "*owui_bijlagen/__init__.py" -print 2>/dev/null | head -1 | xargs sha256sum' | cut -c1-12)"
[ "$o" = 0dcae50efdf4 ] && ok "R readback overlay owui_bijlagen back to 0dcae50e" || bad "R readback overlay $o"
kubectl -n $NS get deployment kennisdienst -o yaml | grep -q teamtest && bad "R readback kennisdienst still references teamtest" || ok "R readback kennisdienst without teamtest"
for d in hermes-profiel-1 hermes-profiel-2 hermes-profiel-3 open-webui kennisdienst egress-proxy; do
  r="$(kubectl -n $NS get deployment "$d" -o jsonpath='{.status.readyReplicas}')"; [ "$r" = 1 ] && ok "R family $d ready" || bad "R family $d ready=$r"
done
echo "rollback done; open the incident and run hack/ops/chg-2026-11-28-112-rollback.sh for leftover team objects"
echo "EXIT 1"; exit 1
