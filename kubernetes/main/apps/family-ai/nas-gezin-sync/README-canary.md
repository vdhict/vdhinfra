# nas-gezin-sync (test profile), canary notes

State 2026-12-21: built, suspended, NOT wired into `../kustomization.yaml`; canary step 1 passed (2 files copied, symlink skipped, write and delete refused by the NAS), everything rolled back. Design: option B of
the 2026-12-20 NAS family folders design (tsk-2026-09-26-005).

The canary has two steps, so that the first one never touches a real share.

Step 1, test share only (what `app/` holds now). Script: `python3 -I hack/ops/nas-family-photos-plan.py`.
1. `--share gezin-test --preflight`, then `--share gezin-test --execute` (NFS read-only).
2. Put the test files there without a DSM user: `--share gezin-test --canary-nfs rw --execute`, then a one-off job in the
   throwaway namespace writes a file, a subfolder and a symlink, then `--canary-nfs ro --execute`, then a second
   job there tries to write again. Pass: that write is refused (its mount is read-write, so this proves the NAS rule).
   Such a directory under `apps/` is applied by directory scan (example: `apps/fp-canary` in PR 238 to 240): take each job out of git once it has run, or Flux starts it again. The
   jobs are seen by nfs-guard (audit only): note the hits on tsk-2026-12-21-137.
3. Add `./nas-gezin-sync/install.yaml` to `../kustomization.yaml` and set `suspend: false`. Pass: the file and the
   subfolder are in `workspace/school`, the symlink is not, and the next run copies 0.
4. Way back: `suspend: true`, take the line out, remove the copies from `workspace/school`, empty the share with a job
   (rw again; the job prints `files left=0`, because the usage field is in MB and rounds a small file to 0), then
   `--rollback --execute`. Before 04:55: after the first scheduled snapshot the script refuses, then it is by hand in DSM.

Step 2, the family share. First: step 1 passed, nfs-guard refuses instead of audits (tsk-2026-12-21-137), and share
`gezin` exists (`--share gezin --execute`; the script never removes it). Add `components: [../gezin]` to
`app/kustomization.yaml`; the manifest test in `hack/ops/test-nas-gezin-sync.py` goes red then, on purpose, and is changed
in the same PR. SMB users and write rights per person are set in DSM by hand (the script cannot reach user APIs). Way
back: take the component line out and remove `workspace/gezin` from the profile (the job never deletes).

The same step 2 conditions apply to each personal folder. Start with `profiel-1`, then roll out `profiel-2` and
`profiel-3` separately. Create the matching `gezin-profiel-N` share and add its owner by hand in DSM. Only `admin`
gets access from the script. Add one line such as `- ../profiel-1` under `components` in `app/kustomization.yaml`.
Check `dependsOn` in `install.yaml` and add the profile's dependency if needed (currently `family-ai-hermes`).
Each job starts suspended. Unsuspend only that profile in its `job/kustomization.yaml`. It copies the personal
share to `workspace/school` and `gezin` to `workspace/gezin`. Remove the component line to stop future syncs.

An init step makes `workspace` on the profile volume as the profile's own uid (the kubelet would make it as root).
The copy script never follows a symlink and stops at 500 MB or 5000 files per
target, or when less than 512 MB would stay free (test: `python3 hack/ops/test-nas-gezin-sync.py`).

Before a share with a real child's own files exists: the NFS rule is per node, so any pod that may mount an inline
`nfs:` volume can read every share. Refuse inline NFS volumes in this cluster first (Argus, 2026-12-21).
