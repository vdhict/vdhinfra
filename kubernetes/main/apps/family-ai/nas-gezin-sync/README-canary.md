# nas-gezin-sync (test profile), canary notes

State: built, suspended, NOT wired into `../kustomization.yaml`, nothing applied. Design: option B of
the 2026-12-20 NAS family folders design (tsk-2026-09-26-005).

Before the canary: (1) shares `gezin-test` and `gezin` exist on the NAS via `hack/ops/nas-family-photos-plan.py
--share gezin-test --execute` (preflight first; same team route as the photo share, chg-2026-12-21-955); (2) SMB users and write rights per
person are set in DSM by hand (the script cannot reach user APIs); (3) add `./nas-gezin-sync/install.yaml` to
`../kustomization.yaml`; (4) unsuspend once, check the file arrives in the profile workspace and that `touch` on
`/nas/*` fails; (5) rollback: suspend, remove the line, `--share gezin-test --rollback --execute`.

Check before step 4 that `/opt/data/workspace` exists on the profile volume: the job mounts it as a subPath, and the
kubelet creates a missing one as root. The copy script never follows a symlink and stops at 500 MB or 5000 files per
target, or when less than 512 MB would stay free (test: `python3 hack/ops/test-nas-gezin-sync.py`).

Before a share with a real child's own files exists: the NFS rule is per node, so any pod that may mount an inline
`nfs:` volume can read every share. Refuse inline NFS volumes in this cluster first (Argus, 2026-12-21).
