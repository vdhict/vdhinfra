#!/bin/zsh
# chg-2026-12-01-003: point ONE Studio Ollama launchd job at a versioned runtime dir and restart only that job.
# Run ON the Studio as the login user. Usage: ollama-flip.sh bench|household v0.40.19|v0.34.0
# Rollback = the same script with v0.34.0. Backs up the plist (timestamped, never overwritten). Prints no env values.
set -eu
case "$1" in
  bench)     L=com.sander.pka-local-bench-ollama; R=$HOME/local-bench/runtime; P=11435 ;;
  household) L=com.sander.pka-household-ollama;   R=$HOME/household-ai/runtime/ollama; P=11434 ;;
  *) echo "usage: $0 bench|household vX.Y.Z"; exit 2 ;;
esac
V="$2"; F=$HOME/Library/LaunchAgents/$L.plist; B="$R/$V/ollama"
[ -x "$B" ] || { echo "FAIL no binary $B"; exit 2; }
codesign --verify --strict "$B" || { echo "FAIL codesign $B"; exit 2; }
codesign -dv "$B" 2>&1 | grep -q 'TeamIdentifier=3MU9H2V9Y9' || { echo "FAIL team id $B"; exit 2; }
ts=$(date -u +%Y%m%dT%H%M%SZ); mkdir -p $HOME/.plist-backups; cp -p "$F" "$HOME/.plist-backups/$L.plist.$ts"
echo "backup $HOME/.plist-backups/$L.plist.$ts"
/usr/libexec/PlistBuddy -c "Set :ProgramArguments:0 $B" "$F"
plutil -lint "$F"
launchctl bootout gui/$(id -u)/$L 2>/dev/null || true
for i in $(seq 1 20); do launchctl print gui/$(id -u)/$L >/dev/null 2>&1 || break; sleep 1; done
launchctl bootstrap gui/$(id -u) "$F"
for i in $(seq 1 30); do v=$(curl -s -m 2 http://127.0.0.1:$P/api/version || true); [ -n "$v" ] && break; sleep 1; done
echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $L port $P version $v pid $(launchctl print gui/$(id -u)/$L | awk '/^\tpid =/{print $3}')"
echo "$v" | grep -q "\"${V#v}\"" && echo "FLIP OK" || { echo "FLIP NOT OK"; exit 1; }
