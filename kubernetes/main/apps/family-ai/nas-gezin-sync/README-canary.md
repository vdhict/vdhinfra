# nas-gezin-sync (test profile), canary notes

State: built, suspended, NOT wired into `../kustomization.yaml`, nothing applied. Design: option B of
the 2026-12-20 NAS family folders design (tsk-2026-09-26-005).

The canary has two steps, so that the first one never touches a real share.

Step 1, test share only (what `app/` holds now):
1. `python3 -I hack/ops/nas-family-photos-plan.py --preflight`, then `--share gezin-test --execute` (NFS read-only).
2. Put the test file there without a DSM user: `--share gezin-test --canary-nfs rw --execute`, a one-off job in the
   throwaway namespace fp-canary writes a file, a subfolder and a symlink, then `--canary-nfs ro --execute`. The job is
   seen by nfs-guard (audit only): note its hits on tsk-2026-12-21-137.
3. Add `./nas-gezin-sync/install.yaml` to `../kustomization.yaml` and unsuspend once. Pass: the file and the subfolder
   are in `workspace/school`, the symlink is not, and `touch` on `/nas/home` fails.
4. Way back: suspend, take the line out, empty the share with a job (rw again), then `--rollback --execute`. Do this
   before 04:55: the rollback refuses a share that has a scheduled snapshot.

Step 2, the family share: only after step 1 passed and share `gezin` exists (`--share gezin --execute`; the script never
removes it). Add `components: [../gezin]` to `app/kustomization.yaml`. SMB users and write rights per person are set in
DSM by hand (the script cannot reach user APIs). Way back: take the component line out again.

Check before unsuspending that `/opt/data/workspace` exists on the profile volume: the job mounts it as a subPath, and the
kubelet creates a missing one as root. The copy script never follows a symlink and stops at 500 MB or 5000 files per
target, or when less than 512 MB would stay free (test: `python3 hack/ops/test-nas-gezin-sync.py`).

Before a share with a real child's own files exists: the NFS rule is per node, so any pod that may mount an inline
`nfs:` volume can read every share. Refuse inline NFS volumes in this cluster first (Argus, 2026-12-21).
