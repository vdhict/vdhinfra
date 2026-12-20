#!/bin/bash
# runs on the Mini, detached, from a copy OUTSIDE the checkout (a revert removes the repo copies).
# $REPO is on branch main with the encryption commit pinned in $SHA. Failure: git revert of exactly $SHA + config cleanup.
# usage: SHA=<commit> pqc-roll-ceph.sh ; exit 0 only when verify passed with encryption on
export PATH=/opt/homebrew/bin:$PATH
REPO=${REPO:-$HOME/pqc-b}; RUN=$(cd "$(dirname "$0")" && pwd)
[ -n "$SHA" ] || { echo "SHA not set"; exit 9; }
cd ~/Code/homelab-migration/vdhinfra && eval "$(mise env -s bash 2>/dev/null)"; export PATH=/opt/homebrew/bin:$PATH
TO="timeout 90"; T="$TO kubectl -n rook-ceph exec deploy/rook-ceph-tools --"
log(){ echo "$(date -u +%T) $*"; }
push(){ cd $REPO || return 1; for i in 1 2 3; do
    git fetch -q origin && git merge -q --no-edit origin/main >/dev/null 2>&1 || { log "fetch/merge failed"; return 1; }
    if $REPO/hack/ops/gh-app-push.sh $REPO push origin HEAD:main | tee /dev/stderr | grep -q "git exit 0"; then return 0; fi
    sleep 5; done; return 1; }
reconcile(){ cd ~/Code/homelab-migration/vdhinfra; $TO flux reconcile source git flux-system 2>&1 | tail -1; $TO flux reconcile ks cluster-apps -n flux-system 2>&1 | tail -1; $TO flux reconcile hr rook-ceph-cluster -n rook-ceph --with-source 2>&1 | tail -1; }
modes(){ # $1 on|off: every daemon runs with the wanted mode (running config), not just the CR spec
  for d in mon.a mon.b mon.c osd.0 osd.1 osd.2 mds.ceph-filesystem-a mds.ceph-filesystem-b; do
    v=$($T ceph config show $d ms_service_mode 2>/dev/null | head -1)
    if [ $1 = on ]; then [ "$v" = secure ] || return 1; else [ "$v" != secure ] || return 1; fi
  done; return 0; }
settle(){ # $1 = on|off, $2 = max seconds; the live spec must show the wanted state first
  local t0=$(date +%s)
  while [ $(( $(date +%s) - t0 )) -lt $2 ]; do
    sleep 20
    EN=$($TO kubectl -n rook-ceph get cephcluster rook-ceph -o jsonpath='{.spec.network.connections.encryption.enabled}')
    P=$($TO kubectl -n rook-ceph get cephcluster rook-ceph -o jsonpath='{.status.phase}'); HH=$($T ceph health 2>/dev/null | head -1)
    NR=$($TO kubectl -n rook-ceph get pods --no-headers | awk '$3!="Completed" {split($2,a,"/"); if (a[1]!=a[2] || $3!="Running") n++} END{print n+0}')
    log "spec.encryption=$EN cephcluster=$P health=$HH rook-pods-not-ready=$NR"
    WANT=true; [ $1 = off ] && WANT=""
    if [ "$1" = on ]; then [ "$EN" = true ] || continue; else [ "$EN" != true ] || continue; fi
    modes $1 || { log "daemons not yet on the wanted modes"; continue; }
    [ "$P" = Ready ] && [ "$HH" = HEALTH_OK ] && [ "$NR" = 0 ] && return 0
  done; return 1; }
bash $RUN/pqc-ceph-check.sh snapshot || { log "snapshot failed, nothing changed"; exit 2; }
log "pushing encryption commit ${SHA:0:8}"
push 2>&1 | tail -2; git -C $REPO fetch -q origin; git -C $REPO merge-base --is-ancestor $SHA origin/main || { log "push did not land, nothing changed"; exit 2; }
reconcile
sleep 30
settle on 1500; OK=$?
log "settle ok=$((1-OK))"; sleep 60
bash $RUN/pqc-ceph-check.sh verify on; RC=$?
[ $OK = 0 ] || RC=1
log "verify rc=$RC"
if [ $RC != 0 ]; then
  log "ROLLING BACK"; RB=0
  cd $REPO && git revert --no-edit $SHA >/dev/null 2>&1 || { log "revert failed"; RB=1; }
  [ $RB = 0 ] && { push 2>&1 | tail -1; git fetch -q origin; git diff --quiet origin/main -- kubernetes/main/apps/rook-ceph/rook-ceph-cluster/app/helmrelease.yaml || { log "rollback push not landed"; RB=1; }; }
  reconcile; sleep 120
  # fast path: remove any secure-only value from the config database, whatever Rook did or did not do
  for o in ms_service_mode ms_cluster_mode ms_client_mode ms_mon_service_mode ms_mon_cluster_mode ms_mon_client_mode; do $T ceph config rm global $o >/dev/null 2>&1; done
  settle off 1500; S=$?; log "rollback settle rc=$S"
  bash $RUN/pqc-ceph-check.sh verify off; V=$?; log "rollback verify rc=$V"
  [ $RB = 0 ] && [ $S = 0 ] && [ $V = 0 ] && log "rollback done and verified" || log "ROLLBACK NOT CLEAN: look at the cluster"
  echo "DONE rc=$RC (rolled back)"; exit 1
fi
echo "DONE rc=0"; exit 0
