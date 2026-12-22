#!/usr/bin/env bash
# Offline test for the sweep of pqc-cilium-check.sh with a fake kubectl (no cluster needed).
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
FAILN=0
cat > "$T/kubectl" <<'K'
#!/usr/bin/env bash
case " $* " in
  *" get pod "*) [ "$FAKE_PODS" = error ] && exit 1
    python3 -I -c 'import json,sys;print(json.dumps({"items":[{"metadata":{"name":"p%d"%i},"status":{"podIP":"10.0.0.%d"%i},"spec":{"nodeName":"n%d"%i}} for i in range(int(sys.argv[1]))]}))' "$FAKE_PODS" ;;
  *" exec "*) case " $* " in *" ${FAKE_LOST:-none} "*) exit 1 ;; esac ;;
esac
K
chmod +x "$T/kubectl"
check(){ # name, pods, lost ip, wanted rc, wanted text
  local out rc
  out=$(FAKE_PODS=$2 FAKE_LOST=$3 PATH="$T:$PATH" bash "$HERE/pqc-cilium-check.sh" sweep 2>/dev/null); rc=$?
  if [ "$rc" = "$4" ] && grep -q "$5" <<<"$out"; then echo "ok   $1"; else FAILN=$((FAILN+1)); echo "FAIL $1 (rc=$rc want $4): $out"; fi
}
check "six pods, 30 pairs pass"        6     ""       0 "pairs=30 ok=30 lost=0"
check "lost pairs fail"                3     10.0.0.1 1 "pairs=6 ok=4 lost=2"
check "no pods is a failure"           0     ""       1 "tested 0 pairs"
check "one pod is a failure"           1     ""       1 "tested 0 pairs"
check "unreadable pod list is a failure" error ""     1 "tested 0 pairs"
[ "$FAILN" = 0 ] && echo "all passed" || { echo "$FAILN failed"; exit 1; }
