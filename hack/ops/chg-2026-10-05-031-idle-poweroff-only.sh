#!/usr/bin/env bash
# chg-2026-10-05-031 (tsk-2026-09-15-012, Larry 211200): install ONLY the idle power-off on vdhwslin01, ahead of and
# independent of the runner registration (M5, tsk-2026-11-04-901). AGR-114: on for work, not constantly; on 04-11 the
# box stayed up 2 days after a team-key reboot because provision.sh (which carries these units) never ran.
#
# Installs, from hack/forgejo-runner/vdhwslin01/src (reviewed with chg-2026-10-05-031, 18 unit tests):
#   /usr/local/libexec/vdh-runner/idle-poweroff, /usr/local/libexec/vdh-runner/teamboot-record,
#   idle-poweroff.service, idle-poweroff.timer, vdh-teamboot-record.service
# Nothing else from provision.sh: no runner, no nft, no VM, no keyslot, no profile of the owner.
# The timer powers off ONLY a team-started boot (/run/team-boot with this boot_id), never a boot Sander started.
#
#   chg-2026-10-05-031-idle-poweroff-only.sh [--dry-run|install|rollback]
# install: copy to /tmp/vdh-idle-<ts>/ as agent, `sudo install` into place, daemon-reload, enable the record service
# and the timer, then read back: unit state, file sha256 vs src, one manual run of the check (its KEEP/POWEROFF line).
# Any failed readback -> rollback (disable + move the files to /var/tmp/vdh-idle-rollback-<ts>/; no rm).
set -euo pipefail
REPO=/Users/sheijden/Code/homelab-migration/vdhinfra
SRC=$REPO/hack/forgejo-runner/vdhwslin01/src
CHG=chg-2026-10-05-031
H=vdhwslin01
MODE=${1:---dry-run}
TS=$(date -u +%Y%m%dT%H%M%SZ)
event() { (cd "$REPO" && ./ops/ops change event "$CHG" "$1" --actor infra-ops --payload-json "$2" >/dev/null) || true; }
r() { ssh -o BatchMode=yes -o ConnectTimeout=8 "$H" "$@"; }

files=(idle-poweroff.sh:/usr/local/libexec/vdh-runner/idle-poweroff:0755
       teamboot-record.sh:/usr/local/libexec/vdh-runner/teamboot-record:0755
       idle-poweroff.service:/etc/systemd/system/idle-poweroff.service:0644
       idle-poweroff.timer:/etc/systemd/system/idle-poweroff.timer:0644
       vdh-teamboot-record.service:/etc/systemd/system/vdh-teamboot-record.service:0644)

bash "$REPO/hack/forgejo-runner/vdhwslin01/tests/idle-poweroff.test.sh" | tail -1
echo "box: $(r 'uptime -p; cat /proc/sys/kernel/random/boot_id; test -f /run/team-boot && sed -n 1,3p /run/team-boot || echo no-team-boot-marker')"
echo "before: $(r 'for u in idle-poweroff.timer vdh-teamboot-record.service; do printf "%s=%s " $u $(systemctl is-enabled $u 2>/dev/null || echo absent); done')"

readback() {
  local bad=0 f src dst mode want got
  for f in "${files[@]}"; do
    IFS=: read -r src dst mode <<<"$f"
    want=$(shasum -a 256 "$SRC/$src" | cut -c1-64)
    got=$(r "sha256sum $dst 2>/dev/null | cut -c1-64; stat -c %a:%U $dst 2>/dev/null" | tr '\n' ' ')
    [[ "$got" == "$want ${mode#0}:root " ]] && echo "  ok   $dst" || { echo "  FAIL $dst ($got)"; bad=1; }
  done
  echo "  timer: $(r 'systemctl is-enabled idle-poweroff.timer; systemctl is-active idle-poweroff.timer' | tr '\n' ' ')"
  echo "  record: $(r 'systemctl is-enabled vdh-teamboot-record.service' 2>&1)"
  r 'systemctl is-enabled idle-poweroff.timer && systemctl is-active idle-poweroff.timer && systemctl is-enabled vdh-teamboot-record.service' >/dev/null 2>&1 || bad=1
  echo "  next: $(r 'systemctl list-timers idle-poweroff.timer --no-legend' | head -1)"
  return $bad
}

rollback() {
  r "sudo systemctl disable --now idle-poweroff.timer vdh-teamboot-record.service; sudo mkdir -p /var/tmp/vdh-idle-rollback-$TS; for p in ${files[*]}; do d=\$(echo \$p | cut -d: -f2); [ -e \$d ] && sudo mv \$d /var/tmp/vdh-idle-rollback-$TS/; done; sudo systemctl daemon-reload" || true
  echo "after rollback: $(r 'systemctl is-enabled idle-poweroff.timer 2>&1' | head -1)"
}

case "$MODE" in
  --dry-run) for f in "${files[@]}"; do IFS=: read -r src dst mode <<<"$f"; echo "would install $src -> $dst $mode $(shasum -a 256 "$SRC/$src" | cut -c1-12)"; done; exit 0 ;;
  rollback) rollback; event rolled_back "{\"step\":\"idle-poweroff-only manual rollback\",\"tsk\":\"tsk-2026-09-15-012\"}"; exit 0 ;;
  install) ;;
  *) echo "usage: $0 [--dry-run|install|rollback]" >&2; exit 64 ;;
esac

stage=/tmp/vdh-idle-$TS
r "mkdir -m 0700 $stage"
for f in "${files[@]}"; do IFS=: read -r src dst mode <<<"$f"; scp -q -o BatchMode=yes "$SRC/$src" "$H:$stage/$src"; done
r "set -e; $(for f in "${files[@]}"; do IFS=: read -r src dst mode <<<"$f"; printf 'sudo install -D -o root -g root -m %s %s/%s %s; ' "$mode" "$stage" "$src" "$dst"; done) sudo systemctl daemon-reload; sudo systemctl enable vdh-teamboot-record.service; sudo systemctl enable --now idle-poweroff.timer"
r "mv $stage /var/tmp/vdh-idle-staged-$TS"
event executed "{\"step\":\"idle-poweroff-only install\",\"tsk\":\"tsk-2026-09-15-012\",\"files\":5}"
echo "readback:"
if readback; then
  echo "manual check: $(r 'sudo systemctl start idle-poweroff.service; journalctl -u idle-poweroff.service -n 1 -o cat --no-pager')"
  event validated "{\"step\":\"idle-poweroff-only readback\",\"tsk\":\"tsk-2026-09-15-012\",\"result\":\"5 files sha256 = src, timer enabled+active, record service enabled\"}"
else
  echo "readback failed: rolling back" >&2; rollback
  event rolled_back "{\"step\":\"idle-poweroff-only auto-rollback\",\"tsk\":\"tsk-2026-09-15-012\"}"; exit 1
fi
