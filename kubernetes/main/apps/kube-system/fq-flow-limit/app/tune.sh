#!/bin/sh
# fq-flow-limit tuner (tsk-2026-12-20-144, tsk-2026-12-21-950). Idempotent: every pass makes each egress qdisc leaf
# of a physical NIC an fq with flow_limit $WANT, and does nothing when that already holds.
#   - leaf is fq with another flow_limit: tc qdisc change (as before)
#   - leaf is anything else (pfifo_fast, fq_codel, ...): tc qdisc replace by fq (new since 950: with Cilium IPsec
#     on, the bandwidth manager is off by design, so after a boot nothing sets fq)
#   - mq root, mqprio, noqueue, ingress, clsact, VLAN and virtual devices are left alone.
# ONCE=1 runs a single pass (tests). TC and TC_SHOW are overridable for the same reason.
# No dollar-brace expansion anywhere in this file: Flux post-build substitution would rewrite it.
[ -n "$WANT" ] || WANT=2000
[ -n "$INTERVAL" ] || INTERVAL=30
[ -n "$TC" ] || TC=tc

pass() {
  "$TC" qdisc show | awk '
    /^qdisc /{
      t=$2; h=$3; d=""; p="root"; f=""
      for(i=1;i<=NF;i++){ if($i=="dev")d=$(i+1); if($i=="parent")p=$(i+1); if($i=="flow_limit")f=$(i+1) }
      print t, h, d, p, f
    }' |
  while read -r t h d p f; do
    case "$d" in en*|eth*|eno*|ens*) ;; *) continue ;; esac
    case "$d" in *.*|*@*) continue ;; esac
    case "$t" in mq|mqprio|noqueue|ingress|clsact) continue ;; esac
    if [ "$t" = fq ]; then
      [ "$f" = "$WANT"p ] && continue
      "$TC" qdisc change dev "$d" parent "$p" handle "$h" fq flow_limit "$WANT" && echo "set $d $p flow_limit $WANT (was $f)"
    else
      "$TC" qdisc replace dev "$d" parent "$p" fq flow_limit "$WANT" && echo "replaced $t on $d $p by fq flow_limit $WANT"
    fi
  done
}

while true; do
  pass
  [ "$ONCE" = 1 ] && exit 0
  sleep "$INTERVAL"
done
