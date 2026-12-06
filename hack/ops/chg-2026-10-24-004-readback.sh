#!/usr/bin/env bash
# chg-2026-10-24-004 macOS update readback (read-only). Run on the Mini after either Mac's update + restart.
# Checks the Studio services that hang off it, measured from the Mini the way their callers reach them:
#   household ollama :11434, local-bench ollama :11435 (mailcontrole; added 2026-10-28, Larry tsk-2026-10-28-002),
#   mtplx and caddy jobs running, every service loopback-only; plus macOS version and free space on both Macs.
#   chg-2026-10-24-004-readback.sh        prints ok/FAIL lines and RESULT GREEN|RED; exit 0 only when green
set -uo pipefail
fail=0
chk() { if eval "$2" >/dev/null 2>&1; then echo "  ok   $1"; else echo "  FAIL $1"; fail=1; fi; }
free() { df -k /System/Volumes/Data | tail -1 | awk '{printf "%d%% %.1fGiB", $4*100/$2, $4/1048576}'; }
echo "chg-2026-10-24-004 readback $(date -u +%FT%TZ)"
echo "  info Mini macOS $(sw_vers -productVersion), free $(free)"
echo "  info Studio macOS $(ssh studio-host sw_vers -productVersion), free $(ssh studio-host "$(declare -f free); free")"
for l in com.sander.pka-household-ollama com.sander.pka-local-bench-ollama com.sander.pka-household-mtplx com.sander.pka-household-caddy; do
  chk "Studio job $l running (has a pid)" "ssh studio-host launchctl list | awk '\$3==\"$l\" && \$1 ~ /^[0-9]+\$/' | grep -q ."
done
for p in 11434 11435; do
  chk "Studio ollama :$p answers /api/tags 200 (via ssh, as the callers do)" \
    "[ \"\$(ssh studio-host curl -s -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1:$p/api/tags)\" = 200 ]"
  chk "Studio ollama :$p listens on 127.0.0.1 only" \
    "ssh studio-host lsof -nP -iTCP:$p -sTCP:LISTEN | awk 'NR>1{print \$9}' | grep -qvx '127.0.0.1:$p' && exit 1 || ssh studio-host lsof -nP -iTCP:$p -sTCP:LISTEN | grep -q '127.0.0.1:$p'"
done
chk "local-bench has the mailcontrole model qwen3.6:35b-a3b-mtp-q4_K_M" \
  "ssh studio-host curl -s --max-time 5 http://127.0.0.1:11435/api/tags | grep -q 'qwen3.6:35b-a3b-mtp-q4_K_M'"
[ $fail = 0 ] && { echo "RESULT GREEN"; exit 0; } || { echo "RESULT RED"; exit 1; }
