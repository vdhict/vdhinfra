#!/bin/bash
# chg-2026-11-28-103 (wq-176, Argus G1+G5): probe the Mini's inbound paths FROM ANOTHER HOST (the Studio, ssh alias
# studio-host), with a known-open control port, using nc -z only (never bash /dev/tcp: it reports every port closed
# under macOS Local Network privacy). Read-only.   usage: macos27-offhost-probe.sh <outfile>
# Pass = every line PASS. A FAIL on a Mini port while the control passes = the Mini side (sshd, listener, LN inbound).
# A FAIL on the control too = the probe host or network, not the Mini: re-run from another host before concluding.
set -u
OUT=${1:?usage: $0 <outfile>}
MINI=172.16.2.201; CTL=172.16.2.1
ssh -o ConnectTimeout=10 -o BatchMode=yes studio-host "MINI=$MINI CTL=$CTL bash -s" > "$OUT" 2>&1 <<'EOF'
p() { nc -z -G 3 "$1" "$2" >/dev/null 2>&1 && echo "PASS $3 $1:$2" || echo "FAIL $3 $1:$2"; }
echo "offhost-probe $(date -u +%Y-%m-%dT%H:%M:%SZ) from=$(hostname -s)"
p "$CTL" 443 "control(udm)"
p "$MINI" 22 "sshd/Remote Login"
p "$MINI" 9877 "alert-cards"
p "$MINI" 9100 "node-exporter-lan"
# Remote Login end to end: a real login with the existing Studio->Mini key (no new key), command = hostname
h=$(ssh -n -o ConnectTimeout=8 -o BatchMode=yes -o StrictHostKeyChecking=yes mini-host hostname 2>/dev/null)
[ "$h" = vdhmini01 ] && echo "PASS ssh login studio->mini ($h)" || echo "FAIL ssh login studio->mini"
EOF
grep -q '^FAIL' "$OUT" && exit 1 || exit 0
