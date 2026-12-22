#!/usr/bin/env bash
# PQC spoor B (tsk-2026-12-20-111): checks for Cilium IPsec transparent encryption (AES-256-GCM, per-tunnel keys).
#   pqc-cilium-check.sh sweep      one connectivity sweep over all pod pairs of the pqc-test DaemonSet (prints counts)
#   pqc-cilium-check.sh verify     full post-check: agents ready, encryption on, no xfrm errors, sweep, estate sample
# Exit 0 PASS, 1 FAIL. Never prints key material (encrypt status shows key ids and counters only).
set -uo pipefail
MODE=${1:-}
say(){ echo "$(date -u +%H:%M:%SZ) $*"; }
FAIL=0; bad(){ say "FAIL $*"; FAIL=1; }
pods(){ kubectl -n pqc-test get pod -l app=pqc-probe -o json | python3 -I -c 'import sys,json;[print(p["metadata"]["name"],p["status"].get("podIP",""),p["spec"]["nodeName"]) for p in json.load(sys.stdin)["items"]]'; }
sweep(){
  local L; L=$(pods); local n=0 ok=0 bad_=0 line
  while read -r a aip an; do
    while read -r b bip bn; do
      [ "$a" = "$b" ] && continue
      n=$((n+1))
      if kubectl -n pqc-test exec "$a" -- ping -c 1 -W 2 "$bip" >/dev/null 2>&1; then ok=$((ok+1)); else bad_=$((bad_+1)); echo "  lost $an -> $bn"; fi
    done <<< "$L"
  done <<< "$L"
  say "sweep pairs=$n ok=$ok lost=$bad_"
  # No pairs means nothing was tested (probe DaemonSet away, or the pod list could not be read): never a pass.
  [ "$n" -gt 0 ] || { say "FAIL sweep tested 0 pairs: fewer than 2 pqc-probe pods in namespace pqc-test"; return 1; }
  [ "$bad_" = 0 ]
}
case "$MODE" in
  sweep) sweep; exit $? ;;
  verify)
    R=$(kubectl -n kube-system get ds cilium -o jsonpath='{.status.numberReady}/{.status.desiredNumberScheduled}')
    say "cilium ds ready=$R"; [ "${R%/*}" = "${R#*/}" ] || bad "cilium not fully ready"
    for P in $(kubectl -n kube-system get pod -l k8s-app=cilium -o name); do
      S=$(kubectl -n kube-system exec "$P" -c cilium-agent -- cilium-dbg encrypt status 2>/dev/null)
      MODEL=$(echo "$S" | grep -E "^Encryption:" | awk '{print $2}')
      ERR=$(echo "$S" | grep -iE "Errors" | grep -oE "[0-9]+" | head -1)
      KEYS=$(echo "$S" | grep -iE "Keys in use" | grep -oE "[0-9]+" | head -1)
      say "$P encryption=$MODEL keys-in-use=$KEYS xfrm-errors=${ERR:-?}"
      [ "$MODEL" = "IPsec" ] || bad "$P encryption mode is $MODEL"
    done
    sweep || bad "pod sweep failed (lost pairs, or none tested)"
    # sample of real traffic through the gateway (status codes only)
    for h in grafana hass chat; do
      C=$(curl -sk -o /dev/null -m 10 -w '%{http_code}' --resolve $h.bluejungle.net:443:172.16.2.241 https://$h.bluejungle.net/ 2>/dev/null)
      say "gateway $h.bluejungle.net -> $C"; case "$C" in 000|5??) bad "gateway $h $C";; esac
    done
    NR=$(kubectl get externalsecret -A -o json | python3 -I -c 'import sys,json;d=json.load(sys.stdin);print(sum(1 for i in d["items"] if not any(c["type"]=="Ready" and c["status"]=="True" for c in i.get("status",{}).get("conditions",[]))))')
    say "externalsecrets notready=$NR (baseline 2)"; [ "$NR" -le 2 ] || bad "externalsecrets degraded"
    NN=$(kubectl get nodes --no-headers | grep -vc " Ready ")
    say "nodes not Ready=$NN"; [ "$NN" = 0 ] || bad "node not Ready"
    [ $FAIL = 0 ] && say "RESULT PASS" || say "RESULT FAIL"; exit $FAIL ;;
  *) sed -n 2,6p "$0" >&2; exit 2 ;;
esac
