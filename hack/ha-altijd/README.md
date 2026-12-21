# ha-altijd: the slim Home Assistant that takes over (card tsk-2026-12-21-122)

Build step 1: decision logic and config filter, code only. Nothing here talks to Home Assistant, the
cluster or a VM, and nothing is deployed. Python stdlib only.

| File | Does |
|---|---|
| `watcher.py` | the state machine: `Probes` in, actions out; also main's side of the lock (`main_start_decision`) |
| `simworld.py`, `test_simulator.py` | a model of both HAs, the cluster and the network; plays every failure and random sequences |
| `confilter.py` | main's config tar to the slim config tar, allowlist only, SQLite, fails closed |
| `test_watcher.py`, `test_confilter.py` | one rule at a time; made-up fixtures |

Run: `for t in watcher confilter simulator; do python3 hack/ha-altijd/test_$t.py; done` (about 5 seconds).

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

## Design gaps

The rules as written break "never two active" in the cases below. Tests marked `expectedFailure` pin them with
the strict invariant; they turn the run red as soon as the behaviour changes.

| Gap | Sequence | Smallest change |
|---|---|---|
| 1 | slim active, cluster boots, VM loses its network, main asks, silence, starts at once; slim stops up to a minute later | main starts after 90 seconds of silence (proposal 1) |
| 2 | slim active, the watcher process dies, main hears silence and starts; slim runs on | slim stops itself within a minute without its watcher (proposal 2) |
| 3 | only the path between Mini and cluster breaks: silence looks like proof, on both sides | both write a mark on the NAS; silence counts only with a stale mark, and main marks before it starts (proposal 3) |
| 4 | the VM freezes with slim active, main starts, the VM wakes | none found; slim yields at the first tick after waking |
| 5 | slim active, main waits on a node, that node loses its network: silence, main starts | silence counts only while main's node sees the router (part of proposal 1) |

The proposals are in the code, off by default. With all three on, still open: gap 4, and gap 3 together with a
second fault (NAS gone, main hanging, or main on a node without network). Main starting after silence and "never
two" cannot both hold in every double fault; the design chose that main starts.

## Config filter

Unknown integration means dropped. Kept: the lists at the top of `confilter.py`. MQTT and Z-Wave JS come with
step 7. Cloud: only Nabu Casa. Automations, scripts and scenes only by name from `KEEP.json`; without it none.
The output holds real keys of local devices: mode 600, never in a shared place. It reuses
`../ha-twin/sanitize.py`, so a change there runs these tests too.

Not tested yet: a start of a real Home Assistant with the filtered config (step 3).
