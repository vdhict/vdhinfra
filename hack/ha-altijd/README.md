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
| with the lock, every fault | 0 of 20000 outside the wake window, 691 of 20000 inside it |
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
- Two main pods at once (an old one on a lost node) are left to Kubernetes; the fence stops the older one at its
  next renewal.
- The guard beside slim and around main must be something that fails closed (it dies, HA dies). Step 5.
- The NAS adapter (atomic write on the share) is not built; the tests use an in-memory store.

## Config filter

Unknown integration means dropped. Kept: the lists at the top of `confilter.py`. MQTT and Z-Wave JS come with
step 7. Cloud: only Nabu Casa. Automations, scripts and scenes only by name from `KEEP.json`; without it none.
The output holds real keys of local devices: mode 600, never in a shared place. It reuses
`../ha-twin/sanitize.py`, so a change there runs these tests too.

Not tested yet: a start of a real Home Assistant with the filtered config (step 3).
