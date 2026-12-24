# ha-altijd: the slim Home Assistant that takes over (card tsk-2026-12-21-122)

Build step 1: decision logic and config filter, code only. Nothing here talks to Home Assistant, the
cluster or a VM, and nothing is deployed. Python stdlib only.

| File | Does |
|---|---|
| `watcher.py` | the state machine: `Probes` in, actions out; gives main its promise when the NAS is gone |
| `lease.py` | the lock with an expiry on the NAS (`Lease`), and the guard that runs around main (`MainGuard`) |
| `simworld.py`, `test_simulator.py` | a model of both HAs, the cluster, the NAS, the network and both clocks; plays every failure, random sequences, and broken copies of the lock |
| `confilter.py` | main's config tar to the slim config tar, allowlist only, SQLite, fails closed |
| `test_watcher.py`, `test_lease.py`, `test_confilter.py` | one rule at a time; made-up fixtures |

Run: `for t in watcher lease confilter simulator; do python3 hack/ha-altijd/test_$t.py; done` (about 10 seconds).

## States

`standby` (main in charge) > `claiming` (main dead 3 minutes, collect proof) > `active` (slim in charge) >
`returning` (04:00 to 04:30, one attempt per night) > `standby`, or back to `claiming` when main is not healthy
within 10 minutes. The caller stores `snapshot()` after every tick and calls `restore()` at a start.

Choices the design leaves open:

- "On 0" means replicas 0 and no pod object left, also not one that is Terminating on a lost node.
- Slim stops after 30 seconds without network, so it stays below a minute with a tick of 10 seconds.
  Lost means no router, or neither Hue nor NAS. One silent device is not a lost network.
- Main answers while slim is active: slim stops at once.
- We put main on 0 but cannot take over: main goes back to 1.
- The team can ask for a takeover or a return. That skips the timers, never the proof.

For the adapters (step 4 and 5): probe main on its own address, not on the shared HA address, because slim
answers there during a cluster outage.

## The lock (lease)

One record on the NAS: owner (`main`, `slim` or free), fence (up at every take), beat (up at every renewal)
and its lifetime. The NAS adapter must offer one atomic write: "replace the record only if it is still the
one I read". A write without an answer counts as failed.

- **Holder.** Renews every 10 seconds. It counts from the moment before its last successful write, on its own
  monotonic clock, and starts to stop at 45 seconds. It is off at the latest after 45 + 10 + 20 seconds (look,
  stop), corrected for a clock that runs 2% slow. A renewal that finds another fence stops it at once.
- **The other side** takes the lock only when the record is free, or when it saw no change for lifetime plus
  margin (90 + 30 seconds) on its own clock. Nobody compares clocks, so a clock that is an hour off does nothing;
  the rate (`max_drift`) is a parameter and `LeaseRules` refuses timings that could overlap.
- **Slim** starts only with proof that main is off AND the lock. A guard beside slim, not the watcher, stops it
  when the lock ends, so a dead watcher also stops slim. The watcher releases the lock only after slim is
  measured off. The shared HA address goes with the lock: claimed after the start, dropped before the stop, and
  main holds it only while its guard may run.
- **Main** asks the watcher first (WAIT means wait; silence is not a yes any more), then takes the lock.

### Main when only the NAS is gone (choice)

Main runs on, and may start, with a **promise** of the watcher instead of the lock: the watcher says slim is
measured off, holds no lock, and keeps slim off for 120 seconds from that answer. Main asks for it only when it
cannot use the lock, every 10 seconds. A restarted watcher keeps slim off for 120 seconds, because it forgot what
it promised. Slim has no second route: without the NAS it stops and does not start.

Why: AGR-142 (HA always runs) asks that a NAS reboot or outage does not stop the house. Running on without any
question looks like the obvious answer, but the simulator shows it gives two active HAs when the cluster loses the
NAS and the Mini at the same time and still reaches the devices (`NasGone.test_running_on_without_a_question_gives_two`).
With the promise main still runs through every single fault. What it costs: NAS gone together with the Mini, or
together with the path between Mini and cluster, stops main within about a minute, and nobody runs until one of
the two is back (`test_nas_and_path_gone_nobody_runs_and_main_returns_with_either`). In random sequences main
without the NAS and without questions ("run") gives two active in some seeds, "stop" gives no overlap but longer
silence; see the numbers below.

### Numbers (random sequences, six hours each, seeds from 1000000)

| Run | Sequences with two active |
|---|---|
| without the lock, every fault | 3482 of 6000 |
| without the lock, no frozen VM | 3523 of 6000 |
| with the lock, no frozen VM | 0 of 20000 |
| with the lock, every fault | 0 of 20000 outside the wake window, 697 of 20000 inside it (691 before the B1 fix; re-measured 21-12 after the promise rule: the same) |
| with the lock, no frozen VM, plus a second main pod, watcher promises without reading the lock | 226 of 6000 |
| the same, watcher refuses its promise when it reads another main instance renewing the lock | 0 of 6000 two active in the strict sense; 184 of 6000 in the named residual below (`promise_overlap` (two HAs switch at the same time, up to 75 s)) |
| the same, plus a main that takes over from another main waits out the promise TTL (45 s) plus 10 s (21-12) | 0 of 6000 two active; 76 of 6000 in `promise_overlap` (was 184). With the lock, every fault: 0 of 20000 outside the wake window, 697 inside it (unchanged) |
| the same, plus every main activation waits out the promise TTL (45 s) plus 10 s, also after slim or on an empty record (21-12) | 0 of 6000 two active; 64 of 6000 in `promise_overlap` (was 76). With the lock, every fault: 0 of 20000 outside the wake window, 670 of 20000 inside it (was 697); no frozen VM 0 of 20000 |
| the same with margin 40 s (85 s wait) | 0 of 6000 two active; 13 of 6000 in `promise_overlap`; every fault 0 outside, 515 of 20000 inside the wake window |
| the same plus an own record after a stop is no continuous record (seed 1000348 closed) | 0 of 6000 two active; 11 of 6000 in `promise_overlap`; every fault 0 outside, 516 of 20000 inside the wake window |
| the same plus a new process with the same name is not continuous, no promise right after a blind watcher (8d22bc7b, 6b5e7064) | 0 of 6000 two active; 2 of 6000 in `promise_overlap`; every fault 0 outside, 516 of 20000 inside the wake window |
| the same plus main on a promise keeps asking the watcher while its lease is not valid, also with the NAS back (tsk-2026-12-21-122, 21-12) | 0 of 6000 two active; 3 of 6000 in `promise_overlap` (1002540, 1003590, 1005558); every fault 0 of 20000 outside, 508 inside the wake window; new test: a new main process during a NAS outage has 0 s of nobody (was 310 s) |
| the same after Argus 21-12: the promise needs slim not holding a lease (as before V3) and a fresh record read while the NAS answers; a valid lease ends main's promise and a taken lock stops main without asking | 0 of 6000 two active; 3 of 6000 in `promise_overlap` (the same three seeds); every fault 0 of 20000 outside, 508 inside the wake window (all unchanged); new tests: watcher cannot read with the NAS up and another main takes the lock gives 0 s of two HAs (was: A kept running), 95 tests |
| after V5 (21-12): main_starting window is wait_s plus takeover_wait_s; lease_rec_read and main_starting added to the unknown probes | 0 of 6000 two active; 3 of 6000 in `promise_overlap` (unchanged); every fault 0 of 20000 outside, 518 inside the wake window (was 508: the new unknown probes) |
| the triple fault (21-12, V2), the first pod sees the NAS, the watcher and the new main pod do not, 6000 sequences | 1 of 6000 two active (1004462); 42 of 6000 in `promise_overlap`. Named residual risk, see below |
| with the lock, no frozen VM, no second pod, after the change | 0 of 6000 |
| with the lock, main runs on without NAS and without question | 1967 of 6000 |
| with the lock, main stops without NAS | 0 of 6000 |

Time without any HA, one fault at a time (300 sequences each): the lock adds one tick (10 s) to every
takeover, and about 6 minutes per sequence for the cluster island, where main now stops on purpose. Over
combined faults the runs are not comparable: a run without the lock ends at its first overlap.

## What the simulator plays

Every failure of the design table, plus: a frozen VM that wakes (with a clock that jumps forward, or one that
stood still), the NAS gone, the NAS gone for main only, a write whose answer is lost, the path between Mini and
cluster, the cluster cut off from Mini and NAS together, Flux putting main back to 1, clocks that run up to 2%
apart and an hour apart, stop times of 0 to 20 seconds, the watcher dead, a node cut off, probes that fail. Random
sequences: six simulated hours, faults that overlap, fixed seeds.

Invariant: never two HAs that can switch at the same moment, and never two holding the HA address.

| Gap (the old names) | Without the lock | With the lock |
|---|---|---|
| 1 VM loses its network while main asks | two active | slim stops at 45 s, main waits 120 s |
| 2 watcher dies while slim is active | two active | the guard beside slim stops it |
| 3, 3b only the path between Mini and cluster breaks | two active | main holds the lock, slim cannot take it |
| 3 with main hanging, or main on a node without network | two active | the lock, held or expired, decides |
| 3 with the NAS gone | two active | nobody active until NAS or path is back |
| 5 node of a waiting main cut off | two active | main has no lock, does not start |
| cluster island (loses Mini and NAS) | two active | main stops itself |
| Flux puts main back while slim is active | two active | main waits for the lock |

A copy of `lease.py` with `free()` always true turned 10 of the 32 simulator tests red (measured 21-12).
`BrokenLease` takes out one rule at a time (no self stop, no waiting, a promise not kept, a write that does not
check the old record, no lock at all) and requires that the simulator then finds two active.

### What is left: the frozen VM

A frozen VM does not know it was frozen until something in it looks at a clock or at the NAS. If main took the
lock meanwhile, slim can still switch in that moment. Measured with steps of one second (`WakeWindow`), stop time
`k` (0 to 20 seconds, cut the output first):

| After waking | Window |
|---|---|
| the VM's clock jumped forward | 1 s + k: the guard looks every second and sees the lock ended |
| the clock stood still, NAS reachable | 10 s + k: the next renewal finds another fence |
| the clock stood still, NAS not reachable, main not visible | 44 s + k: the rest of the lock as the VM believes it |

This is not closed. Devices do not check the fence, so it cannot be closed from the HA side; it can only be made
short. Step 2 must measure which clock behaviour the VM really has on the Mini after a host sleep. A main whose
node freezes has the same window; the simulator does not model a frozen node.

### Other limits

- A node that is cut off: main stops itself, its pod cannot be removed, so there is no proof and slim does not
  take over. The house has no HA until the node is back or the pod is gone. Taking an expired lock as proof
  would close this; that is a choice for the Argus check, not made here.
- Two main pods at once (an old one that comes back on a half cut-off node). The fence alone did not stop this:
  the lock of 841e8d56 counted as free for anyone with the same role, so the two took it from each other at
  every tick (Argus B1; `TwoMains` on the old `lease.py`: overlap in 360 of 360 ticks). Now every pod is its own
  instance in the lock, a second instance waits out the lock like slim does, and the watcher promises to one
  instance at a time. The watcher also reads the lock itself (own NAS view, `lease_rec` in the probes) and
  refuses its promise when another main instance renewed the record within wait_s; where it cannot read the NAS
  either it does promise, so main runs on for everyone in a NAS outage (AGR-142). Residual risks below
  ("Residual risk of the promise rule").
- A cut path between Mini and cluster: the Mini then sees every node DOWN. That is no proof that main is off;
  only the lock and main's self stop stand between the two HAs then.
- The guard beside slim and around main must be something that fails closed (it dies, HA dies). Step 5.
- The NAS adapter is built as code (`nas_cas.py`, 22-12), not deployed and behind a flag that is off
  (`HA_ALTIJD_NAS_CAS=1`, `lease.open_store()`). What it does: one small server on the NAS owns the record
  file; `GET /lock` gives the record and an ETag (the seq, the "volgnummer"); `PUT /lock` writes only with
  `If-Match` (or `If-None-Match: *` for the first write), else 412 or 428. Check and write happen under one
  lock, with fsync of the file and the directory, and the seq goes into a second file (the mark) before the
  record. Fails closed: a record that is gone, damaged or older than the mark gives 503; the client remembers
  the highest seq it saw and raises StoreError on a lower one or a vanished record. Bearer token for slim
  from a mode-600 file, a pod token for main (since 22-12); a token may only write its own role's owner, and not release the other's
  lock. One server per directory (flock). Tests: `test_nas_cas.py` (real HTTP on localhost) and
  `test_the_same_sequences_through_the_nas_adapter` in the simulator. Not covered, still open for step 4:
  deploy on the real NAS and test it there (the team has no write path to the NAS from the Mini: SSH is nologin, the DSM API login as atlas-ops works but an unattended run may not use it, measured 22-12), TLS is required since 22-12 and a renewed certificate is picked up without a restart; bringing the renewed files to the NAS stays open (see "Switching step 4 on"),
  a freshly started client has no memory of the seq (only the server's mark protects it; a restore that
  takes the lock file and the mark back together is not noticed by a new client), the instance in the owner
  is now the pod UID (`pod_uid()`, downward API file or POD_UID, no hostname fallback; the server refuses a main owner that is not a UID) and proven with a credential per pod (V6, see "Switching step 4 on"), and the first free record is written once by the
  operator (an empty NAS is not a free lock; when both files are gone a new server starts empty, which
  `Lease.free()` counts as free after 120 s: `serve()` now refuses a `mark_dir` on the same device as the record or none at all; on the real NAS the mark goes on the system partition, see "Where the mark lives"). Codex review of
  22-12 (code review, not a verdict on security): taken over, the server accepts only the steps `Lease` makes
  (renew or release with beat + 1, take with fence + 1, else 409), refuses record and mark of different
  versions, refuses two roles with one token, and the client checks ETag against body and that a write is
  acknowledged as exactly the next seq. Decided against, with the reason: an integrity or auth failure is a
  `StoreError` like a dead NAS and so reaches the watcher's promise route; that route keeps slim off, which is
  what AGR-142 needs, and a separate "refused" state would stop main for a broken NAS. The server does not
  judge whether a take is allowed (it has no clock of its own for the wait); that stays in `lease.py`.
  Seed 1004462 stays as it was (gate for step 4). The older conditions, kept for the real NAS:
  - The NAS can lose a record or put an old one back. Write with fsync, keep the lock file outside snapshot
    restore, and let only the two guards write it.
  - Real compare-and-swap does not exist on an SMB or NFS share. So a small CAS endpoint with If-Match on a
    version, tested against the real NAS before step 5.
  - `promise_to_main()` and `tick()` serialised with a lock in the watcher.
  - Lock and question channel authenticated and write-restricted.

### Price and open points of B1 (21-12)

The fix of B1 (commit 4d6cc757 and the next one) made three simulator tests red. Causes and choices:

- `test_node_lost_main_moves`: the lost pod cannot release its lock, so the new pod waits it out (wait_s,
  120 s from its first look). Meanwhile the watcher counted main as dead from the first missing port and
  started a takeover at dead_s (180 s), put main on 0 and removed the waiting pod. Choice: a new probe
  `main_starting` (the API shows a main pod Running, not Ready, younger than boot + wait_s + takeover_wait_s = 60 + 120 + 85 s; the age is the pod's own age from `metadata.creationTimestamp`, never the time the watcher first saw it: `main_starting_probe()`); `main_dead()`
  does not count such a pod. It only delays a takeover, the lock still decides who may switch, and it is
  bounded by the age of the pod, so a crash loop in an old pod still counts as dead. Raising dead_s instead
  would slow every takeover. Price: main's port opens about 400 s (21-12, takeover wait 85 s; 360 s with 55 s, 310 s before) after the node is lost, it was open within
  290 s before; the test checks that it is still closed at 330 s and open at 400 s.
- `test_only_the_nas_gone_main_runs_on_and_can_restart` and
  `test_nas_and_path_gone_nobody_runs_and_main_returns_with_either`: `release()` forgot its fence before the
  NAS confirmed. When the NAS did not answer, the same instance no longer knew its own record and had to wait
  it out like a stranger (240 s without HA instead of 60; no return within 200 s). Choice: keep the fence
  until the NAS confirms the release. Safe: only the same instance with the same fence counts its record as
  free, and no one else can have taken it without changing the record.
- Found by the random fault "second main pod" (7 of 150 seeds with two active, 226 of 6000), closed in part
  by the promise rule: see the next section.

### Residual risk of the promise rule (21-12)

Rule: the watcher refuses the promise when it reads the lock itself and sees another main instance (owner
`main/...`, not the asker) whose record changed within wait_s. A watcher that cannot read the NAS promises, so
a NAS outage does not stop main. A restarted watcher counts the first record it sees as a change.
`test_no_promise_while_another_main_instance_renews_the_lock` covers the rule.

Measured (6000 sequences, seeds from 1000000, no frozen VM, plus the second pod): before 226 two active,
after 0 in the strict sense. What is left, in `World.promise_overlap` and bounded by the test to
stop_after_s + kill_s + one tick (75 s):

- **Takeover wait (21-12, tsk-2026-12-21-122).** A main instance that takes over a record whose previous
  owner was another main waits `stop_after_s + takeover_margin_s` (55 s at first, 85 s since margin 40; `LeaseRules.takeover_wait_s`) on its own
  monotonic clock before it goes active. Fresh, empty, slim or own record: no extra wait. Why it works:
  the watcher stops promising the moment the record changes, so the last promise of pod 1 lapses within its
  TTL; waiting it out closes the overlap without a protocol round trip. A shorter promise would make main
  stop more often in real NAS blips. `release()` now writes `prev` (who held it), because a released record
  has no owner. Also: the watcher counts the last record it read, also when the NAS is gone now, so a NAS
  outage that starts while another main holds the lock gives no promise until the record was unchanged for
  wait_s. Price: main recovery after node loss about 360 s (was 310 s).
- **Every main activation waits (21-12).** The wait now also applies after `prev='slim'`, after a released
  or empty record: a main on a promise leaves no trace, so only waiting out the promise TTL proves that no
  other main runs. Only an own continuous record (same instance, same fence) skips it. A holder in its wait
  still renews the record (`Lease.held`), it just is not `valid` yet. Price: every main start or recovery is
  55 s slower (measured: restart of the same main after a clean stop 70 s before, 130 s now; main recovery
  after node loss 360 s, unchanged because that path already waited; new pod after replicas 0 to 1 130 s,
  unchanged). The simulator starts with a main that has been running longer than the wait.
- **Margin 40 s and the own-record rule (21-12, tsk-2026-12-21-122).** `takeover_margin_s` is 40, so a main
  start waits `stop_after_s + 40 s` = 85 s on its own clock. Why 40: the watcher reads the record with a lag
  and main stops up to `kill_s` (20 s) after its last promise, so 45 s plus 10 s was too short. Price in
  seconds, measured in the simulator: restart of the same main 160 s (was 130 s, 70 s before the wait),
  main recovery after node loss about 400 s (was 360 s). Seed 1000348 (still open at margin 40, 70 and 120)
  had another cause, found with a trace: pod 2 stopped while the NAS did not confirm the release, so its old
  record stayed; main started on the watcher's promise; when the NAS came back pod 2 took its own old record
  as an own continuous record, skipped the takeover wait and went active at once. Fix: an own record counts as
  continuous only if the instance did not stop since (`Lease._stopped`, cleared again by a successful acquire
  or by an own start on a promise). Price: a restart after an unconfirmed release waits the 85 s again.
- **Blind watcher and new process with an old name (21-12, tsk-2026-12-21-122).** Two fixes found with traces.
  (1) Seed 1000880 and 9 more: the watcher was blind (router not UP, so it read nothing) and the record it
  remembered was old, so it saw no renewal and promised. Now `Watcher._blind`: after a tick without router there
  is no promise until the record was read on two ticks in a row; a NAS that fails while the router is UP is no
  blindness, main goes on (AGR-142). (2) Seeds 1002497, 1005192 and 1 more: the second pod comes back as a new
  process with the same instance name; it saw an old own record and skipped the takeover wait. Now an own record
  is continuous only if this object holds that fence (`Lease.acquire`). Measured (6000 sequences from 1000000,
  second main pod): strict 0; `promise_overlap` 11 became 5 after (1) and 2 after (2); every fault, 20000
  sequences: 0 outside the wake window, 516 inside (unchanged). Price in seconds, unchanged: restart of the
  same main 160, main recovery after node loss 400. The 15 seeds closed are in
  `test_second_main_pod_promise_overlap_known_seeds`.
- **Main on a promise and the NAS comes back (21-12, tsk-2026-12-21-122, AGR-142).** A new main process with the same name finds its own old record with an unknown fence and waits 85 s; the promise lasted 45 s, so main stopped for about 310 s. Now `MainGuard.keep` asks the watcher at every tick while main lives on a promise and the lease is not valid, and `Watcher.promise_to_main` also answers while the NAS is up, but only to the instance it already promised; it still reads the record itself and refuses when another main renewed. Price: seed 1005558 became a `promise_overlap` of one step (10 s), 3 of 6000 now (was 2).
- **Still left (3 of 6000 after the change above, `promise_overlap`: 1002540, 1003590 and 1005558; open).** Common trace: the NAS was gone for the
  watcher and for main (pod 2), so the watcher promised (AGR-142) while the record stood still; the second pod
  kept running on its own record, and when the NAS came back it acquired the old own record as continuous
  (`_active_at` in the past) within 10 seconds, while main still lived on the promise. Derived from traces,
  the cause inside the twin's guard is not proven. Likely the same family as the triple fault below.
- **Triple fault (played since 21-12, V2).** Pod 1 sees the NAS and holds the lock; pod 2 and the watcher do not.
  The watcher cannot read, so it promises to pod 2 and two main pods run. Measured with the fault
  `cut_slim_nas` plus `cut_main_nas` and the second pod: 1 of 6000 sequences with two active (1004462, one step of 10 s), 42 of 6000
  in `promise_overlap`. Chosen, not closed: refusing the promise when the watcher cannot read would stop main in
  every NAS outage (AGR-142). One more consequence, also chosen: the watcher lifts its blindness when the router
  is UP and the read fails, so after a router blip with the NAS still gone the remembered record counts again.
  Owner: Hestia. The NAS adapter does NOT close it: re-run 23-12 on 6000 sequences from 1000000 through the adapter
  gives the same figures as without it (1 two active, 10 s; 42 `promise_overlap`, median 60 s, 40 of them 75 s or less,
  2 longer, longest 1020 s). Gate for step 4: closed by another change or accepted by Sander.
- **V1, `promise_overlap` is two HAs at once (Argus 21-12).** The 3 of 6000 above are real: up to 75 s of two HAs
  that can switch, in a double fault (NAS gone for the watcher and pod 2 while pod 1 runs). It is a residual
  risk, not a bug that is left open by accident. Owner: Hestia. Live (step 4) does not start before the NAS
  adapter exists and these seeds (1002540, 1003590, 1005558) are either closed or accepted by Sander as stop 7
  (possible user impact). Measured 21-12 (6000 sequences from 1000000): the longest run of those three is 30 s,
  pinned at 75 s or less by `test_promise_overlap_lasts_at_most_75_s`, and per seed at its measured
  length (30, 20 and 10 s, 22-12) so a longer overlap fails the build. The triple fault is longer: its 42
  `promise_overlap` seeds have a longest run of 1020 s (measured), so that bound does not hold there.
- **Gate for step 4 (live), Argus 21-12:** step 4 goes live only when ALL of this holds: the NAS adapter exists
  (V6), the time source of the VM is measured, the watcher's clock-skew tolerance for `main_starting`
  is defined and tested in both directions (a pod clock ahead extends the window, behind shortens it;
  a missing creationTimestamp gives UNKNOWN), and seed 1004462 (two active, one step of 10 s, measured
  22-12), the three double-fault seeds of V1 (1002540, 1003590, 1005558) and the 42 `promise_overlap`
  seeds of the triple fault (`TRIPLE`) are closed OR accepted by Sander as stop 7 (possible user
  impact, in his own words). Until then step 4 stays off. The test
  `test_triple_fault_seed_1004462_keeps_the_invariant` is an `expectedFailure`: it turns into an unexpected
  success the day the seed is closed, and that is the signal to update this gate.
- **V4, a watcher restart during a NAS outage (Argus 21-12, derived, not re-measured).** A restarted watcher
  remembers no promise and knows no record, so main's next question gets no answer for wait_s (120 s) and main
  stops for that time. Measured 21-12 (`test_watcher_restart_during_a_nas_outage_stops_main_about_140_s`): main's
  port was closed 140 s (wait_s plus ticks), the same for outage ages 200 to 7200 s and every phase of the promise,
  no overlap. Price of AGR-142 done safely; the adapter must keep the watcher's own restart rare
  (a supervised process, no routine restarts during a NAS outage). Owner: Heph.
- **V5 (21-12).** `main_starting` counts a pod younger than boot plus wait_s plus `takeover_wait_s`, because a new
  pod waits for the old lock and then the takeover wait. The window was without `takeover_wait_s`, so the
  watcher could count a waiting pod as dead 85 s too early. The age counts from the pod's creation time
  (`main_starting_probe()`, tests in `test_watcher.py`), so a restarted watcher does not open a new window. Test: `test_main_starting_covers_the_lock_wait_and_the_takeover_wait`
  (red with the old window).
- **V6, conditions for the adapter, owner Heph, all before step 4:** CAS with If-Match, fsync, authenticated
  lock and question channel, `promise_to_main()` and `tick()` serialised, fail closed, CLOCK_BOOTTIME in the VM
  (the list under "Other limits"), and new: `ask()` does not bind the instance to a pod. A caller can pass any
  instance name, so the adapter must derive the instance from the authenticated pod identity (UID), never from
  the request body. Done as code on 22-12: `PodTokens` in `nas_cas.py`.

### Switching step 4 on (22-12, all of it is code only and off)

| Condition (Argus 22-12) | Built | Still open |
|---|---|---|
| TLS required | `serve()` and `http_transport()` refuse plain HTTP; the client needs a named CA file | nothing |
| Certificate and renewal | cert-manager, own CA that can sign for this endpoint only, 90 days, renewed 30 days before the end (`kubernetes/main/apps/home-automation/ha-altijd`); the server takes a new pair without a restart and keeps the old one when the new one is broken | who brings `tls.crt` and `tls.key` to the NAS (no write path) |
| Credential per pod (V6) | a service account token the kubelet makes for one pod, audience `ha-altijd-cas`; the server checks it offline and takes the pod UID from the signed claims (`kubernetes/main/components/ha-altijd`) | issuer and public keys of the cluster onto the NAS |
| Mark on another volume | `--mark-dir` required; refused on the same device, and on Linux also as another share or subvolume of the same source | record on volume_1, mark on the system partition ("Where the mark lives"); the loss of the whole NAS takes both |
| Failed handshakes visible | `/metrics` (counts, certificate expiry, record health and sequence), one line a minute on stderr, six alerts that make a card, no push | port 9443 is a choice, not measured on the NAS |

Choices. The pod credential is a Kubernetes token and not a client certificate per pod: that needs the cert-manager
CSI driver, which this cluster does not run, and a shared certificate would prove nothing about the pod. It costs no
new secret. The token lives 24 h, because the endpoint must work while the cluster is away: a deleted pod's token stays
valid that long, but only for the lock in its own name. After a change of the cluster's signing key the new public
key must be on the NAS first; the server reads the directory at every check, more than one `*.pem` is fine.
Slim is no pod, so it keeps a fixed token (one new secret). With pod tokens on, a fixed token for main is refused.

Argus L1 to L6 on PR 402 (22-12): nested JSON is refused (400 or no credential), the key directory and keys must be
writable by their owner only (this user or root; the parent directory is not checked), at most 4 openssl checks run at
once, served in order of arrival. Waiting for a slot, all DSM ACL checks and all OpenSSL signature checks share
one 3.5 s deadline against a 5 s client timeout (M1, measure on the NAS with `nas_proef.py measure`). A token with more than 25 h between `iat` and `exp`, or with an `iat` more than 60 s ahead, is refused, and the component matches
`ha-twin` too (same account name; start that server with `--pod-namespace ha-twin`). L6 is accepted for now: the
server does not judge whether a lock has expired before another pod takes it (it has no clock for the wait); only our
own code holds a credential, and the wait stays in `lease.py`.

### Where the mark lives (23-12)

The DS1618+ has one volume (`volume_1`, measured 23-12). Record: a folder of its own on `volume_1`. Mark: a folder
on the system partition (`/dev/md0`, ext4, its own RAID1, not part of the volume), for instance
`/var/lib/ha-altijd-mark`. What the mark must catch is a restore or rollback of the volume that takes the record
back: the mark stays, the server answers 503. Not the Mini or another host: the server fails closed without its
mark, so an outage of that host would stop the main Home Assistant, and the Mini also runs the slim one.
Limits: the same disks and box, so no protection against the loss of the NAS; a DSM update or reinstall that drops
the folder gives 503 until an operator looks (derived, not measured). The folder is made once by root when the
server is installed; that is not part of the proof.

### Proof on the NAS (run 23-12 with throwaway keys: PASSED)

With throwaway keys (`nas_proef.py`), no cluster key or certificate. Run as user `atlas-ops` (not root) by one
disabled one-time DSM task, deleted afterwards. Record in `/tmp` (tmpfs), mark in `/var/tmp` (`/dev/md0`).
Measured: Python 3.10.19, OpenSSL 1.1.1u; `synoacltool` answers "It's Linux mode" on these folders and the server
accepts them (M4); clock within 1 s; 20 of 20 real reads accepted, slowest 0.03 s without and 0.15 s with 16
forged connections (M1); 325 forged requests during the reads, all 401; server about 25 MB and 8 percent CPU in one
sample. Not measured: a record on `volume_1` (fsync speed there) and behaviour after a DSM update.

To repeat: `nas_proef.py prepare` on the Mini (OpenSSL first in PATH), copy `nas_cas.py`, `lease.py`,
`nas_proef.py`, `tls.crt`, `tls.key`, `tokens.json` (600) and `pubkeys/` to a mode 700 folder outside every share,
run `nas_proef.py rights`, start `nas_cas.py` with `timeout`, run `nas_proef.py measure` from the Mini, remove both
folders.

Order: Argus verdict; NAS side (`python3 nas_cas.py --help`, needs the `openssl` program; the first free record is
written with slim's token); `./ha-altijd/install.yaml` into the home-automation kustomization; the component on the
twin, then on main (this restarts Home Assistant: a named stop on user impact); last the flag. The component gives
`/etc/podinfo/uid` and `/etc/ha-altijd/{token,ca.crt}`; it does not run a guard, that is step 5. The test `StillOff`
is red as soon as a manifest uses any of this, and goes away in the change that has the verdict.

Open choice, decided later: after step 5 an expired lock may count as proof that a cut-off main is off, only
if the lock was seen unchanged for wait_s, main_port is DOWN, the API reports the node of the main pod
NotReady for at least dead_s, and B1 and the CAS are solved with a self stop that provably fails closed.
Remaining risk: a frozen node that wakes.

## Recovery after a 503

**Never leave both `lock.json` and `mark` missing, even briefly.** Never delete, move aside or
restore either file by hand. A restarted server with neither file looks like a new installation.
Keep the server stopped if both were already lost. Check the mounts before doing anything else.

**Availability during recovery.** Main asks the watcher to promise that slim stays off, and keeps
running: a 503 is the server's own state, so nobody can write the lock (`lease.StoreRefused`, probe
`lease_rec_read` DOWN) and the watcher may promise without a fresh read.
`Recovery.test_main_runs_through_rollback_and_repair`: 0 s without HA, no overlap.
**No answer at all is different**, a refused connection too: it can depend on the path, and another pod
may still reach the server. So while the server is stopped or crashed (and the NAS answers), main stops
about 45 s after its last promise. Stop, repair and start therefore go in one go, within 30 s
(`NasGone.test_a_server_restart_within_30_s_keeps_main`). Run `status` (step 3) first; it is read-only
and works while the server still runs.

Slim cannot renew or take a broken lock. Its guard stops it when its lease expires. If main is
also down, the house has no HA until repair and takeover. If the watcher is down too, main loses
the promise route and stops when its last lease or promise expires (45 seconds by default, plus
the next check and shutdown time). Slim needs the watcher back as well as a working lock.

1. From the directory containing the scripts, set `URL` to the configured HTTPS base URL,
   `CA` to the CA file and `TOKENS` to the server's private token file. Define and run this
   read-only check. A 503 on authenticated `GET /lock` means the server refuses the lock.
   A 401 or a TLS failure needs a separate diagnosis.

   ```sh
   check_lock() {
       python3 - "$URL" "$CA" "$TOKENS" <<'PY'
   import sys
   import nas_cas
   url, ca, path = sys.argv[1:]
   get = nas_cas.http_transport(url, nas_cas.load_tokens(path)["slim"], cafile=ca)
   code, headers, body = get("GET", {}, None)
   print(code, headers.get("ETag"), body.get("seq"), (body.get("record") or {}).get("owner"))
   PY
   }
   check_lock
   ```

2. Have the stop, repair and start commands ready as one line (30 s, see above). On the NAS pause automatic restart. Stop only the lock server through its supervisor, or
   run `kill -TERM "$PID"` with the verified process ID of `nas_cas.py` for a standalone process.
   Wait for it to exit. Leave the watcher running. As the server account, verify both mounted
   volumes and set `D` and `M` to the existing data and mark directories from its launch arguments.
   Never create replacement directories for missing mounts.

3. Run `python3 nas_herstel.py status --data-dir "$D" --mark-dir "$M"`. It prints the record
   sequence, mark and verdict. Exit 1 means repair needed. On exit 0 (`ok`), investigate why
   the running server saw a change before restarting. A matching rollback of both files can
   look healthy. On an error, check paths, permissions and storage before proceeding.

4. Run `python3 nas_herstel.py repair --data-dir "$D" --mark-dir "$M"`. Only if both files
   were already lost and you have confirmed both paths and volumes, append `--beide-weg`.
   The tool takes the server lock, copies each surviving file beside it as
   `<name>.voor-herstel-<epoch>`, then atomically replaces the mark first and the record second.
   It syncs files and directories and verifies the result with the server code. Keep the copies.
   After an interruption repeat status, then repair if needed. Never remove `.flock`.
   Require `ok` on a second status check before starting the server.

   **Record and mark rolled back together** (one snapshot restore of both volumes) look `ok`: the server
   answers 200, but a client that saw a higher number refuses it ("NAS shows an older record (seq X,
   seen Y)"). Take the highest number ever seen, from that message or from Prometheus
   (`max_over_time(ha_altijd_cas_record_seq[30d])`), and after stopping the server run
   `python3 nas_herstel.py repair --data-dir "$D" --mark-dir "$M" --min-seq Y`. It writes above Y,
   also when the NAS clock is behind.

5. Start the same supervisor job and restore its restart policy. For a standalone process,
   repeat the original launch with the same arguments, including any optional pod settings.
   With default pod settings the command is

   ```sh
   python3 nas_cas.py --data-dir "$D" --mark-dir "$M" --host "$HOST" --port "$PORT" \
       --cert "$CERT" --key "$KEY" --token-file "$TOKENS" \
       --pod-keys-dir "$POD_KEYS" --pod-issuer "$ISSUER"
   ```

6. Run `check_lock` again. Expect 200, a quoted ETag matching the sequence and initially owner
   `herstel`. Each client waits from its own first observation for the longer of its configured
   and recorded TTL plus margin (normally 120 seconds). Check again for an advancing sequence
   and the intended owner. Run `curl -fsS --cacert "$CA" "$URL/metrics"` and check certificate
   expiry and handshake and credential failures. Metrics alone cannot confirm a healthy lock.
   If a client reports an older sequence, investigate before declaring recovery. When both
   sequence sources are lost, the epoch plus one can still be below a client's last observation.

## Overlap after the report and lapse rules (23-12)

Two changes close the known double-fault and triple-fault overlaps:

1. **A main guard reports to the watcher** every time it renews the lock (`Watcher.hold_report`). A watcher
   that cannot read the NAS then still knows who holds it and promises nobody else for wait_s (120 s).
2. **A holder whose lease had lapsed waits** the takeover wait (85 s) when the watcher answers that another
   instance (after a watcher restart: an unknown one) holds a promise, unless it lives on a promise itself.
   A clean release ends a report; a report that raises never stops main. Before, it took its old record back as continuous and ran at once.

Simulated, seeds from 1000000, before and after:

| Random faults | two active | promise_overlap | longest |
|---|---|---|---|
| second main pod, 6000 | 0 and 0 | 3 and 0 | 30 s and 0 |
| triple fault, 6000 | 1 and 0 | 42 and 0 | 1020 s and 0 |
| quadruple: also the old pod cut from the Mini, 6000 | 0 and 0 | 28 and 3 | 70 s and 70 s |
| every fault, 20000 (wake window 518 before and after) | 0 and 0 | 0 and 0 | 0 and 0 |

Time without any HA over all sequences: second pod 8883.9 and 8884.0 hours, triple 10049.8 and 10051.9
hours (of 36000 simulated hours each). The older figures and the "gate for step 4" text above about
seeds 1004462, 1002540, 1003590, 1005558 and the 42 triple seeds are history: those seeds are clean.
What is left: the frozen VM (wake window) and the quadruple fault. The report channel must be
authenticated with the pod credential like the question channel (V6); a lost report falls back to the
old behaviour.

## What is left before step 4, and who (23-12)

Nothing below is switched on by this repository. "Team" means the team can do it without Sander.

| Step | Who | Needs first |
|---|---|---|
| One administrator install on the Mini for the VM network | Sander (admin password, by hand) | the VM build ready to use it |
| Build the VM without home network, encrypted disk (step 2) | Hestia | the install above |
| Measure the clock of the VM after host sleep (wake window) | Hestia | the VM exists |
| Build the runtime: watcher process, probe and action adapters, question and report channel, guard around main and beside slim | Hestia (platform side Heph) | nothing; not built yet |
| Daily config copy and dry start (step 3) | Hestia | the VM |
| Record folder on volume_1 and mark folder on the system partition, made once by root | Heph; needs a root route on the NAS. The one-time login permission of 23-12 covered the proof only, so this is a new question to Sander | route chosen |
| Server process on the NAS with supervisor, `nas_cas.py` and `nas_herstel.py` | Heph | the folders |
| Certificate: list `install.yaml` (cert-manager issues it), then bring `tls.crt`/`tls.key` to the NAS and keep renewing | Heph; a transport like `hack/ops/nas-cert-sync.py` does not place files for this server yet | the NAS route |
| Cluster signing public keys (not secret) and issuer onto the NAS | Heph | the NAS route |
| Slim token in a new 1Password item (`ha-altijd-cas`, field `slim-token`) and in the server token file | Team; whether the team may create the item is not checked, otherwise Sander | nothing |
| Component on the HA twin, then on main | Hestia; on main it restarts Home Assistant: ask Sander (user impact) | the twin runs Home Assistant, server up |
| Lock server supervisor that restarts within seconds; a longer server outage stops main (or accept that) | Heph | the server process |
| Report adapter: authenticated with the pod credential, short timeout, never DOWN on a timeout | Hestia | the runtime |
| Watcher watches only for 7 days (step 4) | Hestia | all above |
| Argus verdict on the whole before the flag | Argus | all above built |
| Accept the remaining double-switching risk (frozen VM, quadruple fault) or leave slim off | Sander (user impact) | the figures above |

## Monitoring

Only the two system partition alerts go live on merge. The NAS stores the mark on `/`.
`nas-capacity-rules` already monitors Volume 1 free space.

- `NASSystemPartitionFreeLow` means less than 15 % free on `/` for an hour.
- `NASSystemPartitionMetricAbsent` means the root size or usage metric has been missing for an hour.

The lock alerts go live only after step 4. They create a warning card without a push notification.

- `HaAltijdCasDown` means the endpoint is unreachable or its certificate was rejected.
- `HaAltijdCasFailedHandshakes` means repeated TLS failures before authentication.
- `HaAltijdCasRefusedCredentials` means repeated authentication failures. Check tokens and signing keys.
- `HaAltijdCasCertificateNotRenewed` means less than 21 days remain or certificate reloads keep failing.
- `HaAltijdCasRecordRefused` means the server has failed to read or validate the record for five minutes.
  Check the record against the mark before attempting recovery.
- `HaAltijdCasRecordNotRenewed` means the record is readable but nobody appears to be renewing the lock.
  The sequence number must stay unchanged over a 15 minute window for ten consecutive minutes.

## Config filter

Unknown integration means dropped. Kept: the lists at the top of `confilter.py`. MQTT and Z-Wave JS come with
step 7. Cloud: only Nabu Casa. Automations, scripts and scenes only by name from `KEEP.json`; without it none.
The output holds real keys of local devices: mode 600, never in a shared place. It reuses
`../ha-twin/sanitize.py`, so a change there runs these tests too.

Not tested yet: a start of a real Home Assistant with the filtered config (step 3).
