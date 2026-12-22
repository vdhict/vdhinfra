# Runbook: Talos and Kubernetes upgrades (track F)

- Replaces `docs/runbooks/talos-upgrade-1.13.4.md` (moved to `docs/archive/`; its 12 deltas are in the plan §5.5).
- Plan and dates: `docs/design/track-f-cluster-update-plan-20261212.md`. Card tsk-2026-12-06-301.
- Next nights, Cilium 1.20 (29-12) and Kubernetes 1.36 (30-12): `docs/runbooks/cilium-1.20-and-k8s-1.36-nights.md`.
- Tool: `hack/ops/track-f-step.sh` runs one step with its gates. This runbook says when to run it, what to commit
  first, and what to do when it stops.
- Regime: AGR-109, tests are the gate. On top of that, Atlas requires one Argus verdict per F2/F3/F4 step
  before the real run. The wrapper and this runbook were reviewed once by Argus as a new runbook and guard.
- Author: Heph (k8s-engineer), 2026-12-12.

## 1. What the wrapper does

```
track-f-step.sh [--dry-run] F2 --from v1.35.3 --to v1.35.12
track-f-step.sh [--dry-run] F3 --node <hostname> --from <talos> --to <talos> [--cnpg-switchover]
track-f-step.sh [--dry-run] F4 --from v1.35.12 --to v1.36.8
track-f-step.sh snapshot <label>
```

| Phase | Real run | `--dry-run` |
|---|---|---|
| Pre-check (§3) | yes; one red line ends the run before anything changes (exit 3) | yes; this is all it does |
| Change record, `ops lock cluster-track-f`, night lock (`atlas-night-lock.sh`) | yes; the lock is **kept** after a halt (exit 5) or render drift, so the next step cannot start (Argus C5); release by hand after review | no |
| etcd snapshot + readback (§4) | yes; red ends the run (exit 6) | no |
| Action | `upgrade-k8s` (F2/F4) or `apply-config --mode=no-reboot` + `talosctl upgrade` (F3) | no (only `upgrade-k8s --dry-run` / `apply-config --dry-run`) |
| Post-check with timeouts (§5) | yes | no |
| Automatic rollback (§6) | F2: yes. F3: yes, except the cases in §6. F4: halt | no |
| ntfy | only on rollback or halt; priority 1 (silent) 23:00-07:00 | never |
| Change-log lines (`opslog.sh`) | new, then one `executed` per action, `validated`, `closed` / `rolled_back` | none |
| Evidence | `~/backups/vdhinfra-private-20261206/ops/evidence/tsk-2026-12-06-301/track-f-<step>-<node>-v<to>-<UTC>.txt`, write-once, **private** (Argus C3; the wrapper refuses an evidence dir inside the repo) | same, with `dryrun-` in the name |

Exit codes: 0 green, 2 usage, 3 pre-check red (nothing changed), 4 rolled back, 5 halted (a human is needed),
6 snapshot red (nothing changed).

Run it from the Mini, in a checkout of `origin/main` (the wrapper refuses a real run when the talos directory or
the script differ from main), after `eval "$(mise env -s bash)"` (talosctl 1.14.4, etcdutl 3.7.4 from
`github:etcd-io/etcd`, talhelper, kubectl). Talos access: `~/.talos/config` (the `kubernetes/main/talosconfig`
path in `.justfile` does not exist; talosctl falls back to `~/.talos/config`). The wrapper always passes
`-e` with all control-plane IPs, minus the node being upgraded, so the API stays reachable while
master01 (the only endpoint in `~/.talos/config`) reboots.

Unattended night runs: start it in a detached tmux session or a launchd one-shot at the slot time. The wrapper
enforces the slot itself: night steps start only between 01:00 and 04:59 and day steps between 07:00 and 19:59.
There is no date stop (the holiday stop of 12-12 was withdrawn by the owner on 22-12-2026); `FREEZE_FROM` and
`FREEZE_TO` in the wrapper can set one again. A step with possible user impact is asked first.

## 2. The commit that goes with a step (the downgrade footgun)

`talosctl upgrade-k8s` writes the new Kubernetes images into the live machine config. If Git still says the old
version, the next `apply-config` from Git silently downgrades kubelet and the control plane. So:

- **F2 and F4:** the commit that sets `kubernetesVersion` in `kubernetes/main/talos/talenv.yaml` to the target
  **is** the step. Push it to main right before the run (Flux does not apply the talos directory, so the commit
  alone changes nothing on the cluster). The wrapper refuses a real run unless `origin/main` carries the target.
  On rollback the wrapper reverts that commit on main itself.
- **F3:** one commit per sub-step sets `talosVersion` (and in F3.0 the six `talosImageURL` lines from
  `installer/` to `metal-installer/`). `kubernetesVersion` stays what is live. The wrapper refuses when
  talenv's `kubernetesVersion` differs from the live kubelet, and it renders the config and runs
  `apply-config --dry-run` against the node: any diff line other than the install image is a red pre-check
  (counted, never shown; the full diff stays 0600 in the render dir, see §9).
- After F2/F4 the wrapper renders Git again and runs `apply-config --dry-run` on all 6 nodes. Any diff is a WARN
  that **blocks the next step** until Git is fixed. It does not trigger a rollback, because service is green.

Commit examples:

```bash
# F2 (evening before the night slot, Fri 18-12; slot Sat 19-12 01:00, fallback Sun 20-12)
sed -i '' 's/^kubernetesVersion: v1.35.3$/kubernetesVersion: v1.35.12/' kubernetes/main/talos/talenv.yaml
git commit -m "feat(talos): kubernetes v1.35.12 (track F F2)" kubernetes/main/talos/talenv.yaml && git push origin HEAD:main

# F3.0 (before the first node, Mon 21-12)
sed -i '' 's/^talosVersion: v1.12.6$/talosVersion: v1.12.12/' kubernetes/main/talos/talenv.yaml
sed -i '' 's#factory.talos.dev/installer/#factory.talos.dev/metal-installer/#' kubernetes/main/talos/talconfig.yaml
```

The `just main talos apply-node` recipe reads `clusterconfig/<node>.yaml`, but talhelper writes
`clusterconfig/vdhinfra-<node>.yaml`. Do not use that recipe for track F. The wrapper renders into
`~/.local/state/track-f/work/render-<tag>-<UTC>/` (0700, outside `config/talos-backups`), applies the right file
from there, and on exit moves the dir to `~/.local/state/track-f/aside/` for the retention script (§9). No render
stays in the backup dir.

## 3. Pre-check (every run, also `--dry-run`)

Tools and talosconfig; git (talos dir and script equal `origin/main`); slot window and date stop (if set); ops lock
free; backup dir `0700` with at least 5 GB free; talenv guard (§2); etcd 3 members, no errors, one leader, raft
index converged; Ceph HEALTH_OK (or only the chronic BLUESTORE_SLOW_OP_ALERT / DB_DEVICE_STALLED_READ_ALERT),
all PGs active+clean, 3 OSDs up/in, 3 mons; Flux: every non-suspended Kustomization and HelmRelease Ready
(polled up to 10 min, because each push to main, opslog lines included, starts a short reconcile wave);
CNPG `postgres16` healthy with ready = instances, last backup under 24 h; VolSync home sources
(home-assistant, zigbee2mqtt, zwave-js-ui, node-red, esphome) synced within 75 min. They run hourly, so this
is the pre-step VolSync run and no manual trigger is written. Then the home canary (§5.1).

F2/F4 extra: every kubelet on `--from`; F2 must stay inside one minor, F4 must be exactly one minor;
`upgrade-k8s --dry-run --pre-pull-images=false` exits 0 and Talos reports the versions compatible; prune or
delete lines are counted (the real run always uses `--manifests-no-prune`, because CoreDNS is Helm-managed and
disabled in Talos).

F3 extra: the target node on `--from`, all nodes on `--from` or `--to`, at most one minor; Factory serves
`metal-installer/<schematic>:v<to>`; placement of HA, zigbee2mqtt, mosquitto, zwave-js-ui and the CNPG primary.
If the CNPG primary is on the node, the run needs `--cnpg-switchover`. Then render and `apply-config --dry-run`
(§2).

## 4. etcd snapshot (every real run)

`talosctl -n <a CP that is not being upgraded> etcd snapshot config/talos-backups/etcd-track-f-<tag>-<UTC>.db`,
mode 0600. Readback: `etcdutl snapshot status -w json`. The file must be over 100 MB (the DB is ~270 MB) and hold
over 1000 keys (8275 on 12-12). Red ends the run before any change. The snapshot holds every Secret: it never
goes into a repo, chat or upload. Self-test on 2026-12-12 03:52 UTC: 269,574,176 bytes, 8275 keys, storage
version 3.6.0, mode 600.

**Encryption (C4 v2; FileVault stays off by owner choice, 10-09, for unattended boot after a power cut).** Right
after the readback (`etcdutl snapshot status` runs on the plaintext) the wrapper writes
`etcd-track-f-<tag>-<UTC>.db.age` with `age -r <recipient>`. The recipient is the one public key in
`config/talos-backups/RECIPIENT.age-pub`; the private key lives only in 1Password (item `talos-backup-age-key`,
vault `Employee` of the owner's VDH account (not `Private`), not `home-infra`: the agent service account can read all of
`home-infra`), never on the Mini. Check: age header `age-encryption.org/v1` and size >= plaintext.
- Recipient file missing or invalid: **F2 runs with a WARN** (plaintext only); **F3 and F4 refuse** at
  pre-check (exit 3, before lock, snapshot or change).
- The wrapper never deletes. The plaintext `.db` stays until `hack/ops/track-f-backup-retention.sh --apply`
  removes it (class B, only when its `.age` sibling is valid).
- Talos renders go to `~/.local/state/track-f/work` (mode 0700) and are moved to `aside/` on exit; the retention script cleans them up (no render dirs in `config/talos-backups`).

## 5. Post-check and timeouts

### 5.1 Home canary (green = all)

HA `GET /api/` returns 200 (token from `config/hasskey`, passed to curl on stdin, never printed);
`binary_sensor.zigbee2mqtt_bridge_connection_state` = `on`; pods `home-assistant`, `zigbee2mqtt`, `mosquitto`,
`zwave-js-ui` Ready; `postgres16` in healthy state.

### 5.2 F2 / F4

| Check | Timeout |
|---|---|
| `upgrade-k8s` exit 0 (F4: one automatic restart; Sidero says it is safe to restart) | 60 min |
| all 6 kubelets on the target and Ready | 20 min |
| kube-apiserver, kube-controller-manager, kube-scheduler on the target on all 3 CPs, Ready | 10 min |
| apiserver `/readyz` ok | 10 min |
| etcd 3/3 healthy | 10 min |
| home canary green | 20 min |
| Flux all Ready | 15 min |

### 5.3 F3 (per node)

| Check | Timeout |
|---|---|
| node Ready on the target Talos version | 15 min |
| worker: its OSD up | 15 min |
| CP: etcd 3/3 healthy, then `/readyz` | 10 min + 5 min |
| home canary green | 20 min |
| worker: Ceph back to all PGs active+clean | 60 min (red here is a **halt**, not a rollback) |

## 6. Rollback and halt

| Step | Trigger | What happens |
|---|---|---|
| F2 | any red line in §5.2, except Flux-only (next row) | `upgrade-k8s --from <to> --to <from> --manifests-no-prune` (full output 0600 in the backup dir; evidence gets the same `update/error` filter as the forward run), revert of the step's talenv commit on main, wait for kubelets, control plane and canary on the old version (20/10/20 min). Green: exit 4 + ntfy. Not green: halt. A patch downgrade inside one minor needs no etcd restore. Evidence that `upgrade-k8s` accepts it: `~/backups/vdhinfra-private-20261206/ops/evidence/tsk-2026-12-06-301/track-f-C1-downgrade-dryrun-1.35.3-to-1.35.2-20261212T040035Z.txt` (dry run 1.35.3 to 1.35.2: rc 0, 6 compatible, 15 updates, 0 prune; not exercised end to end). |
| F2 / F4 | **Flux not Ready after 15 min while the home canary is green** | **Halt, not a rollback** (Argus C2): Flux can go red for reasons outside the step (an unrelated merge), and a rollback would move the control plane for nothing. The not-Ready list goes into the evidence. Flux red **and** canary red: the F2 rollback above. |
| F3 | node not Ready on target in 15 min; worker OSD not up in 15 min; CP etcd/readyz red; canary red 20 min after Ready | `talosctl -n <ip> rollback` (boots the previous A/B partition), wait 15 min for Ready on `--from`. Green: exit 4. Not: halt and DR runbook §B.3 (replace one node). |
| F3, worker | Ceph not clean 60 min after the node | **Halt** (one more reboot means more backfill). Hold the mixed-version cluster, which is a supported state. |
| F3.2, last CP | anything red on the third CP going 1.13 to 1.14 | **Halt.** Talos 1.14.8 brings etcd v3.7.4 (etcd is not pinned in our config). Once all three CPs run 3.7, a `talosctl rollback` to 1.13 (etcd 3.6) is not safe. The first two CPs still get the automatic rollback. |
| F4 | any red line in §5.2 | **Halt.** A Kubernetes minor is not rolled back with talenv. |

### 6.1 Manual recovery after an F3.2 or F4 halt (etcd restore)

This is manual because it resets etcd and throws away every cluster write since the snapshot. Rehearsed on 2026-12-21 on a
test cluster (3 CPs, 2 workers, Talos 1.14.8, Cilium with IPsec; `hack/ops/etcd-restore-rehearsal/`): from 1.36.8 back to
1.35.12, twice. Running pods kept serving; the API was away for about 2 minutes with a 10 MB database (production: 238 MB
before the defrag of 2026-12-21, 139 MB after, so expect longer). Round 1 used the plain snapshot and new pods hung; round 2 used step 3 and new pods started at once.

Steps marked (not rehearsed) come from the review of 2026-12-21; the test cluster had no Flux, CNPG, Rook or HA.

0. Loopback rule on every node (tsk-2026-12-21-505): `talosctl -n <node IP> -e <node IP> get routingrulestatus` lists
   `127.0.0.0/8`. This works without the Kubernetes API. Without the rule no new Cilium pod starts.
1. (not rehearsed) Stop the writers. `flux suspend` of the root is not enough: the other Kustomizations and all HelmReleases
   keep reconciling, and the restore brings back the state from before the suspend. So:
   - first revert the cause in git (for F4 the talenv commit) and check that the `deploy` branch has the revert, so that a
     Flux that does wake up applies the right thing;
   - then scale to 0, in this order: `flux-system/flux-operator`, `source-controller`, `kustomize-controller`,
     `helm-controller`; `database/cloudnative-pg`; `rook-ceph/rook-ceph-operator`. Databases and Ceph keep running.
   If the API is already gone, do only the git part here; step 6 does the scaling.
2. For F4: render the old config, then `talosctl apply-config --mode=no-reboot` on the three CPs, so they get the old
   control-plane images.
3. Decrypt the snapshot (§6.2) in one ssh session on the Mini and stay in it: `$D` exists only there. Raise the revision:
   `etcdutl snapshot restore "$D/etcd.db" --data-dir "$D/bump" --bump-revision 1000000000 --mark-compacted`; the file to use is
   `$D/bump/member/snap/db`. **Why:** a plain restore puts the revision back, while kubelets and controllers wait for a newer
   one. The cluster then says Ready, but new pods stay Pending. `etcdutl version` must be the same minor as etcd in Talos (3.7).
4. Keep the present state first; the reset cannot be undone:
   `talosctl -n 172.16.2.84 -e 172.16.2.84 etcd snapshot "$D/before-reset.db"`. If etcd no longer answers:
   `talosctl -n <CP> -e <CP> cp /var/lib/etcd/member/snap/db "$D/before-reset"`. Check it with `etcdutl snapshot status`.
   No copy: stop and decide with the owner.
   Then, with the snapshot of step 3 verified and the owner informed, on 172.16.2.84, .85 and .86 at once:
   `talosctl -n <CP> -e <CP> reset --graceful=false --reboot --system-labels-to-wipe=EPHEMERAL --wait=false`.
   This wipes all of `/var` on that node, not only etcd. Measured 2026-12-21: the CPs hold no Rook mon, OSD or local PV; check
   again before you do it. Wait until `talosctl -n <CP> -e <CP> service etcd` says `Preparing` on all three.
5. `talosctl -n <one CP> -e <that CP> bootstrap --recover-from="$D/bump/member/snap/db" --recover-skip-hash-check`; the other
   CPs join by themselves. The hash check must be skipped because step 3 changed the file.
6. (not rehearsed) As soon as `kubectl get --raw /readyz` answers: scale the six controllers of step 1 to 0 again. The
   restore brought their old replica counts back, so they may run for a few seconds; the git revert covers that gap.
7. For F4: apply the old config to each worker (`apply-config --mode=no-reboot`). **Not** `upgrade-k8s --to <old>`: Talos
   refuses it ("unsupported upgrade path 1.36->1.35"). Node objects show the old version from the snapshot at first, so
   read the real one with `talosctl get kubeletspec`.
8. Prove it with new work, not with `Ready`: a new Deployment with a Service on every worker must start and answer.
9. (not rehearsed) Compare what etcd remembers with what really runs, before any operator comes back:
   - **CNPG:** per cluster `.status.currentPrimary` against the pod where `select pg_is_in_recovery()` is `f`. Different (a
     switchover after the snapshot): do not start the operator; correct the status first.
   - **Rook:** `rook-ceph-mon-endpoints` against `ceph mon dump`, and `ceph status`.
   - **Volumes:** a PVC made after the snapshot is gone from the API while its image still exists; a PVC deleted after the
     snapshot is back without data. List both; delete nothing.
10. Scale back up: Rook, then CNPG (each healthy before the next), then the Flux controllers, `flux-operator` last. Check all
    §5.2 lines on the old version, then run `track-f-step.sh --dry-run` for the step to get a full gate read.
11. `mv "$D" ~/.local/state/track-f/aside/restore-<UTC>`: it holds plaintext cluster secrets. The retention script deletes it.

**Proven before F4 (2026-12-22):** a real `.age` snapshot opens with the owner's key (§6.2).

### 6.2 Decrypting a snapshot (the private key never touches the Mini's disk)

The owner fetches the age identity with the 1Password CLI (app unlocked) on vdhnblin01 or the MacBook (vdhmbp01) and
pipes it over ssh into `age -d -i -` on the Mini. 1Password sends the item as JSON; `grep` passes only the key line on to
`age`. The key exists only in the pipe: never write it to a file. The decrypted snapshot goes to a fresh `mktemp -d`
under the Mini's `$TMPDIR` (the secret-guard hook allows decryption only there or in a session scratchpad; over ssh
`$TMPDIR` can be unset, so the block uses `getconf DARWIN_USER_TEMP_DIR`) and is moved to `~/.local/state/track-f/aside/`
when done.

```bash
# on vdhnblin01 or the MacBook; <vdh-account> as shown by `op account list`; on vdhnblin01 the ssh alias is mini-host
SNAP=etcd-track-f-<tag>-<UTC>.db.age
env -u OP_SERVICE_ACCOUNT_TOKEN op item get talos-backup-age-key --account <vdh-account> --vault Employee \
  --format json --reveal | ssh vdhmini01 "
  export PATH=/opt/homebrew/bin:\$HOME/.local/share/mise/shims:\$PATH
  cd ~/Code/homelab-migration/vdhinfra && eval \"\$(mise env -s zsh)\"
  D=\$(mktemp -d \"\$(getconf DARWIN_USER_TEMP_DIR)track-f-restore.XXXXXX\"); chmod 700 \"\$D\"
  grep -oE 'AGE-SECRET-KEY-[A-Z0-9-]+' | head -1 |
    age -d -i - -o \"\$D/etcd.db\" \"\$HOME/Code/homelab-migration/config/talos-backups/$SNAP\" &&
    etcdutl snapshot status \"\$D/etcd.db\" -w table && echo \"decrypted: \$D/etcd.db\""
```

Then, on the Mini, optionally prove the file restores as etcd data (`etcdutl snapshot restore "$D/etcd.db"
--data-dir "$D/restore-check"`; on Talos the real restore is `talosctl bootstrap --recover-from`, §6.1 step 5).
Afterwards: `mv "$D" ~/.local/state/track-f/aside/restore-<UTC>` and the retention script deletes it (class E).

Proven on 2026-12-22 from vdhnblin01 with the real key: a `.db.age` snapshot opened, 9423 keys, revision 367024135,
equal to the plaintext copy, which was then deleted. From the MacBook the same command applies; it was not run there.
The age and etcdutl steps alone were also tested on 2026-12-12 with a throwaway keypair (sha256 equal,
`etcdutl snapshot restore` rc 0).

## 7. Night and day, node order (F3)

Default classes come from the plan §1.1 and are re-read by the wrapper: node01 and node03 always night (node01:
CNPG primary + mosquitto; node03: HA, zigbee2mqtt, zwave-js-ui pinned to the Aeotec USB stick, NUT); node02 and
the three CPs day, unless placement puts a home workload or the CNPG primary on them (then night). Order per
sub-step: node02, master01, master02, master03 (day); node01 with `--cnpg-switchover`, then node03 (night).
One node at a time; the next only after the previous exited 0.

`--cnpg-switchover` sets `status.targetPrimary` on `postgres16` to a Ready replica on another node (what
`kubectl cnpg promote` does; the plugin is not installed) and waits 10 min for a healthy new primary. This path
has not run yet. Run it once in daytime as its own action before the F3.0 night (Mon 21-12, after node02), and
watch HA during the switchover.

## 8. What is tested (2026-12-12, all read-only except the snapshot file)

All files below are in `~/backups/vdhinfra-private-20261206/ops/evidence/tsk-2026-12-06-301/` (moved out of the public tree 12-12, Argus C3).

| Test | Result | Evidence |
|---|---|---|
| F2 dry-run v1.35.3 to v1.35.12 | green (2 expected WARN: talenv commit pending, script not yet on main); upgrade-k8s plan 0 prunes | `track-f-F2-v1.35.12-dryrun-20261212T035249Z.txt` |
| F2 dry-run during a Flux reconcile wave | red on Flux, which led to the 10-min poll | `...-dryrun-20261212T035059Z.txt` |
| F2 crossing a minor (1.36.8) | red: "crosses a minor" + upgrade-k8s refuses | `track-f-F2-v1.36.8-dryrun-20261212T035300Z.txt` |
| F4 to 1.36.8 on Talos 1.12 | red: upgrade-k8s dry-run refuses (Talos 1.12 supports up to 1.35) | `track-f-F4-v1.36.8-dryrun-20261212T035309Z.txt` |
| F3 node02 dry-run, main as-is | red: install image still `installer/...:v1.12.6` (F3.0 commit pending) | `track-f-F3-vdhclu01node02-v1.12.12-dryrun-20261212T035318Z.txt` |
| F3 node02 with the F3.0 edits applied locally (not committed) | green; diff = exactly the install image line | `...-dryrun-20261212T035335Z.txt` |
| F3 node02 with a wrong local `kubernetesVersion` (downgrade simulation) | red: 2 diff lines besides the install image | `...-dryrun-20261212T035346Z.txt` |
| F3 node01 | night class; red without `--cnpg-switchover` (primary + mosquitto there) | `track-f-F3-vdhclu01node01-v1.12.12-dryrun-20261212T035323Z.txt` |
| snapshot self-test | 269 MB, 8275 keys, readback OK, mode 600 | `track-f-snapshot-selftest-20261212T035242Z.txt` |
| C1: patch downgrade 1.35.3 to 1.35.2 (`upgrade-k8s --dry-run`) | rc 0, 6 compatible, 15 updates (3 apiserver, 3 controller-manager, 3 scheduler, 6 kubelet), 0 prune | `track-f-C1-downgrade-dryrun-1.35.3-to-1.35.2-20261212T040035Z.txt` |
| retention script dry run (`--keep 2`) | lists 5 entries to retire, deletes nothing; refuses a non-numeric `--keep` | §9 |
| C4 v2: snapshot + age encrypt (TEST recipient) | PASS readback, `.age` header ok, size >= plaintext | `track-f-snapshot-agetest-20261212T054119Z.txt` |
| C4 v2: decrypt (identity on stdin) + `etcdutl snapshot status` + sha256 | same hash/revision/keys (7298), sha256 equal | `track-f-C4v2-age-roundtrip-20261212T054147Z.txt` |
| C4 v2: `etcdutl snapshot restore` of the decrypted copy | rc 0, member/snap + member/wal | `track-f-C4v2-etcdutl-restore-check-20261212T054256Z.txt` |
| C4 v2: F2 dry-run without recipient | green with WARN "snapshot stays plaintext" | dry-run evidence 2026-12-12 ~05:42 UTC |
| C4 v2: F3 dry-run without recipient | red "required from F3 on"; render dir moved to `~/.local/state/track-f/aside/`, 0 new `render-*` in the backup dir | dry-run evidence 2026-12-12 05:42 UTC |
| Git render vs live, all 6 nodes | 0 diff lines (Git equals what runs) | `apply-config --dry-run`, measured by hand 12-12 03:4x UTC |

Not yet exercised: the real action and rollback paths (by design they only run in a slot), the CNPG
switchover. The etcd restore was rehearsed on 2026-12-21 (§6.1), on a test cluster with its own data.

## 9. Key material retention (Argus C4, before F3)

FileVault stays off on the Mini (owner, 10-09: unattended boot after a power cut). Plaintext key material must
therefore not stay on disk: snapshots are kept only as `.age` (§4), and renders live outside the backup dir and
are deleted after the step. After each green step, and right after the last node of a round, Heph runs `hack/ops/track-f-backup-retention.sh` (dry run,
read the list), then `--apply`. Literal paths only (`config/talos-backups`, `~/.local/state/track-f`); it refuses
while the `cluster-track-f` lock is held, so a halted step keeps its material.

| Class | What | Action |
|---|---|---|
| A | `etcd-track-f-*.db.age` (step snapshots) | keep the 2 newest |
| S | `etcd-track-f-snapshot-*.db.age` (self-tests, may be encrypted to a test key) | delete |
| B | plaintext `etcd-track-f-*.db` with a valid `.age` sibling | delete |
| C | plaintext snapshot without `.age`, and the legacy `etcd-pre-chg-2026-10-05-012.db` | delete only with `--include-unencrypted` (Atlas, after the encryption check) |
| D | legacy `config/talos-backups/render-*/` (before C4 v2) | delete |
| E | `~/.local/state/track-f/{work,aside}/render-*/`, `aside/restore-*/` | delete |
| F | `upgrade-k8s-*.txt|.log`, `talos-upgrade-*.log` | keep the 2 newest per pattern |
| - | the 2026-10-05 node machine-config copies | reported, never touched (Atlas/owner decision) |

Dry run on 2026-12-12 05:4x UTC: 13 entries (11 without `--include-unencrypted`), nothing deleted.

## 10. F2 checklist (night Fri 18 to Sat 19-12; revised 2026-12-14, F2 stopped on 14-12 at the pre-check: age public key missing, owner's MacBook, earliest Thu 17-12 evening)

1. After the age key exists (Thu 17-12 evening at the earliest): `eval "$(mise env -s bash)"`, then run
   `hack/ops/track-f-step.sh --dry-run F2 --from v1.35.3 --to v1.35.12` from a checkout of origin/main. Green
   except the talenv WARN.
2. Argus F2 verdict: GO with conditions, `~/backups/vdhinfra-private-20261206/ops/evidence/tsk-2026-12-06-301/argus-trackf-wrapper-F2-20261212T035917Z.md`. C1, C3 and the C2 halt rule are in this branch. On Atlas's side for C2: Renovate stays in dryRun until after F2.
3. Fri 18-12 evening: push the talenv commit (§2). Rerun the dry-run: 0 WARN on talenv.
4. Sat 19-12 01:00 sharp (fallback Sun 20-12 01:00; not later, Argus A7): `caffeinate -i hack/ops/track-f-step.sh F2 --from v1.35.3 --to v1.35.12` in a detached tmux session.
5. Morning: exit code and evidence in the digest; `kubectl get nodes` shows v1.35.12 everywhere.

— Heph
