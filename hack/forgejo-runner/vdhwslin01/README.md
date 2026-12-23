# vdhwslin01: Forgejo runner on Sander's workstation (chg-2026-10-05-031)

Owner: k8s-engineer (Heph). Decisions: Larry for the owner, 2026-10-13 (AGR-114 on demand,
AGR-115 shared workstation). Argus verdicts on this change: 2026-10-13T08:33:05Z, 09:10:07Z.

## Pieces

| Piece | Where | Runs as |
|---|---|---|
| `provision.sh` (generated, self-contained) | Sander runs it once with sudo on vdhwslin01 | root |
| `provision.in.sh` + `src/` | sources; `./build.sh` regenerates `provision.sh` | - |
| VM dispatcher `forgejo-runner-vm.service` | box | `runner` (no sudo, nologin, group kvm) |
| `idle-poweroff.timer` | box, every 5 min | root |
| `vdh-input-sampler.service` | box, team boots only (`ConditionPathExists=/run/team-boot`) | `vdh-sampler` |
| `vdh-teamboot` initramfs wrapper | box initramfs (encryptssh login shell) | root (initramfs) |
| waker (since 2026-11-03) | `mini/vdhwslin01-waker.py`, installed by `mini/install-waker.sh <commit on origin/main>` to `~/.local/libexec/vdhwslin01-waker/` with a generated launchd plist (sha256 self-pin, absolute kubectl, pinned change log) | Atlas's user on the Mini |
| HA webhook package | `ha/vdhwslin01_wake.yaml`, installed by Hestia | HA |
| (retired) cluster CronJob + `collect-waker-events.py` + `mint-waker-forge-token.py` | removed from main c9c4b881 (14-10); kept only as history | - |

## Runner mechanism (Argus R5, R7)

`forgejo-runner one-job --wait` runs on the HOST and keeps the runner token there
(`/var/lib/forgejo-runner/.runner`, 0600). Per job the dispatcher boots a fresh qcow2 overlay on the
read-only, sha256-pinned golden image (Debian 13 cloud image, sha512-pinned, plus docker) under
unprivileged qemu/KVM. It forwards the VM's docker socket over ssh to the same path that the VM uses,
`/run/forgejo-runner/docker.sock`. So the runner drives the VM's dockerd, and the socket it mounts into
job containers is the VM's own. After the job the VM and its overlay are destroyed.

- No virtiofs, 9p, vsock or USB.
- No host docker socket.
- User-mode networking only.
- The service sandbox hides `/home`, `/root` and `/run/user`.

libvirt is deliberately not used, because `qemu:///system` would make `runner` root-equivalent.

## DEVIATION for Argus: CLIENT-VLAN, host-enforced isolation (R4, R6, R9, R11, R14)

The box stays Sander's workstation on CLIENT-VLAN (172.16.3.205). There is no LAB-VLAN 60 move, so the
isolation that R4 and R6 put in the VLAN is enforced on the host instead. `table inet vdh_runner` is
added on top of the host's own firewall and never flushes it.

- **Everything uid `runner` sends** (qemu/VMs and the runner) may go to:
  - tcp 80/443 on public addresses;
  - tcp 443 on envoy-forge;
  - DNS through the host resolver.

  It may not reach RFC1918/CGNAT/link-local/multicast, IPv6, or any other host port.
- **Inbound 22/2222** is accepted only from:
  - the Mini .201 (the waker; the cluster workers .81–.83 were dropped on 2026-11-03);
  - Sander's MacBook: 172.16.3.108 and 172.16.3.23 on the LAN, 192.168.12.6 and 192.168.4.6 as WireGuard peers.
- **Residual risks:**
  - DNS tunnelling through the resolver: Argus M2 accepted this with zero secrets.
  - The initramfs dropbear on 2222 is open to the whole CLIENT-VLAN while the box sits at the unlock
    prompt, because no nftables runs that early. That is Sander's own setup.
  - A VM escape lands as uid `runner` on his workstation, inside the systemd sandbox.

## H2: owner risk acceptance

Sander accepted on 2026-10-13 that autologin opens his desktop on a team boot ("the machine is in my
own office, low risk"). There is no screen-lock hook. `/run/team-boot` stays, because idle-poweroff needs
it.

## Runner egress guard (Argus F3)

- `forgejo-runner-vm.service` has `ExecStartPre=+nft-guard check`, so it never starts without a complete
  `table inet vdh_runner`.
- `vdh-runner-nft-guard.timer` checks every minute and stops the service (and with it the job VM) when the
  table is gone or flushed.
- F4: the service also has `ProtectProc=invisible` and `ProcSubset=pid`.

## Re-runs never let `runner` steer root (Argus F1)

provision.sh never creates, chowns, chmods or writes into a path that `runner` controls:

- Runner-owned dirs are created by `runner` itself. An existing one is only checked (a directory, not a
  symlink, owned by runner).
- The base image is staged in root-owned `/var/lib/vdh-runner-stage`.
- The golden image and its VM host key are promoted by reading them AS runner (`runuser -u runner -- cat`)
  into root-owned paths. The host key lines are validated.
- Registration is one call by root over the normal LAN path (forge via envoy-internal), so it works
  before envoy-forge exists. It writes `.runner` in root-only `/var/lib/vdh-runner-stage/reg`. Runner
  then writes its own `.runner` from it (umask 077, noclobber), the staged copy is removed, and root only
  checks the result. Jobs never use the LAN path: the runner service and the VMs reach the forge only via
  envoy-forge (hosts pin + nftables).
- The dispatcher boots no VM until the forge answers `/api/healthz` via envoy-forge, so it costs no CPU
  before then.
- `write_file` refuses symlink destinations.
- idle-poweroff never follows symlinks in `/run/forgejo-runner`.
- `tests/arch-container.sh` section G attacks each of these paths.

## Team boot vs Sander boot (AGR-115)

encryptssh makes `/bin/cryptsetup_shell` the login shell of the initramfs ssh server. The wrapper writes
`/run/team-boot` (`started_by=team`, `boot_id`) only when that ssh session opened the disk. A console
unlock never passes through it. switch_root carries `/run` into the booted system.

- **Team boot:** the controller unlocks, or Larry uses his unlock key.
- **idle-poweroff:** acts only when the marker carries THIS boot's id and:
  - uptime is at least 15 min (tsk-2026-12-23-503; was 30 min, before that 2 h) and the last runner job ended at least 15 min ago (was 60 min);
  - no forge job is waiting or running for this runner (tsk-2026-12-14-122). The box has no forge read access, so
    the Mini waker writes its own query result to `/run/vdh-queue/state` (tmpfiles dir owned by agent) over the
    agent ssh alias every 2 min while the box is up. Work found: KEEP ("poweroff skipped: N jobs waiting"). A failed
    query or a missing, stale (> 5 min) or foreign report is "unknown": KEEP until unknown for 30 min, then go on.
    `pka-run --off` runs the same query (`vdhwslin01-waker.py --queue-json`) through `queue_check` in the estate;
  - no provisioning is running (chg-2026-11-28-101). `provision.sh` rewrites
    `/run/vdh-runner/provisioning` (this boot's id and the uptime) before every step after preflight
    and removes it after a successful run. A lock of this boot that is younger than 2 h keeps the box
    on, so a tick between writing the new guard and restarting the sampler cannot power it off. A
    failed run leaves the lock to go stale after 2 h. A lock of another boot is ignored. A malformed
    lock of this boot (no `boot_id=`, a bad or future `since=`), or a lock or `/run/vdh-runner` that
    is a symlink, not a regular file/directory, or not owned by root, keeps the box on until a reboot
    clears `/run`. Only root can create that directory;
  - no job is running, and the last job ended at least 15 min ago;
  - nobody else uses the box. Every session with a class starting with `user` counts, except sessions
    for `agent` and `runner`. At most one local `seat0` session that began within 180 s of boot is
    ignored as the autologin. Any other counted session keeps the box on;
  - no ALSA PCM stream reports `RUNNING`. An unreadable PCM status keeps the box on;
  - no local input for 60 min once any input was seen this boot; with no input at all, 15 min watched is
    enough (tsk-2026-12-23-503). `vdh-input-sampler.service` samples the `xhci_hcd` interrupt count
    every 2 s and records input when the delta exceeds 2 × the quietest delta of the last 15 min + 4.
    The sampler runs as `vdh-sampler` on team boots and writes `/run/vdh-input/state`. Missing, stale
    (> 30 s), or foreign state keeps the box on, and both counts start no earlier than the sampler;
  - no logind `block` or `block-weak` inhibitor on `shutdown` is held. The script reads
    `systemd-inhibit --list` itself (an unreadable or unknown list keeps the box on) and then runs
    `systemctl poweroff --check-inhibitors=no`. systemctl's own check (`=yes`) also refuses on any
    logged-in user, and the tty1 autologin and agent ssh exist on every team boot (wq-157, 2026-11-27).
    Delay locks are still honoured by logind. pka-run claims live on the calling host only, so the box
    cannot see them; a running pka-run job holds a block shutdown inhibitor on the box (wq-221), which this check honours.
    Work over plain ssh as `agent` holds none: start long work with `pka-run`.

  Anything it cannot read means it keeps the box on.

## Waker (Mini, since 2026-11-03)

The in-cluster controller of 13-10 was removed on 14-10. It is replaced by `mini/vdhwslin01-waker.py`, which keeps
its decision logic and fail-closed rules. There is no cluster component, so no passphrase or unlock key is in the
cluster.

- **Every 2 min (launchd):**
  - probes 22/2222 with `nc`;
  - reads the forge queue: waiting and running jobs of org vdhict whose `runs_on` is a subset of
    `docker,x86-linux`. This is a read-only SQL query (`default_transaction_read_only`) on the forge-pg primary via
    the Mini's kubectl. Every forge API route that lists jobs needs org-owner rights, so no forge token is used
    (Argus D2).
- **When jobs wait and the box is off:**
  1. POST the local-only HA webhook. HA presses WoL and caps it at 4/day.
  2. Wait for 2222 (ssh alias `vdhwslin01-unlock`, pinned host key, StrictHostKeyChecking yes; no pin = refuse).
  3. Send `~/.config/vdhwslin01/team-luks.key` (the TEAM keyslot, B5 = a; never the owner's passphrase) as ssh
     stdin. The vdh-teamboot wrapper echoes the boot_id.
  4. Wait for 22.
  5. Write one change-log line.
- **Never:** it never touches a running box, and never unlocks a prompt it did not cause.
- **A failed wake is never silent.** Each failure writes one `executed` line with result `wake_failed` plus one ntfy
  message. The message has priority 1 and a `[night]` title from 23:00 to 07:00 (AGR-074). While the reason persists,
  the line and message repeat at most hourly. Reasons:
  - `no_unlock_prompt`, `passphrase_rejected`, `no_ssh_after_unlock`;
  - `cap_reached`, `no_host_key`, `webhook_error`, `queue_unreadable`;
  - `foreign_prompt_jobs_waiting`, `jobs_stuck_box_up`.
- **Secrets:**
  - the webhook id (`~/.config/vdhwslin01/ha-webhook-id`, from `mini/make-webhook-id.sh`) and the ntfy topic reach
    curl via `-K -` on stdin;
  - the passphrase reaches ssh via stdin;
  - none of them is ever printed or placed on argv.
- **Install (Argus B4):** `mini/install-waker.sh <commit>` takes the waker from a commit on origin/main (never the
  working tree), pins its sha256, the absolute kubectl and the change-log path in the plist, and loads nothing unless
  `--load` is given. Load only after Argus, Hestia's webhook, the HA cap readback (`mini/ha-cap-readback.sh`) and
  C8 (first attended reboot proves 2222 + /run/team-boot).
- **Pinned kubectl (wq-151, Argus P1 to P5, 2026-12-20):** the waker no longer points at a mise install that a prune or
  a Renovate bump can remove. `KUBECTL=<mise installs/.../kubectl> mini/install-waker.sh <commit> --load` (no default; a
  mise shim is refused, it fails under ssh) copies the binary to `~/.local/libexec/vdhwslin01-waker/kubectl` (0555),
  requires its sha256 to equal the official dl.k8s.io release checksum of its version, writes `kubectl_sha256`,
  `kubectl_version` and `installed_utc` to `INSTALLED` and `--kubectl-sha256` into the plist; the waker verifies that sha at
  every start and fails closed. `--load` boots the job out first (only when the log ends in `action=none` and no run is
  active), bootstraps, then runs `mini/waker-readback.sh` (state, last exit 0, a fresh plain jobs-query line, INSTALLED
  sha equal to the files, plist pins, `--queue-json` ok). Currency (AGR-029): `mini/waker-kubectl-check.sh` weekly; a copy
  more than one minor from the server, a newer patch of its minor, a sha that drifted or an age over 90 days is a defect and
  is fixed by a new install. Tests: `tests/install-waker.test.sh`.
- **Queue read:** `kubectl --context admin@vdhinfra-local` (C6). The narrow route (CNPG select-only view + ConfigMap
  + one-resource SA) is designed in `docs/design/vdhwslin01-waker-queue-narrow-route.md`, due within 30 days.
- **Rollback:** `launchctl bootout gui/$(id -u)/net.vdhict.vdhwslin01-waker`.

## Owner decisions 2026-11-03 (Larry 165632)

- **B5 = a, team LUKS keyslot.**
  - `owner/owner-session.sh` generates a 48-char random passphrase as root and adds it with `cryptsetup luksAddKey`.
    The owner types his own passphrase once at the prompt.
  - The slot is recorded in `/etc/vdh-runner/team-keyslot`, and the key is handed to agent at 0400.
  - `mini/teamkey-pull.sh` copies the key to the Mini (0400), verifies it, then shreds the box copy.
  - The waker reads only `team-luks.key`. The owner's own passphrase file leaves the Mini.
- **Standing sudo for `agent`.**
  - `/etc/sudoers.d/50-agent-team` is `NOPASSWD: ALL`, with the same logging as the runbook describes: journald,
    `/var/log/sudo-agent.log`, and output-only I/O logs in `/var/log/sudo-io/agent`.
  - Owner-installed, `visudo -cf` checked before install. Revoke: `sudo rm /etc/sudoers.d/50-agent-team`.
  - The 3 h window kit (`install-window.sh`, `90-agent-provision`) is retired. The team stages with
    `mini/team-stage.sh <commit>` and runs the unchanged wrapper.
- **Tailscale** is installed in the owner session only. Enable/up is a later team step with a single-use key.

## Residuals (written down, not fixed; Argus re-review 2026-11-03)

- **Standing sudo (new):** root on vdhwslin01, Sander's workstation with his desktop session and files, is reachable
  by whoever can use agent's ssh key. That includes myPKA through the Mini's shared uid 501. Mitigations proposed in
  evidence 63. Argus passed packet 63 with conditions (16:12Z). Done: M1 + M2 (restrict,pty and the MacBook `from=`), the
  consent warning, the client-data confirmation, the `owner-session.sh: OK` stop line, and the Time Machine exclusion.
  Due within 7 days of the sudo going live: Loki shipping + a daily scan (M3), a root-owned AuthorizedKeysFile, an
  owner credential inventory, and a runbook rule (no untrusted code as agent). Within 30 days: the M4 review and the
  M5 owner decision.

- **mypka-bot can run code in the job VM.** It has write on 6 vdhict repos (team `mypka-write`), so it can push a
  workflow and run code as root in the per-job VM. Its credentials live on the Mini and in the cluster. All other
  writers: evidence 54 (`post-run-checks.sh writers`).
- **The waker's integrity rests on uid 501.** The waker, its sha256 pin (in the plist and `INSTALLED`) and the plist
  sit in `$HOME`, writable by the shared uid 501 (Atlas and myPKA). The self-check catches drift and accidents, not a
  deliberate rewrite by that uid.
- **The narrow-route deadline counts from the waker's go-live.** The C6 narrow queue route
  (`docs/design/vdhwslin01-waker-queue-narrow-route.md`) is due 30 days after the waker is LOADED. Record that date in
  the change log when it happens.
- **Earlier Argus residuals:**
  - H2: autologin on team boots, up to 4×/day unattended (owner accepted 2026-10-13).
  - M2: any HA token can press the WoL button.
  - The Mini unlock-key line in `/etc/remote-unlock/authorized_keys` lacks `no-port-forwarding,…` (low; owner edit
    plus `limine-mkinitcpio`).
- **Open with the owner:** B1 (org secrets) and B5 (passphrase route a/b).

## Tests

- Offline: `tests/run-all.sh`, which covers shellcheck, build sync, the idle-poweroff unit tests, the remote-unlock
  fixtures (incl. the box's measured HOOKS line), the Mini waker tests (`tests/test_waker_mini.py`, on /usr/bin/python3
  3.9 and python3), the revive invariants and the secret scan.
- Real Arch userland: `tests/arch-container.sh` in a throwaway Arch pod. It runs the dry-run, the real
  container-capable steps, idempotency, the built initramfs, the wrapper under the initramfs busybox, and
  the F1 attacks.
- Real kernel nftables: `tests/nft-kernel.sh` in a throwaway pod with NET_ADMIN in its own netns. It
  covers `nft -c`, the load, behaviour as runner vs root, and the guard against the real `nft list`
  (delete or flush -> stop).
- **Box-only (after Sander's run):**
  - R5: run two jobs back to back. The second sees no file from the first, and mount/lsblk/virtio are clean.
  - R6/C8: T2–T5 as a workflow job.
  - First team wake: `/run/team-boot` plus the boot_id in the controller event.
  - A Sander boot: `journalctl -t vdh-teamboot` says `started_by=sander`.
  - An ssh over WireGuard shows the peer IP as source in `journalctl -u sshd`.

## Rollback

- Box: `sudo ./provision.sh --uninstall`. Then kill the LUKS keyslot by hand (it asks for a remaining
  passphrase) and delete the runner on the forge.
- Mini: `launchctl bootout gui/$(id -u)/net.vdhict.vdhwslin01-waker`, then move the plist to
  `~/Library/LaunchAgents.retired/`.
