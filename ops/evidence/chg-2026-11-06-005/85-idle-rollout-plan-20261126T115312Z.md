# vdhwslin01 idle-poweroff rollout tonight: C4.1-C4.5 (chg-2026-11-06-005 / chg-2026-10-05-031, wq-119)

Written by Heph 2026-11-26T11:53:12Z. This is a plan, not a measurement. Every time in it is a target; record measured
`date -u` times in the run evidence (86-... onwards, write-once, one file per step).

## Base (measured)
- origin/main 8546cb67ebf623f01067b69b4ccf9804aefa60b6 (C4.0 re-pin; Mack chain 732d56b0, 1263c35b, 7fcdba22, b1f3aa17
  under it).
- At 8546cb67: provision.sh 8499cdd137842fe51ecb41ad7cf76a52a6b54b90ef3d37800117decf8d5f307c, wrapper
  vdh-provision-tonight 2ff6417c9055c64d75521e44e78c5d68bbc2dd8812fe9460825ac0dae99c8ee7 (pins PROV 8499cdd1).
  install-window.sh pins the same (retired file, history only).
- Suites green at b1f3aa17 + re-pin: evidence 84-c40-repin-suites-20261126T115014Z.txt, 84-c40-run-all-20261126T115038Z.txt.
- Argus GO: argus-idle-c1c3-20261126T114540Z.txt (C4 restated there is binding; this file only turns it into commands).

## Slot and why
- C4.5 needs the owner demonstrably absent: 01:00-06:00 local (= 00:00-05:00Z in CET) or a moment agreed with Sander.
- `provision real` runs `systemctl enable --now idle-poweroff.timer`. From that moment a team boot can power itself off
  unattended. So **provision inside the slot, not before it**: the first POWEROFF must be the supervised one.
- idle-poweroff needs uptime >= 7200 s, runner idle >= 3600 s, input quiet >= 3600 s, and the timer runs every 5 min.
  The earliest POWEROFF is therefore boot + 2 h. Wake at 01:00 local means first POWEROFF about 03:00-03:10 local,
  wake proof about 03:15-03:30 local. The first POWEROFF lands inside the slot.
- Stop rule for the whole night: any step's readback not as stated = stop. The box stays on (or gets powered off
  manually only if the boot was team-started and Sander is not on it). Record, report in the morning digest, no push
  (night silence 23:00-07:00, AGR-074).

## Steps (all from the Mini, repo checkout fetched; the box only through agent's standing, logged sudo)

0. Pre-checks (Mini, 00:55 local)
   - `git -C ~/Code/homelab-migration/vdhinfra fetch -q origin && git -C ~/Code/homelab-migration/vdhinfra rev-parse origin/main`.
     It must contain 8546cb67 (`git merge-base --is-ancestor 8546cb67 origin/main`). Use 8546cb67 as `<commit>` below.
   - The waker queue is empty, or holds only own-repo runs: `hack/forgejo-runner/vdhwslin01/post-run-checks.sh waker`
     (dry, no side effects). A queued client-repo run = stop (no client jobs as test load).
   - Box state: `nc -z -G 3 172.16.3.205 22; nc -z -G 3 172.16.3.205 2222; nc -z -G 3 127.0.0.1 22` (control port open).

1. Wake (team boot), 01:00 local
   - `~/Code/pka-wires/estate/bin/pka-run --op vdhwslin01 --keep-on -- true`
   - Readback: `ssh vdhwslin01 'cat /run/team-boot; cat /proc/sys/kernel/random/boot_id; loginctl list-sessions --no-legend'`.
     It must show `started_by=team` + this boot_id, and only the autologin user session on seat0 plus agent/runner.
     Anything else (a remote or later owner session) = Sander is on it = stop, no provisioning.
   - `ssh vdhwslin01 'sudo -n test -e /var/lib/forgejo-runner/.runner && echo registered'` must say `registered`
     (then the `register` step is skipped).

2. Stage (C4.0 pinned commit only)
   - `hack/forgejo-runner/vdhwslin01/mini/team-stage.sh 8546cb67 --dry-run`, then `... team-stage.sh 8546cb67`.
   - Readback (printed by the script, record it): `/usr/local/sbin/vdh-provision.sh` sha256 8499cdd1...,
     `/usr/local/sbin/vdh-provision-tonight` sha256 2ff6417c..., both root:root 0755.

3. Provision (as in run5: evidence 53/54-*run5*)
   - `expect hack/forgejo-runner/vdhwslin01/sudo-window/larry/provision-expect.exp dry`. Last line `==> done`, EXIT 0,
     and the steps list = preflight packages user binary payload vmkey firewall golden register services initramfs report.
   - The real mode in provision-expect.exp insists on a 0600 token file even when `register` is skipped. Mint one as
     in LARRY-NOTE step 4 (never cat it):
     `umask 077; kubectl --context admin@vdhinfra-local -n devtools exec deploy/forgejo -c forgejo -- forgejo actions generate-runner-token --scope vdhict > ~/.vdh/regtoken-vdhict`
   - `expect hack/forgejo-runner/vdhwslin01/sudo-window/larry/provision-expect.exp real ~/.vdh/regtoken-vdhict`.
     Expect `register ... already registered (.runner exists)`, `==> done`, EXIT 0. run5 took 2 min 16 s.
   - Afterwards (R7/C7, as run5 evidence 58): `post-run-checks.sh rotate`, then
     `sudo-window/larry/sweep-count.sh ~/.vdh/regtoken-vdhict <expect output file>` (total 0), then
     `post-run-checks.sh scope` (runner vdhwslin01 org vdhict, online).
   - Rollback at any point: `expect .../provision-expect.exp uninstall`, or only
     `ssh vdhwslin01 'sudo -n systemctl disable --now idle-poweroff.timer'`.

4. C4.1 (same boot; provision restarts the sampler when /run/team-boot exists)
   - `ssh vdhwslin01 'grep -c xhci_hcd /proc/interrupts'` >= 1
   - `ssh vdhwslin01 'systemctl is-active vdh-input-sampler'` = active
   - `ssh vdhwslin01 'systemctl show vdh-input-sampler -p User -p CapabilityBoundingSet -p RestrictAddressFamilies -p PrivateDevices -p MainPID'`
     = User=vdh-sampler, CapabilityBoundingSet= (empty), RestrictAddressFamilies=AF_UNIX, PrivateDevices=yes
   - `ssh vdhwslin01 'ps -o user=,pid= -p "$(systemctl show -p MainPID --value vdh-input-sampler)"'` = vdh-sampler
   - `ssh vdhwslin01 'systemd-analyze security vdh-input-sampler.service | tail -1'`. Record the overall exposure line.
   - If the unit fails (syscall filter / MemoryDenyWriteExecute on real Arch): record `journalctl -u vdh-input-sampler -n 20`.
     The box stays on (no state = KEEP). Not a stop for the box; it IS a stop for C4.5 tonight.

5. C4.2
   - `ssh vdhwslin01 "stat -c '%U %a %n' /run/vdh-input /run/vdh-input/state"` = `vdh-sampler 755 /run/vdh-input`, state
     owned by vdh-sampler, no group/world write bit.
   - Two reads >= 4 s apart: `ssh vdhwslin01 'cat /run/vdh-input/state'`, `sleep 5` (in a script file, not a foreground
     wait in the session), read again. The heartbeat increases; boot_id = step 1 boot_id.

6. C4.3
   - `ssh vdhwslin01 'sudo -n sh -c "ls /proc/asound/card*/pcm*/sub*/status 2>/dev/null | wc -l"'`. Record the count. If 0:
     record it, Atlas decides; not a stop.
   - Note: the agent sudoers drop-in logs output; this prints only a count.

7. C4.4: one hour of KEEP lines
   - At provision + 60 min: `ssh vdhwslin01 'journalctl -u idle-poweroff.service --since "-65min" --no-pager -o short-iso'`
     into a write-once file. It must show >= 12 runs, each `idle-poweroff: KEEP: ...` (expected reason before boot + 2 h:
     `uptime ...s < 7200s`).

8. C4.5: ONE supervised poweroff (owner absent; slot 01:00-06:00 local)
   - Preconditions, read back just before boot + 2 h, record all:
     - `loginctl list-sessions --no-legend` + `loginctl show-session <id> -p Name -p Class -p Remote -p Seat -p Timestamp`
       for every session: exactly one user* session on seat0, Remote=no, started <= 180 s after boot; others agent/runner only.
     - `sudo -n sh -c 'grep -lEx "(state:)?RUNNING" /proc/asound/card*/pcm*/sub*/status 2>/dev/null | wc -l'` = 0
     - `cat /run/vdh-input/state`: last_input empty, or >= 3600 s before now
     - runner idle >= 60 min: `systemctl is-active forgejo-runner-vm` + no job active (post-run-checks.sh scope / forge
       read-only query); no queued run (`post-run-checks.sh waker`, dry).
   - Watch: `ssh vdhwslin01 'journalctl -u idle-poweroff.service -f -o short-iso'` (run in background, log to a write-once
     file). Expected line: `idle-poweroff: POWEROFF: started_by=team boot_id=<step 1> uptime=...s input_quiet=...s runner_idle=...`.
   - Off readback (as run5 59-off): `nc -z -G 3 172.16.3.205 22` closed, `nc -z -G 3 172.16.3.205 2222` closed, control
     `nc -z -G 3 127.0.0.1 22` open (never bash /dev/tcp; macOS local-network privacy). Repeat after 2 min.
   - If no POWEROFF by boot + 2 h 20 min: read the latest KEEP reason, record it, stop. Manual off only through the
     route that is allowed for that boot; do NOT bypass the AGR-114 guard of `pka-run --off`.

9. C4.5: wake proof without a client job
   - Mack's route (wq-114, run 454, 2026-11-26 11:34Z): Mack creates a throwaway branch on VDHICT/gezin-dashboard
     (repo id 30, our own app; push event, same commit as main) with mypka-bot through the forge API (branch create 201).
     The waiting run is the only wake reason. Ask Mack through the handoff dir. Do not use workflow_dispatch (403) and
     do not touch any client repo (repo 34 and the PP repos are out).
   - Readback: forge run id via `GET /api/v1/repos/VDHICT/gezin-dashboard/actions/runs/<id>` (waiting), waker log line
     in `~/Library/Logs/` (wake decision + HA counter +1), box 22 open, `/run/team-boot` with a NEW boot_id, runner takes
     the run (status running), run finishes (red or green in its own workflow doesn't matter for the proof).
   - Mack deletes the branch afterwards (HTTP 204), once the run has finished.
   - This boot is a waker team boot. It will power itself off at boot + 2 h if quiet. Supervision of that second poweroff
     is not required (C4.5 already passed). Read back in the morning that it went off (nc -z as above) and record the
     POWEROFF line.

10. Close
   - Change log: one `executed` line after step 3, one `validated` line after step 9, each with the evidence file names,
     on chg-2026-11-06-005 (and the same line referencing chg-2026-10-05-031).
   - Before committing any of tonight's files: grep for client terms (client filter), family names, IPv4 except the
     box/LAN ones already in the repo, and query strings; gitleaks on the commit.
   - C4.6 (passive, later): compare the "local input Ns ago" KEEP lines with the owner's real use on his next team boot,
     incl. BT keyboard/mouse. Do not ask him to run a test.

## Open points for Atlas
- pka-run (estate) also starts its own detached xhci sampler on team boots (estate README :64). With the box's own
  vdh-input-sampler now provisioned, the two run side by side. Harmless for idle-poweroff (it reads only
  /run/vdh-input/state), but worth one line to Mack (wq-152).
- The token mint in step 3 creates an active org token that is never used (register is skipped). `rotate` in step 3
  deactivates it again. The alternative (an empty-prompt path in provision-expect.exp) is a code change and needs its own review.
