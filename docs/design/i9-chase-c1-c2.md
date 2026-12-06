# I9 chase round to the cluster: Atlas's half (C1 + C2), staged

Status: built and tested, NOT loaded. Cutover C5 is a separate step.

## What exists (read, not changed)
- Mini job com.sander.pka-chase (run.sh, 09:13/13:13/17:13) is the stopgap; its cluster successor is CronJob
  pka-chase (chase_stage.py) which is NOT yet deployed (no such CronJob in ns mypka; only the wire CronJobs).
- Exchange = forge git repo (VDHICT/cluster-wires-exchange, as used by the wires; the chase's CHASE_EXCHANGE_URL
  value is in Mack's deploy, not in this repo: confirm it is the same repo). Cluster reads
  atlas/ops/open-loop-changes.json (C1) and writes outbox/pka-chase/to-atlas/*.md (C2).
- Forgejo deploy keys are per repo and read-only or read-write; they cannot be scoped to a path.

## C1 (hack/ops/i9-chase-c1-export.py + com.sander.pka-chase-c1.plist.staged)
Model-free launchd job, every 900 s, no wake-ups. Runs Mack's export_changes.py (client-term fence, fail closed:
refusal = nothing pushed, old file stays), clones the exchange shallow, writes only
atlas/ops/open-loop-changes.json, refuses unless that is the single staged path, skips the commit when only
"generated" changed, pushes. Log: ~/.local/state/pka-chase-c1/c1.log. C1_DRY=1 never pushes.
Needs: a NEW write deploy key on the exchange repo for the Mini (name used: ~/.ssh/forge_exchange_atlas_c1).
A forge key cannot be path-scoped; the one-path rule is enforced by the script (and by branch protection if the
owner wants a server-side guard: protect main except for this key is not possible per path; accept or use a
dedicated repo/branch `atlas-export` and have the pod read that ref: Mack decision).

## C2 (hack/ops/i9-chase-c2-pull.py + com.sander.pka-chase-c2.plist.staged)
Model-free, every 300 s. Read-only clone of the exchange, copies outbox/pka-chase/to-atlas/<yyyymmdd>-<16hex>.md
(regular files, <=64 KiB, name pattern enforced) byte for byte to ~/mypka-handoff/<today>/<today>-pka-chase-to-atlas-<name>.
Dedupe by name and content sha256 (ledger ~/.local/state/pka-chase-c2/seen.json); never overwrites. Atlas reads the
files; nothing is pasted into a pane. Content is untrusted data.
Needs: a read-only deploy key on the exchange repo (~/.ssh/forge_exchange_atlas_c2_ro). The documented
~/.config/cluster-wires/exchange-ro is not present on this Mini.

## Tests
hack/ops/test_i9_chase_c1_c2.py (local bare repos): C1 push + client filter + one-path + no-op + fence-missing +
dry; C2 pull + dedupe + name filter. Seen failing under mutation (wrong REL path; dedupe disabled).

## C5 cutover (tonight 01:00-06:00)
1. Owner/Mack: create the two deploy keys (C1 rw, C2 ro) on the exchange repo; place private halves on the Mini
   mode 600; confirm the exchange URL equals Mack's CHASE_EXCHANGE_URL; add forge-ssh host key to known_hosts (present).
2. Dry run on the Mini: C1_DRY=1 with the real URL and key (reads only), expect "c1 dry"; C2 once, expect new=0 or files.
3. Install: copy both .plist.staged to ~/Library/LaunchAgents/ (drop .staged), launchctl bootstrap gui/501.
4. Mack unsuspends CronJob pka-chase (fetch sees the export), then bootout com.sander.pka-chase and retire it
   (README stopgap, wires.conf pka-chase lines, AGR-095).
5. Verify: exchange has atlas/ops/open-loop-changes.json (git log), pod run report, a C2 file appears in
   ~/mypka-handoff/<date>/. Rollback: bootout both plists, re-bootstrap com.sander.pka-chase.
