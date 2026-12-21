#!/bin/sh
# Unit test of the fq-flow-limit tuner logic with a fake tc (no root, no NIC). Run: sh hack/ci/test_fq_flow_limit.sh
set -eu
here=$(cd "$(dirname "$0")" && pwd)
script="$here/../../kubernetes/main/apps/kube-system/fq-flow-limit/app/tune.sh"
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
fail=0

# $1 name, $2 fixture (tc qdisc show output), $3 expected calls file content
run() {
  printf '%s\n' "$2" > "$tmp/show"; : > "$tmp/calls"
  cat > "$tmp/tc" <<'TC'
#!/bin/sh
if [ "$1 $2" = "qdisc show" ]; then cat "$TMPD/show"; else echo "$*" >> "$TMPD/calls"; fi
TC
  chmod +x "$tmp/tc"
  TMPD="$tmp" TC="$tmp/tc" ONCE=1 sh "$script" > /dev/null
  if [ "$(cat "$tmp/calls")" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1"; echo "--- got"; cat "$tmp/calls"; fail=1; fi
}

run "pfifo_fast leaves under mq are replaced by fq" \
'qdisc mq 0: dev enp89s0 root
qdisc pfifo_fast 0: dev enp89s0 parent :2 bands 3 priomap 1 2 2 2 1 2 0 0 1 1 1 1 1 1 1 1
qdisc pfifo_fast 0: dev enp89s0 parent :1 bands 3 priomap 1 2 2 2 1 2 0 0 1 1 1 1 1 1 1 1' \
'qdisc replace dev enp89s0 parent :2 fq flow_limit 2000
qdisc replace dev enp89s0 parent :1 fq flow_limit 2000'

run "fq with default flow_limit is changed, fq at want is left" \
'qdisc mq 0: dev enp89s0 root
qdisc fq 8001: dev enp89s0 parent :1 limit 10000p flow_limit 100p buckets 1024
qdisc fq 8002: dev enp89s0 parent :2 limit 10000p flow_limit 2000p buckets 1024' \
'qdisc replace dev enp89s0 parent :1 fq flow_limit 2000'

run "already tuned: no call (idempotent)" \
'qdisc mq 0: dev enp89s0 root
qdisc fq 8001: dev enp89s0 parent :1 limit 10000p flow_limit 2000p buckets 1024' ''

run "single-queue NIC with pfifo_fast at root is replaced at root" \
'qdisc pfifo_fast 0: dev eth0 root refcnt 2 bands 3 priomap 1 2 2 2 1 2 0 0 1 1 1 1 1 1 1 1' \
'qdisc replace dev eth0 parent root fq flow_limit 2000'

run "virtual, VLAN, lo and ingress qdiscs are never touched" \
'qdisc noqueue 0: dev lo root refcnt 2
qdisc pfifo_fast 0: dev lxc1234 root refcnt 2 bands 3
qdisc pfifo_fast 0: dev enp89s0.60 root refcnt 2 bands 3
qdisc mq 0: dev enp89s0 root
qdisc ingress ffff: dev enp89s0 parent ffff:fff1 ----------------
qdisc clsact ffff: dev enp89s0 parent ffff:fff1' ''

run "fq child of mq with handle 0: is replaced by parent" \
'qdisc mq 0: dev enp89s0 root
qdisc fq 0: dev enp89s0 parent :1 limit 10000p flow_limit 100p buckets 1024' \
'qdisc replace dev enp89s0 parent :1 fq flow_limit 2000'

run "a chosen shaper and its children are never touched" \
'qdisc htb 1: dev eth0 root refcnt 2 r2q 10
qdisc pfifo_fast 0: dev eth0 parent 1:10 bands 3
qdisc cake 8003: dev enp89s0 root
qdisc fq_codel 0: dev eno1 parent :1 limit 10240p' ''

exit $fail
