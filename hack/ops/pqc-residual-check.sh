#!/usr/bin/env bash
# PQC spoor B (tsk-2026-12-20-111): read-only check of the inner cluster paths and their residuals. Prints counts and
# verdicts only, never key material (xfrm output is reduced to counts and algorithm names). No cluster writes.
#   pqc-residual-check.sh            run all four checks (Cilium IPsec, ESP pairs, Ceph msgr2 secure, Envoy backends)
# Env: KUBECTL (default kubectl), PQC_STATE (xfrm error baseline file), PQC_ACCEPTED (accepted residual list).
# Exit 0 PASS, 1 FAIL. xfrm error growth is reported as a WARN only (cause unmeasured, see design doc).
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
K=${KUBECTL:-kubectl}
ACC=${PQC_ACCEPTED:-$HERE/pqc-residual-accepted.tsv}
STATE=${PQC_STATE:-${XDG_STATE_HOME:-$HOME/.local/state}/pqc-residual/xfrm.tsv}
FAIL=0
say(){ echo "$(date -u +%H:%M:%SZ) $*"; }
bad(){ say "FAIL $*"; FAIL=1; }
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT

# 1 + 2: Cilium IPsec on every node, errors, and ESP states for every node pair
READY=$($K -n kube-system get ds cilium -o jsonpath='{.status.numberReady}/{.status.desiredNumberScheduled}')
say "cilium ds ready=$READY"; if [ "${READY%/*}" != "${READY#*/}" ] || [ "${READY%/*}" = 0 ]; then bad "cilium not fully ready"; fi
N=${READY#*/}; mkdir -p "$(dirname "$STATE")"; : > "$TMP/xfrm.new"; : > "$TMP/nodes"
for P in $($K -n kube-system get pod -l k8s-app=cilium -o name); do
  NODE=$($K -n kube-system get "$P" -o jsonpath='{.spec.nodeName}')
  [ -n "$NODE" ] && echo "$NODE" >> "$TMP/nodes"
  S=$($K -n kube-system exec "$P" -c cilium-agent -- cilium-dbg encrypt status 2>/dev/null)
  MODE=$(echo "$S" | awk '/^Encryption:/{print $2}')
  SP=$($K -n kube-system exec "$P" -c cilium-agent -- cat /proc/net/xfrm_stat 2>/dev/null | awk '$1=="XfrmInStateProtoError"{print $2}')
  # state count and algorithms only; the key column is dropped before anything is counted
  ST=$($K -n kube-system exec "$P" -c cilium-agent -- ip xfrm state 2>/dev/null | awk '/^src /{n++} /aead /{a[$2]++} END{for(k in a) printf "%s=%d ",k,a[k]; print "states=" n+0}')
  NST=${ST##*states=}
  say "$NODE encryption=$MODE state_proto_errors=${SP:-?} esp-states=$NST algos=[${ST%states=*}]"
  [ "$MODE" = IPsec ] || bad "$NODE encryption is [$MODE]"
  [ "${NST:-0}" -ge $((2*(N-1))) ] || bad "$NODE has $NST ESP states, expected at least $((2*(N-1)))"
  case "$ST" in *"rfc4106(gcm(aes))="*) ;; *) bad "$NODE no rfc4106(gcm(aes)) states";; esac
  printf '%s\t%s\n' "$NODE" "${SP:-0}" >> "$TMP/xfrm.new"
  OLD=$(awk -F'\t' -v n="$NODE" '$1==n{print $2}' "$STATE" 2>/dev/null)
  [ -n "$OLD" ] && [ "${SP:-0}" -gt "$OLD" ] && say "WARN $NODE state_proto_errors grew $OLD -> $SP since the last run (cause unmeasured)"
done
# a failed or short pod list must not pass: every node the daemonset schedules has to be checked
CHECKED=$(sort -u "$TMP/nodes" | grep -c .)
[ "$CHECKED" = "$N" ] || bad "checked $CHECKED of ${N:-unknown} nodes for IPsec"
mv "$TMP/xfrm.new" "$STATE"

# 3: Ceph msgr2 secure (global config)
CFG=$($K -n rook-ceph exec deploy/rook-ceph-tools -- ceph config dump 2>/dev/null | awk '/ms_(service|client|cluster)_mode|ms_mon_(service|client|cluster)_mode/{print $3"="$4}' | sort)
say "ceph modes: $(echo "$CFG" | tr '\n' ' ')"
[ "$(echo "$CFG" | grep -c '=secure$')" = 6 ] || bad "ceph ms modes are not all secure (need 6 options = secure)"

# 4: Envoy backends outside pod IPsec
for r in httproute:httproute svc:svc endpointslices:endpointslices.discovery.k8s.io pods:pods nodes:nodes btp:backendtlspolicies.gateway.networking.k8s.io; do
  $K get "${r#*:}" -A -o json > "$TMP/${r%%:*}.json" 2>/dev/null || bad "cannot read ${r#*:}"
done
python3 -I "$HERE/pqc-residual-inventory.py" "$TMP" "$ACC" | sed 's/^/  /'; [ "${PIPESTATUS[0]}" = 0 ] || bad "backend inventory has non-accepted residuals"
if [ $FAIL = 0 ]; then say "RESULT PASS"; else say "RESULT FAIL"; fi; exit $FAIL
