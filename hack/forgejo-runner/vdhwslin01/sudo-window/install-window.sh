#!/usr/bin/env bash
# Opens the vdhwslin01 provisioning window (chg-2026-10-05-031, Argus
# 2026-10-13T21:52:27Z C1-C3). Sander runs this ONCE, as himself, in a
# directory that holds the downloaded files:
#   provision.sh  vdh-provision-tonight  90-agent-provision  install-window.sh
#
#   bash install-window.sh
#
# It checks agent has no wheel/sudo, verifies every file's sha256, installs
# root:root copies, validates the sudoers drop-in with visudo, and starts a
# 3 h backstop timer that removes the drop-in no matter what.
set -euo pipefail
PROV_SHA256=1021fb1d49946ac3c433f8769748a17d2df799b97c3333464cc521da5aa985ab
WRAP_SHA256=34f0f63b8ecb722e02ce48ae141cd7b7e618519a01083efea4e9fd5318882773
DROPIN_SHA256=108c432d900bc4ed877df49877c3407152a4a1bde6fa35c5723eefc1c19b356b
DROPIN=/etc/sudoers.d/90-agent-provision
say() { echo "==> $*"; }
die() { echo "ERROR: $*" >&2; exit 1; }
cd "$(dirname "$0")"

say "agent account"
id agent >/dev/null 2>&1 || die "user agent does not exist"
g=" $(id -nG agent) "
[[ "$g" != *" wheel "* && "$g" != *" sudo "* ]] || die "agent is in wheel/sudo ($g); refusing"
echo "    agent groups:$g(no wheel/sudo)"

say "file hashes"
for pair in "provision.sh:$PROV_SHA256" "vdh-provision-tonight:$WRAP_SHA256" "90-agent-provision:$DROPIN_SHA256"; do
  f="${pair%%:*}"; want="${pair#*:}"
  [[ -f "$f" ]] || die "$f not in $(pwd)"
  have="$(sha256sum "$f" | cut -d' ' -f1)"
  [[ "$have" == "$want" ]] || die "$f sha256 $have != $want"
  echo "    ok $f $have"
done

say "sudoers: includedir present and drop-in valid"
sudo grep -qE '^[@#]includedir[[:space:]]+/etc/sudoers.d' /etc/sudoers || die "/etc/sudoers has no includedir /etc/sudoers.d"
sudo visudo -cf ./90-agent-provision

say "install root-owned copies"
sudo install -o root -g root -m 0755 provision.sh /usr/local/sbin/vdh-provision.sh
sudo install -o root -g root -m 0755 vdh-provision-tonight /usr/local/sbin/vdh-provision-tonight
for pair in "/usr/local/sbin/vdh-provision.sh:$PROV_SHA256" "/usr/local/sbin/vdh-provision-tonight:$WRAP_SHA256"; do
  f="${pair%%:*}"; want="${pair#*:}"
  [[ "$(sudo sha256sum "$f" | cut -d' ' -f1)" == "$want" ]] || die "installed $f hash mismatch"
  echo "    ok $f $(stat -c '%U:%G %a' "$f")"
done

say "start the 3 h backstop (removes the drop-in even if nobody revokes)"
sudo systemctl stop vdh-agent-provision-revoke.timer 2>/dev/null || true
sudo systemd-run --unit=vdh-agent-provision-revoke --on-active=3h /usr/bin/rm -f /etc/sudoers.d/90-agent-provision
sudo systemctl list-timers vdh-agent-provision-revoke.timer --no-pager | head -3

say "install the drop-in (0440)"
sudo install -o root -g root -m 0440 90-agent-provision "$DROPIN"
sudo visudo -c >/dev/null && echo "    visudo -c: whole sudoers config valid"
sudo -l -U agent | sed 's/^/    /'
say "window OPEN. agent may run: sudo -n /usr/local/sbin/vdh-provision-tonight dry|real|c4|uninstall|revoke"
say "closes by: 'revoke', or the backstop at $(sudo systemctl show vdh-agent-provision-revoke.timer -p NextElapseUSecRealtime --value 2>/dev/null)"
