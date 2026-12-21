#!/bin/sh
# fq-flow-limit tuner (tsk-2026-12-20-144, tsk-2026-12-21-950). Idempotent: every pass makes each egress qdisc leaf
# of a physical NIC an fq with flow_limit $WANT, and does nothing when that already holds.
#   - leaf is fq with another flow_limit, or pfifo_fast (the kernel fallback): tc qdisc replace by fq. With
#     Cilium IPsec on, the bandwidth manager is off by design; default_qdisc=fq covers a boot, this covers the rest.
#     "replace ... parent", not "change ... handle": fq children made by mq have handle 0:, which change cannot address.
#   - every other qdisc (mq root, ingress, and any shaper someone chose: htb, tbf, cake, ...), children of a class
#     (parent 1:10), VLAN and virtual devices are left alone.
# ONCE=1 runs a single pass (tests). TC and TC_SHOW are overridable for the same reason.
# No dollar-brace expansion anywhere in this file: Flux post-build substitution would rewrite it.
[ -n "$WANT" ] || WANT=2000
[ -n "$INTERVAL" ] || INTERVAL=30
[ -n "$TC" ] || TC=tc

pass() {
  "$TC" qdisc show | awk '
    /^qdisc /{
      t=$2; d=""; p="root"; f=""
      for(i=1;i<=NF;i++){ if($i=="dev")d=$(i+1); if($i=="parent")p=$(i+1); if($i=="flow_limit")f=$(i+1) }
      print t, d, p, f
    }' |
  while read -r t d p f; do
    case "$d" in en*|eth*|eno*|ens*) ;; *) continue ;; esac
    case "$d" in *.*|*@*) continue ;; esac
    case "$t" in fq|pfifo_fast) ;; *) continue ;; esac
    case "$p" in root|:*) ;; *) continue ;; esac
    [ "$t $f" = "fq $WANT"p ] && continue
    "$TC" qdisc replace dev "$d" parent "$p" fq flow_limit "$WANT" && echo "set $d $p to fq flow_limit $WANT (was $t $f)"
  done
}

while true; do
  pass
  [ "$ONCE" = 1 ] && exit 0
  sleep "$INTERVAL"
done
