#!/usr/bin/env bash
# tsk-2026-12-20-506 fallback (d): apply default accept plus port rules to ONE node in Talos try mode, check, auto-revert.
# usage (from ~/Code/homelab-migration/vdhinfra, mise env loaded):
#   hack/ops/tsk-2026-12-20-506-hostfw/hostfw-try.sh <node-ip> controlplane|worker --chg chg-YYYY-MM-DD-NNN --r2-done [--timeout 10m] [--dry-run]
# Order of use (design section 6): node02 (172.16.2.82) first, then the other workers, control planes last, one per run.
# Refuses: ops lock cluster-track-f held, inside a frozen window, without --r2-done (audit finished, Argus 9 condition),
# or when the node is not a known cluster address. Nothing is persisted: when the try timer ends the node reverts by itself.
# Pass = chain present, talosctl from here answers, node Ready, Ceph HEALTH_OK, and NO XfrmIn* counter and no cilium
# Errors line rises faster in the verify window than in an equal control window taken before (baseline is noisy: Argus 9, finding 5).
# Output: counts and fixed fields only.
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
NODE="${1:-}"; ROLE="${2:-}"; shift 2 2>/dev/null || true
CHG=""; R2=0; TIMEOUT=10m; DRY=0
while [ $# -gt 0 ]; do case "$1" in
  --chg) CHG="$2"; shift 2;; --r2-done) R2=1; shift;; --timeout) TIMEOUT="$2"; shift 2;; --dry-run) DRY=1; shift;;
  *) echo "unknown arg $1" >&2; exit 2;; esac; done
NODES="172.16.2.81 172.16.2.82 172.16.2.83 172.16.2.84 172.16.2.85 172.16.2.86"
case " $NODES " in *" $NODE "*) ;; *) echo "refused: $NODE is not a cluster node" >&2; exit 2;; esac
case "$ROLE" in controlplane|worker) ;; *) echo "refused: role must be controlplane or worker" >&2; exit 2;; esac
[ -n "$CHG" ] || { echo "refused: --chg required (one change line per step)" >&2; exit 2; }
[ "$R2" = 1 ] || { echo "refused: --r2-done required (R2 audit finished)" >&2; exit 3; }
command -v talosctl >/dev/null && command -v kubectl >/dev/null || { echo "refused: load mise env (talosctl, kubectl)" >&2; exit 2; }
if ./ops/ops lock list 2>/dev/null | grep -q '^cluster-track-f '; then echo "refused: ops lock cluster-track-f held" >&2; exit 3; fi
NOW=$(date +%Y%m%d%H%M)
# frozen windows, local time: until 14:00 on 2026-12-21 (F3.0 day, open-search, Postgres switchover) and F3.0 night 2026-12-22 01:00-04:00
if { [ "$NOW" -ge 202612210000 ] && [ "$NOW" -lt 202612211400 ]; } || { [ "$NOW" -ge 202612220100 ] && [ "$NOW" -lt 202612220400 ]; }; then
  [ "${HOSTFW_IGNORE_WINDOW:-0}" = 1 ] || { echo "refused: inside a frozen window (set HOSTFW_IGNORE_WINDOW=1 only with a reason on the change line)" >&2; exit 3; }
fi
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT; chmod 700 "$TMP"
cat "$HERE/fw-common.yaml" "$HERE/fw-$ROLE.yaml" > "$TMP/patch.yaml"
[ "$DRY" = 1 ] && { echo "dry-run: would apply $(grep -c '^kind:' "$TMP/patch.yaml") documents to $NODE ($ROLE) in try mode, timeout $TIMEOUT"; talosctl -n "$NODE" patch machineconfig --dry-run --patch @"$TMP/patch.yaml" >/dev/null && echo "dry-run: patch renders"; exit 0; }

snap() { # snap <file>: node counter-name value, then cilium Errors lines
  : > "$1"
  for n in $NODES; do talosctl -n "$n" read /proc/net/xfrm_stat 2>/dev/null | awk -v n="$n" '{print n, $1, $2}' >> "$1"; done
  for p in $(kubectl -n kube-system get pods -l k8s-app=cilium -o name); do
    echo "$p errors $(kubectl -n kube-system exec "$p" -c cilium-agent -- cilium-dbg encrypt status 2>/dev/null | awk '/Errors/{print $2}')" >> "$1"; done; }
rise() { # rise <before> <after>: lines "key delta" for every counter that grew
  join -j1 <(awk '{print $1"|"$2, $3}' "$1" | sort) <(awk '{print $1"|"$2, $3}' "$2" | sort) | awk '$3>$2{print $1, $3-$2}'; }
health() { # prints failures, empty = healthy
  talosctl -n "$NODE" get nftableschain ingress >/dev/null 2>&1 || echo "no ingress chain on $NODE"
  talosctl -n "$NODE" version >/dev/null 2>&1 || echo "talosctl to $NODE fails"
  kubectl get nodes --no-headers | awk '$2!="Ready"{print "node not Ready: "$1}'
  kubectl -n rook-ceph exec deploy/rook-ceph-tools -- ceph health 2>/dev/null | grep -q HEALTH_OK || echo "ceph not HEALTH_OK"; }

W=60
[ -z "$(health | grep -v 'no ingress chain')" ] || { echo "refused: cluster not healthy before start"; health; exit 3; }
snap "$TMP/s0"; sleep $W; snap "$TMP/s1"
talosctl -n "$NODE" patch machineconfig --mode=try --timeout "$TIMEOUT" --patch @"$TMP/patch.yaml" || { echo "apply failed (nothing to revert)"; exit 1; }
DEADLINE=$(date -u -v+10M +%H:%M 2>/dev/null || date -u -d '+10 min' +%H:%M)
echo "$CHG applied to $NODE ($ROLE) in try mode, auto-revert about $DEADLINE UTC"
sleep "$W"; FAIL="$(health)"; snap "$TMP/s2"
CTRL="$(rise "$TMP/s0" "$TMP/s1" | sort)"; AFTER="$(rise "$TMP/s1" "$TMP/s2" | sort)"
WORSE="$(join -a2 -e0 -o 2.1,2.2,1.2 <(echo "$CTRL") <(echo "$AFTER") 2>/dev/null | awk '$2>$3{print $1" after="$2" control="$3}')"
echo "control-window rising counters: $(echo -n "$CTRL" | grep -c .)  verify-window rising counters: $(echo -n "$AFTER" | grep -c .)"
if [ -z "$FAIL" ] && [ -z "$WORSE" ]; then
  echo "PASS (try mode). Not persisted: it reverts at $DEADLINE UTC. To keep it: add the same documents to patches/ and run apply-node, then re-check."
else
  echo "FAIL: $FAIL $WORSE"; echo "nothing was persisted: the node reverts by itself at $DEADLINE UTC"; exit 1
fi
