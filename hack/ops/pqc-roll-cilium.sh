#!/bin/bash
# runs on the Mini, detached. Pushes the commit in $REPO (already committed on main), watches, verifies, reverts on failure.
export PATH=/opt/homebrew/bin:$PATH
REPO=${REPO:-$HOME/pqc-b}
cd ~/Code/homelab-migration/vdhinfra && eval "$(mise env -s bash 2>/dev/null)"; export PATH=/opt/homebrew/bin:$PATH
SW=/tmp/pqc-sweep.log; : > $SW
( while [ -f /tmp/pqc-sweep.run ]; do bash $REPO/hack/ops/pqc-cilium-check.sh sweep 2>&1 | grep -E "sweep|lost" | tr '\n' ' ' >> $SW; echo >> $SW; sleep 3; done ) &
touch /tmp/pqc-sweep.run
cd $REPO
# the commit to undo on failure is the one that touches the cilium helmrelease, not necessarily HEAD
SHA=$(git log -1 --format=%H -- kubernetes/main/apps/kube-system/cilium/app/helmrelease.yaml); echo "$(date -u +%T) pushing, encryption commit ${SHA:0:8}"
push(){ for i in 1 2 3; do git fetch -q origin && git rebase origin/main >/dev/null 2>&1; if $REPO/hack/ops/gh-app-push.sh $REPO push origin main | tee /dev/stderr | grep -q "git exit 0"; then return 0; fi; sleep 5; done; return 1; }
push 2>&1 | tail -2
SHA=$(git log -1 --format=%H -- kubernetes/main/apps/kube-system/cilium/app/helmrelease.yaml)  # rebase may have rewritten it
cd ~/Code/homelab-migration/vdhinfra
flux reconcile source git flux-system 2>&1 | tail -1
flux reconcile hr cilium -n kube-system --with-source 2>&1 | tail -2 &
sleep 5
echo "$(date -u +%T) waiting for agent roll"
T0=$(date +%s); OK=0
while [ $(( $(date +%s) - T0 )) -lt 1200 ]; do
  sleep 15
  R=$(kubectl -n kube-system get ds cilium -o jsonpath='{.status.updatedNumberScheduled}/{.status.numberReady}/{.status.desiredNumberScheduled}')
  H=$(kubectl -n kube-system get hr cilium -o jsonpath='{.status.conditions[0].reason}')
  echo "$(date -u +%T) ds updated/ready/desired=$R hr=$H"
  U=${R%%/*}; REST=${R#*/}; RD=${REST%/*}; D=${REST#*/}
  if [ "$U" = "$D" ] && [ "$RD" = "$D" ] && [ "$H" = "UpgradeSucceeded" ]; then OK=1; break; fi
done
echo "$(date -u +%T) roll finished ok=$OK; settling 90s"
sleep 90
bash $REPO/hack/ops/pqc-cilium-check.sh verify; RC=$?
[ $OK = 1 ] || RC=1
echo "$(date -u +%T) verify rc=$RC"
if [ $RC != 0 ]; then
  echo "ROLLING BACK"
  cd $REPO && git revert --no-edit $SHA >/dev/null 2>&1 && push 2>&1 | tail -1
  cd ~/Code/homelab-migration/vdhinfra
  flux reconcile source git flux-system 2>&1 | tail -1; flux reconcile hr cilium -n kube-system --with-source 2>&1 | tail -1
  kubectl -n kube-system rollout status ds/cilium --timeout=900s | tail -1
  echo "$(date -u +%T) rollback done"
fi
rm -f /tmp/pqc-sweep.run
echo "DONE rc=$RC"
