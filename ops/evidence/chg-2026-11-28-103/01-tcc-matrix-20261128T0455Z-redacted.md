# TCC matrix, vdhmini01, before macOS 26.7.3 -> 27.2.1 (chg-2026-11-28-103)

Read-only collection. No TCC.db read, no tccutil, no job started/stopped, no prompt answered. Sources: the plists under
~/Library/LaunchAgents, /Library/LaunchAgents, /Library/LaunchDaemons; `launchctl list` and `launchctl print gui/501`
(application services only); `crontab -l` (none: "no crontab for sheijden"); entry scripts grepped for protected paths;
the READMEs of the wires (GL-019). Secrets: env vars and token files exist in several plists; values not read
("contains secret ref" where relevant). Person names replaced by roles.

Key: Dom = `G` gui/501 LaunchAgent (~/Library/LaunchAgents), `GL` gui/501 agent from /Library/LaunchAgents, `S` system daemon.
Trigger: I=StartInterval s, C=StartCalendarInterval, K=KeepAlive/RunAtLoad resident. Prot = TCC-protected path/service touched
(none = no). LN = Local Network privacy risk: a NON-Apple binary (uv python3.14, mise/brew binary, kubectl) talking to the
on-link 172.16.2.0/23 or 172.16.3.x; `lnok` = only Apple binaries (/usr/bin/curl, nc, ssh, python3, rsync) which work today.
Python at `/usr/bin/python3` is Apple's. "uvpy" = ~/.local/share/uv/python/cpython-3.14*/bin/python3.14.

## 1. Summary

- Jobs listed: 74 live (71 gui/501 user agents, 1 /Library agent, 2 system daemons) plus 2 Google keystone plists that
  are on disk but not loaded. 5 archived-name plists (`*.cutover-*`, `_retired/`) are not jobs.
- Resident apps: Claude.app, LM Studio, Beeper Desktop (agent), Ghostty, Chrome, tmux sessions, podman machine (see section 3).
- **Direct TCC-protected dependency found in any job's code path: none confirmed.** Every wire's README states it
  deliberately stays out of ~/Documents, ~/Desktop, iCloud, Photos, Calendars, Contacts, Mail (GL-019). The vault
  working tree under ~/Documents/PKA is read by NO Mini job (the Mini uses ~/mypka-larry/vault, bare mirrors ~/backups/*.git
  and ~/pka-cycle). What DOES depend on privacy state: (a) Local Network on non-Apple binaries, (b) the Keychain/GUI
  session for `claude`, (c) FileVault + no auto-login (gui/501 domain must exist), (d) notification identity for
  the pka-alert .app, (e) Full Disk Access / Calendars grants that exist only for MacBook-side wires and retired Mini
  legs (see unknowns).
- Jobs with at least one TCC-class dependency (LN, GUI session/Keychain, FDA-keyed file, app grant): 22 (marked `T` below).

## 2. Matrix

Common to every G row: domain gui/501, plist `~/Library/LaunchAgents/<label>.plist`, stdout/stderr to `~/Library/Logs/` or
`~/.local/state/` (not protected). "(P)" after a label = plist is malformed for `plistlib` (non-strict XML) but is loaded.

### 2a. Atlas / ops (this repo)

| Label | Program | Schedule | Paths read/write | Prot | Other TCC-class |
|---|---|---|---|---|---|
| com.sander.atlas-chg-2026-11-02-003 | /bin/bash hack/ops/chg-2026-11-02-003-night.sh | C 01:37 | ~/Code/homelab-migration/vdhinfra, ~/Library/Logs | none | ssh/curl to UDM; mise kubectl LAN: LN `T` |
| com.sander.atlas-chg-2026-11-04-002 | /bin/bash .../chg-2026-11-04-002-nas-drive-upgrade.sh run | C 02:15 | repo, ~/mypka-handoff/<date>/ | none | mise-shim kubectl to LAN: LN `T` |
| com.sander.atlas-hotelcheck-c1-gate | /bin/sh ~/.local/share/atlas-gates/hotelcheck-c1-gate.sh | C 2 entries (22:47...) | ~/.local/share/atlas-gates | none | lnok (unverified) |
| net.vdhict.disk-guard | /bin/bash hack/ops/disk-guard.sh | I 1800, RunAtLoad | `df /System/Volumes/Data`, own tmp cleanup; ssh studio-host | none (no /Volumes/*) | ssh = Apple; lnok |
| net.vdhict.host-alert-handoff | /bin/bash hack/ops/host-alert-handoff.sh | I 300, RL | repo, kubectl, curl | none | kubectl (mise) to LAN: LN `T` |
| net.vdhict.k8s-local-relay | /usr/bin/python3 hack/k8s-local-relay.py | K (KeepAlive) | socket relay to 172.16.2.240:6443; log /tmp/k8s-relay.log | none | **exists because of Local Network privacy**: Apple python relays for blocked kubectl; lnok. `T` (re-test after upgrade) |
| com.sheijden.k8s-proxy | /usr/bin/nc 172.16.2.240 6443 | socket-activated (RL) | LAN VIP | none | lnok (Apple nc) |
| com.vdhict.aiops-node-exporter | /opt/homebrew/opt/node_exporter/bin/node_exporter --web.listen-address=127.0.0.1:9100 | K | textfile dir ~/.local/share/aiops/textfile | none | loopback only; brew binary, fine |
| com.vdhict.aiops-node-exporter-lan | /usr/bin/nc 127.0.0.1 9100 | socket-activated | proxies the LAN listener to loopback | none | listener on LAN iface (incoming), Apple nc. `T` |
| com.vdhict.aiops-mac-agent | /bin/bash ~/bin/aiops-mac-agent | I 300, RL | textfile dir; curl push | none | curl, lnok |
| com.sheijden.mac-mini-heartbeat | ~/bin/mac-mini-heartbeat | I 300 | curl to hass host | none | curl, lnok |
| net.vdhict.owner-alert-relay (P) | /bin/bash ~/.local/libexec/owner-alert-relay.sh | I 300, RL | curl | none | lnok |
| net.vdhict.vdhwslin01-waker | /usr/bin/python3 -I ~/.local/libexec/vdhwslin01-waker/vdhwslin01-waker.py --kubectl <mise kubectl> | I 120 | UDP/WoL + ssh to 172.16.3.205 / 172.16.2.237, kubectl | none | **mise kubectl to LAN + LAN UDP: LN `T`** |
| com.sheijden.cutover-collector | /usr/bin/python3 -I ~/.local/bin/cutover-collector.py | I 300, RL | kubectl + urllib | none | kubectl: LN `T` |
| com.sheijden.workqueue-tick | /usr/bin/python3 -I ~/.local/bin/workqueue.py tick | I 600, RL | ~/.local, atlas-say pastes into tmux | none | tmux (brew), local only |
| com.sheijden.claude-backup | ~/bin/claude-backup | C 03:00 | ~/.claude, curl, kubectl to 172.16.2.84 | none | kubectl/LAN: LN `T` |
| com.sheijden.gh-app-refresh | ~/bin/gh-app-refresh | I 3000, RL | GH app private key file (contains secret ref) | none | internet only |
| com.sander.pka-chase | /bin/sh ~/pka-chase/bin/run.sh | C 3 entries (09:13...) | ~/pka-chase, client-terms list (secret ref, not read) | none | claude via Keychain in gui/501 (GL-019). `T` |
| com.sander.pka-chase-c1 | uvpy -I hack/ops/i9-chase-c1-export.py | I 900 | repo ops/changes.jsonl, ~/mypka-larry/vault/.claude/hooks, ssh key ~/.ssh/forge_atlas_ops_export (secret ref) | none | uvpy (non-Apple) to exchange/forge host: LN `T` if host is on-link |
| com.sander.pka-chase-c2 | uvpy -I hack/ops/i9-chase-c2-pull.py | I 300 | ssh key forge_exchange_atlas_c2_ro (secret ref) | none | same as c1: LN `T` |
| com.sander.pka-estate-measure | uvpy -I ~/Code/pka-wires/estate/bin/estate-measure --push | C 04:20 | ~/Code/pka-wires/estate; ssh to estate machines | none | uvpy + ssh: probes LAN hosts, LN `T` |
| com.sander.pka-wires-sync | uvpy -I estate/bin/pka-wires-sync --push-branches-to-mirror | I 900, RL | ~/Code/pka-wires, rsync/ssh/nc | none | LN `T` (ssh/rsync Apple; uvpy parent) |
| com.sander.pka-wires-integrate | uvpy -I estate/bin/pka-wires-integrate | I 900, RL | ~/Code/pka-wires, forge | none | LN `T` |

### 2b. Atlas/Larry sessions and supervisors

| Label | Program | Schedule | Paths | Prot | Other |
|---|---|---|---|---|---|
| com.sander.pka-atlas-session | /bin/sh ~/pka-atlas-session/bin/pka-atlas-session-supervise | I 300, RL | tmux session `clustermanagement`, cwd vdhinfra repo | none (README GL-019 verified) | `claude` reads login from Keychain in gui/501. `T` |
| com.sander.pka-larry-session | /bin/sh ~/pka-larry-session/bin/pka-larry-session-supervise | I 300, RL | tmux `-L larry`, cwd ~/mypka-larry/vault | none | claude Keychain, gui/501. `T` |
| com.sander.pka-nachtploeg | ~/pka-larry-session/bin/pka-nachtploeg-start | C 01:00 | starts claude -p; nightshift.py protected-list names /Volumes (deny-list string only) | none | Keychain, gui/501. `T` |
| com.sander.pka-atlas-silence | /bin/sh ~/pka-atlas-say/bin/atlas-say --check-silence | I 1800, RL | tmux paste | none | tmux |
| com.sander.pka-dialog-guard | /bin/sh ~/bin/pka-dialog-guard | I 60, RL | tmux capture-pane/send-keys for sessions clustermanagement, mypka-runner | none | tmux only; NO Accessibility/AppleEvents (confirmed in script) |
| com.sander.pka-resource-guard | /bin/sh ~/pka-remote-control/bin/pka-resource-guard | I 900, RL | ps/memory, alert | none | none (README: computer use / screencapture does NOT work from this session) |
| com.sander.pka-session-draft | uvpy -I -B ~/pka-session-draft/bin/session_draft.py --vault ~/mypka-larry/vault | C 23:40 | ~/mypka-larry/vault | none | uvpy local only |
| com.sander.pka-sander-open | uvpy -I -B ~/pka-sander-open/bin/sander_open.py --vault ~/mypka-larry/vault | C 32 entries | vault clone, ~/.local/state | none | uvpy; LAN? unknown |
| com.sander.pka-runner-projection | uvpy -I -B ~/pka-runner-projection/bin/runner_projection.py | I 300, RL | local state | none | uvpy to cluster/forge: LN `T` (unknown) |
| com.sander.pka-heartbeat-check | /bin/sh ~/pka-alert/bin/pka-heartbeat-check | I 3600, RL | ssh/nc probes of other machines | none | Apple ssh/nc, lnok |
| com.sander.pka-alert-cards | /usr/bin/python3 -I ~/pka-alert/cards/alert_cards.py --host 172.16.2.201 --port 9877 --token-file (secret ref) | K | LISTENS on 172.16.2.201:9877; vault ~/mypka-larry/vault | none | LAN listener, Apple python. `T` |
| com.sander.pka-blocker-check | /usr/bin/python3 -I ~/pka-blocker-check/blocker_check.py | C 05:00 | ~/mypka-larry/vault, config | none | none |
| com.sander.pka-toolchain-watch | /bin/sh ~/pka-toolchain-watch/bin/daily.sh auto | C 05:50 | scans $HOME but SKIP_TOP skips Library, Documents, Desktop, Downloads, Pictures, Movies, Music | none (explicitly skipped) | none |
| com.sander.pka-team-memory-scan | /bin/sh ~/pka-team-memory-scan/bin/run-weekly.sh | Sun 21:00 | ~/.claude memory dirs | none | claude Keychain `T` |

### 2c. Beeper

| Label | Program | Schedule | Paths | Prot | Other |
|---|---|---|---|---|---|
| com.sander.pka-beeper-desktop | /Applications/Beeper Desktop.app/Contents/MacOS/Beeper Desktop | K | app data; API port 23373 on loopback | none known | third-party GUI app: Keychain, notifications, may hold Local Network. `T` |
| com.sander.pka-beeper-proxy | ~/pka-beeper/bin/pka-beeper-proxy | K | loopback proxy | none | loopback |
| com.sander.pka-beeper-health | ~/pka-beeper/bin/pka-beeper-health | I 300, RL | loopback | none | loopback |

### 2d. Calendar, mail, family wires (all Mini-local; <client-job> calendar read is MacBook-pinned, drops JSON to ~/pka-calendar-stitch/in)

| Label | Program | Schedule | Paths | Prot | Other |
|---|---|---|---|---|---|
| com.sander.pka-calendar-gather-mini | /bin/zsh ~/pka-calendar-stitch/run-gather-mini.sh | C 06:03 | ~/pka-calendar-stitch/{in,data,out,logs}; runs `claude` | none | claude Keychain, gui/501. `T` |
| com.sander.pka-calendar-refresh | /bin/sh .../run-bounded.sh 600 /usr/bin/python3 refresh-view.py | I 900 | ~/pka-calendar-stitch | none | Apple python |
| com.sander.pka-meeting-prep | ~/pka-calendar-stitch/bin/meeting-prep.sh | C 06:10 | stitch dirs; claude | none | claude Keychain `T` |
| com.sander.pka-household-brief | ~/pka-calendar-stitch/bin/household-brief-run.sh | Sun 19:30 | stitch dirs; claude | none | claude Keychain `T` |
| com.sander.pka-departure-feed | /usr/bin/python3 ~/pka-departure-feed/bin/departure-feed | I 300, RL | state ~/.local/state/pka-departure-feed | none (README: EventKit/M365 not here) | none |
| com.sander.pka-trip-calendar | /bin/sh ~/pka-trip-autopilot/bin/calendar-run | C 8 entries | ~/pka-trip-autopilot/state | none | none |
| com.sander.pka-trip-boarding | ~/pka-trip-autopilot/.venv/bin/python -m pka_trip_autopilot.boarding --no-dry-run | C 2 entries | state | none | venv python, internet |
| com.sander.pka-trip-hotelcheck (P) | /bin/sh ~/pka-trip-autopilot/bin/hotelcheck-run | C 07:15/13:15/19:15 | state | none | none |
| com.sander.pka-flight-checkin | /bin/sh ~/pka-flight-checkin/bin/flight-checkin-tick | C 12 entries | state | none | none |
| com.sander.pka-mail-afspraken | ~/pka-mail-afspraken/bin/mail-afspraken | C 8 entries | README: touches no ~/Documents, Calendar.app, Contacts, Photos | none | none (Graph over internet) |
| com.sander.pka-mail-index | ~/pka-mailcontrole/bin/mail-index | C 17 entries | script comment: no ~/Documents, ~/Desktop, ~/Downloads, privacy store | none | none |
| com.sander.pka-mailcontrole | ~/pka-mailcontrole/bin/mailcontrole | C 06:15, RL | same | none | none |
| com.sander.pka-mail-drop-local | <client-job> (client-adjacent material: contents not read) | I 1800, RL, WatchPaths <client-job> | <client-job>{inbox,out-*} | none | FSEvents WatchPaths on non-protected dir |
| com.sander.pka-magister-huiswerk | ~/pka-magister-huiswerk/bin/pka-magister-huiswerk run --evening --vault ~/mypka-larry/vault | C 17:00 | vault clone; string `PKM/Documents/...` is a vault-relative path, not ~/Documents | none | none |
| com.sander.pka-school-sync / ortho / tennis | suffix `.cutover-*`: not active | - | - | - | not jobs |
| com.sander.pka-voetbal-sync | ~/pka-voetbal-sync/.venv/bin/python -m pka_voetbal_sync.sync --no-dry-run | C 8 entries | state; Google calendar creds (secret ref) | none | internet |
| com.sander.pka-vlagschema-watch | ~/.local/share/uv/.../python3 ~/pka-vlagschema-watch/bin/vlagschema-watch | C 15 entries; WatchPaths ~/pka-voetbal-sync/state/snapshot.json | writes outbox, NOT the vault (script says ~/Documents is TCC-denied) | none | none |
| com.sander.pka-vlagschema-gate | /bin/sh .../vlagschema-round-gate | C 7 entries | state | none | none |
| com.sander.pka-finance-daily | /bin/sh ~/pka-invoicing/bin/finance-job daily | C 07:20 | ~/pka-invoicing sqlite; vault-relative stubs only | none | none |
| com.sander.pka-finance-intents | /bin/sh ~/pka-invoicing/bin/finance-job intents | C 14 entries | same | none | none |
| com.sander.vdh-mailbox-tidy-daily | /bin/bash ~/cleo-m365/mailbox-tidy-daily.sh | C 07:30, RL | ~/cleo-m365, state (RUNBOOK: would need a shim if it ever writes ~/Documents) | none | Graph over internet |
| com.sander.vdh-mailbox-purge-monthly | /bin/bash ~/cleo-m365/mailbox-tidy-purge.sh | C 1st 07:30, RL | same | none | same |
| com.sheijden.garmin-pull | ~/garmin-health/.venv/bin/python pull_daily.py | C 08:45 | ~/garmin-health (comment: outside ~/Documents on purpose, no TCC, no iCloud) | none | internet |
| com.sheijden.garmin-distill | .venv python distill_weekly.py | Sun 09:00 | same | none | none |
| com.sander.pka-task-board | uv python3.14.7 ~/pka-task-board/server.py | K | ~/pka-task-board; PKA_DAG_HTML env = ~/pka-task-board/Sanders-dag.html (not Desktop; code default is ~/Desktop but overridden; check_paths refuses Documents/Desktop/iCloud) | none | HTTP listener; LAN reachability |
| com.sander.pka-vault-projection | uv python3.14.7 ~/pka-bord-sync/vault_projection.py --remote ssh://forge... --key (secret ref) | I 600, RL | reads ~/backups/PKA-vault.git, writes ~/pka-cycle/projection.git (README: no TCC area) | none | ssh (Apple) to forge |

### 2e. Vault backup chain (all outside ~/Documents on the Mini)

| Label | Program | Schedule | Paths | Prot | Other |
|---|---|---|---|---|---|
| com.sander.pka-vault-bundle-mini | /bin/bash ~/Code/pka-wires/vault-backup/vault-bundle.sh | C :30 hourly | ~/backups/PKA-vault.git -> bundles (env paths, not read) | none | none |
| com.sander.pka-vault-forge-push | /bin/bash .../vault-forge-push.sh | I 900, RL | ~/backups/*.git, ssh to forge-ssh | none | Apple ssh/nc to forge: lnok |
| com.sander.pka-vault-integrate | uvpy -I -B .../vault-integrate.py | I 240, RL | bare mirrors, forge URL via HTTPS | none | uvpy (non-Apple) to forge: LN `T` if forge is on-link |
| com.sander.pka-vault-restore-verify | /bin/bash .../vault-restore-verify.sh | C 03:30 | ~/backups, scratch restore | none | none |
| com.sander.pka-vault-carry (P) | /usr/bin/python3 ~/Code/pka-wires/calendar-stitch/bin/vault_carry.py --apply | I 900 | ~/pka-cycle, drop dirs | none | Apple python |

### 2f. System / vendor

| Label | Dom | Program | Schedule | Prot | Other |
|---|---|---|---|---|---|
| net.vdhict.atlas-approval-verify | S | /usr/bin/python3 -I /usr/local/libexec/atlas-approval-verify.py | K | /usr/local/var/atlas-approval | root daemon; hardware-key/Touch ID verifier (unknown whether it needs Secure Enclave/Keychain). `T` |
| sh.brew.tailscale | S | /opt/homebrew/opt/tailscale/bin/tailscaled | K | none | root daemon, network extension-free userspace; verify tailnet after upgrade. `T` |
| com.logitech.LogiRightSight.Agent | GL | LogiRightSight.app | KeepAlive on failure; last exit **78** | **Camera** (webcam) | camera TCC; currently exiting 78 (EX_CONFIG), not needed for any job |
| com.google.GoogleUpdater.wake | G | GoogleUpdater.app --wake-all | I 3600 | none | vendor |
| com.google.keystone.agent / .xpcservice | G | (no Label/program; not loaded) | - | - | inert |

## 3. Long-running apps and login items

| Item | State measured 2026-11-28 | TCC-relevant |
|---|---|---|
| Claude.app | launchd service `application.com.anthropic.claudefordesktop.*` live, plus ShipIt updater | Accessibility / Screen Recording / Files grants possible (computer use). Unknown which are granted. Never kill. |
| LM Studio.app | pid 1506 up ~9 days, `application.ai.elementlabs.lmstudio.*` | Local Network (serves model API), Files. GUI app, not a launchd job. |
| Ollama | installed (/opt/homebrew/bin/ollama, ~/.ollama exists) but NO process and no launchd service | not running; if started post-upgrade needs Local Network if bound off loopback |
| podman machine `podman-machine-default` | running (applehv; vfkit pid 9137, gvproxy 9056 up ~7.5 days, podman 6.1.3 in ~/.local/opt) | Local Network for vfkit/gvproxy (non-Apple), virtualization entitlement; any bind mounts of ~ paths (Documents/Desktop would be TCC) |
| Ghostty, tmux (3 servers: clustermanagement, larry, mypka-runner), Chrome, Beeper Desktop | up since last login | Ghostty is the responsible process for terminal-spawned work (Documents/Desktop prompts attach to it) |
| Login items | Not enumerated: `sfltool dumpbtm` needs root and `System Events` AppleScript would trigger an AppleEvents prompt (forbidden). Inferred from `launchctl print gui/501`: Claude, LM Studio, Chrome, Ghostty, Beeper (via plist). | see unknowns |

## 4. Post-upgrade checks (read-only, one per protected dependency)

| # | Dependency | Command | Pass |
|---|---|---|---|
| 1 | gui/501 domain exists (needs a logged-in user, FileVault, no auto-login) | `launchctl print gui/501 >/dev/null && echo ok` | ok |
| 2 | all 71 user jobs still loaded | `launchctl list \| grep -cE 'com\.(sander\|sheijden\|vdhict)\|net\.vdhict'` | >= 71 (before: 78 incl. instances/apps); compare to `$S/ll.txt` baseline |
| 3 | no job lastexit regressions | `launchctl list \| awk '$2 != 0 && $3 ~ /sander\|sheijden\|vdhict/ {print $2,$3}'` | only known: none; (Logitech 78 pre-existing) |
| 4 | Local Network: Apple binary on-link | `nc -z -G 3 172.16.2.240 6443 && echo ok` | ok (use the control port too: `nc -z -G 3 172.16.2.1 443`) |
| 5 | Local Network: non-Apple python/kubectl on-link (relay still needed?) | `~/.local/share/uv/python/cpython-3.14-macos-aarch64-none/bin/python3.14 -c "import socket;s=socket.create_connection(('172.16.2.240',6443),3);print('ok')"` | ok, or errno 65 = grant lost; compare with relay path in 6 |
| 6 | k8s relay | `curl -sk -m5 -o /dev/null -w '%{http_code}\n' https://172.16.2.240:6443/version` and `tail -n3 /tmp/k8s-relay.log` | 401/200 |
| 7 | Keychain login for claude in gui/501 | `launchctl asuser 501 /Users/sheijden/.local/bin/claude --version` (no auth call) and `tail -n5 ~/Library/Logs/pka-chase.log` after the next scheduled run | exit 0, no "not logged in" |
| 8 | tmux sessions alive | `tmux ls; tmux -L larry ls` | clustermanagement, larry present |
| 9 | notification identity (pka-alert) | `tail -n5 ~/.local/state/pka-alert/*.log` after the next alert; ntfy path is curl, so check `curl -s -m5 -o /dev/null -w '%{http_code}' <ntfy host>/v1/health` | 200 |
| 10 | ~/Documents NOT needed by any job | `grep -l 'Operation not permitted' ~/Library/Logs/*.log` (modified after upgrade) | empty |
| 11 | Beeper API | `curl -s -m5 http://127.0.0.1:23373/v1/info -o /dev/null -w '%{http_code}\n'` (port per README) | 2xx/401 |
| 12 | podman | `~/.local/opt/podman-6.1.3/bin/podman machine list` | Currently running |
| 13 | LM Studio / Ollama | `pgrep -lf 'LM Studio'`; `curl -s -m3 http://127.0.0.1:1234/v1/models -o /dev/null -w '%{http_code}'` | process present |
| 14 | root daemons | `launchctl print system/net.vdhict.atlas-approval-verify \| grep -E 'state\|last exit'`; `launchctl print system/sh.brew.tailscale \| grep state`; `/opt/homebrew/bin/tailscale status \| head -3` | running |
| 15 | cron/launchd jobs wrote after upgrade | `find ~/Library/Logs -name '*.log' -newermt '<upgrade ts>' \| wc -l` | > 0 and covers sander-open, chase, mailcontrole |
| 16 | camera agent | `launchctl list com.logitech.LogiRightSight.Agent \| grep LastExitStatus` | unchanged (78) |

## 5. Unknowns

1. Which of uvpy/kubectl/brew binaries currently hold Local Network permission on this Mac; the grants live in TCC
   (not read). Memory says non-Apple binaries were blocked on 26.5.2; relay and Apple-binary wrappers are the workaround.
   Whether launchd-launched uvpy jobs (chase-c1/c2, runner-projection, sander-open, vault-integrate, estate-measure, wires-*)
   actually reach on-link hosts (versus routed forge/cluster addresses) was not measured.
2. Login items list: not enumerated (needs root or AppleEvents). Unknown if any extra login items exist beyond launchd.
3. The three `(P)` plists fail strict plist parsing (invalid token, line 3-5) yet are loaded; macOS 27 launchd may reject them.
   Back them up and fix before the upgrade (owner-alert-relay, trip-hotelcheck, vault-carry).
4. Full Disk Access / Calendars / Accessibility / Screen Recording / Camera grants for Claude.app, Ghostty, LM Studio, podman,
   the retired Mini pull-view/gather-pull legs (grant keyed to a file inode) and the MacBook-side EventKit helper
   were not inspected (no TCC.db). The pending FDA prompt was left unanswered.
5. The `claude` binary identity: ~/.local/bin/claude is symlinked/updated by the vendor; on macOS 27 a changed code
   signature could invalidate the Keychain ACL for gui/501 jobs. First post-upgrade chase/gather run proves it.
6. Whether chase c1/c2 and vault-integrate endpoints resolve to on-link or routed addresses (env values contain secret refs, not read).
7. alert-cards listens on 172.16.2.201:9877; inbound Local Network behaviour on macOS 27 for Apple python not measured.
8. The old Desktop copy ~/Desktop/Sanders-dag.html (Sep 28) exists; no live job writes it (PKA_DAG_HTML override). If it were
   regenerated by a manual run, it would hit Desktop TCC.
9. Group Containers read (outlook-widget-read.py) is MacBook/retired path; not scheduled on the Mini plists.
10. Exit 78 of LogiRightSight: cause not investigated.
