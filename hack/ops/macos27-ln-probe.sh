#!/bin/bash
# chg-2026-11-28-103 (wq-176, Argus G2): Local Network probe for NON-Apple binaries, run from a launchd parent.
# Grants differ between a Ghostty/tmux parent and launchd, so this script is run twice per measurement:
#   1. interactively:   hack/ops/macos27-ln-probe.sh <outfile>
#   2. as a one-shot gui/501 launchd job (hack/ops/macos27-ln-probe-oneshot.sh), which writes its own outfile.
# Read-only: TCP connects and a GET /version. Prints no secret (kubectl output is reduced to gitVersion).
# Exit 0 = all PASS; 1 = at least one FAIL. errno 65 (EHOSTUNREACH) on a non-Apple binary while nc passes = LN grant lost.
set -u
OUT=${1:?usage: $0 <outfile>}
VIP=172.16.2.240; CTL=172.16.2.1
UVPY=/Users/sheijden/.local/share/uv/python/cpython-3.14-macos-aarch64-none/bin/python3.14
KUBECTL=/Users/sheijden/.local/share/mise/installs/aqua-kubernetes-kubernetes-kubectl/1.36.2/kubectl
[ -x "$KUBECTL" ] || KUBECTL=$(ls -d /Users/sheijden/.local/share/mise/installs/aqua-kubernetes-kubernetes-kubectl/*/kubectl 2>/dev/null | tail -1)
rc=0
line() { echo "$1" >> "$OUT"; }
res() { if [ "$2" = ok ]; then line "PASS $1"; else line "FAIL $1 :: $2"; rc=1; fi; }
line "ln-probe $(date -u +%Y-%m-%dT%H:%M:%SZ) host=$(hostname -s) os=$(sw_vers -productVersion) ppid_cmd=$(ps -o comm= -p $PPID 2>/dev/null)"
# control: Apple nc, known-open port on the gateway, plus the VIP
nc -z -G 3 $CTL 443 >/dev/null 2>&1 && res "nc control $CTL:443" ok || res "nc control $CTL:443" closed
nc -z -G 3 $VIP 6443 >/dev/null 2>&1 && res "nc $VIP:6443" ok || res "nc $VIP:6443" closed
# non-Apple uv python, direct on-link connect
r=$("$UVPY" -I -c "import socket
try:
  socket.create_connection(('$VIP',6443),3).close(); print('ok')
except OSError as e: print('errno=%s %s'%(e.errno,e.strerror))" 2>&1 | tail -1)
res "uvpy $VIP:6443" "$r"
# non-Apple mise kubectl, DIRECT to the VIP (not the relay context)
v=$("$KUBECTL" --context admin@vdhinfra --request-timeout=5s get --raw /version 2>&1)
g=$(printf '%s' "$v" | grep -o '"gitVersion": *"[^"]*"' | head -1)
[ -n "$g" ] && res "mise kubectl direct ($g)" ok || res "mise kubectl direct" "$(printf '%s' "$v" | grep -o 'no route to host\|i/o timeout\|connection refused\|host is down' | head -1)"
# relay path (Apple python k8s-local-relay) as the degrade path
v=$("$KUBECTL" --context admin@vdhinfra-local --request-timeout=5s get --raw /version 2>&1)
printf '%s' "$v" | grep -q gitVersion && res "mise kubectl via relay 127.0.0.1:16443" ok || res "mise kubectl via relay" "no version"
line "rc=$rc"
exit $rc
