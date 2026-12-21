#!/usr/bin/env bash
# Canary + rollback for the network-ups-tools image swap (tsk-2026-12-21-120), retry after the
# Permission denied on ups.conf fix (start.sh chmod 0640 / chgrp nut). Alert UpsMonitoringNoData is live.
# Usage: chg-2026-12-21-nut-swap-canary.sh <repo> <sha-of-swap-commit>
# Pushes <sha> to main and deploy, waits up to 6 min for: pod Ready on the new image, upsc ups.status=OL,
# nut-exporter metrics with the OL flag. Any failure: git revert of <sha>, push, reconcile, wait for the old
# image again, exit 1. Prints no secrets.
set -u
REPO=${1:?repo}; SHA=${2:?sha}
export PATH=$PATH:$HOME/.local/share/mise/shims
cd "$REPO" || exit 2
K="kubectl -n observability"
push(){ ./hack/ops/gh-app-push.sh "$REPO" push origin "$1:refs/heads/main" | tail -1; ./hack/ops/gh-app-push.sh "$REPO" push origin "$1:refs/heads/deploy" | tail -1; }
recon(){ flux reconcile source git flux-system >/dev/null 2>&1; flux reconcile hr network-ups-tools -n observability --force --timeout=4m 2>&1 | tail -1; }
check(){ # new image, Ready, upsc OL, exporter sees OL
  img=$($K get pod -l app.kubernetes.io/name=network-ups-tools -o jsonpath='{.items[0].spec.containers[0].image}' 2>/dev/null)
  case "$img" in *$1*) ;; *) return 1;; esac
  $K get pod -l app.kubernetes.io/name=network-ups-tools -o jsonpath='{.items[0].status.containerStatuses[0].ready}' | grep -q true || return 1
  st=$($K exec deploy/network-ups-tools -- upsc kubernetes@localhost ups.status 2>/dev/null); echo "upsc ups.status=$st"
  case "$st" in OL*) ;; *) return 1;; esac
  $K exec deploy/nut-exporter -- wget -qO- "http://localhost:9199/ups_metrics?server=network-ups-tools.observability.svc.cluster.local" 2>/dev/null | grep -q 'flag="OL"} 1' || return 1
}
echo "$(date -u +%T) push swap $SHA"; git cat-file -e "$SHA" || exit 2
push "$SHA"; recon
ok=0; for i in $(seq 1 24); do if check instantlinux; then ok=1; break; fi; sleep 15; done
if [ $ok = 1 ]; then echo "CANARY OK $(date -u +%T)"; exit 0; fi
echo "CANARY FAILED, rolling back $(date -u +%T)"
git fetch -q origin; git checkout -q --detach origin/main; git revert --no-edit "$SHA" >/dev/null && push HEAD
recon
for i in $(seq 1 24); do if check jr0dd; then echo "ROLLBACK OK $(date -u +%T)"; exit 1; fi; sleep 15; done
echo "ROLLBACK NOT CONFIRMED"; exit 3
