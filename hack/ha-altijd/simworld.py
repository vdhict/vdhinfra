"""Model of both HAs, the cluster, the VM and the network, for test_simulator.py.

Pessimistic where the design is unsure: a main HA that lost Ceph, its port or its
heartbeat still counts as running (its automations may go on). Seconds are simulated.
Simplified: a pod on a cut-off node is not replaced elsewhere, and a node never freezes.
twin_returns() adds a second main pod at the same time (Argus B1): every pod is its own
instance in the lock.

World(lease=False) is the design before the lock had an expiry; the tests use it to show
that the simulator does find two active HAs. Overlaps are kept in two lists: `overlap`,
`wake_overlap` for the moments right after a frozen VM wakes, which the lease shortens
but cannot remove, and `promise_overlap`: main on a promise while a second pod took the stale lock.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from lease import FREE, MAIN, SLIM, Lease, LeaseRules, MainGuard, Record, Store, StoreError, StoreRefused
from nas_cas import CasCore, CasStore, core_transport
from watcher import (NODES, main_starting_probe, Action, Answer, P, Probes, Rules, State, Watcher,
                     main_may_ask_for_lease)

DT = 10
START = datetime(2027, 1, 10, 0, 30)
BOOT_S, STOP_S, CLUSTER_BOOT_S, MOVE_S = 60, 20, 180, 120


def b(x):
    return P.UP if x else P.DOWN


class NasStore(Store):
    """The record as one side sees it. lost_reply: the write happens, the answer does not arrive."""

    def __init__(self, world, reachable):
        self.world, self.reachable = world, reachable

    def read(self):
        if not self.reachable():
            raise StoreError("NAS not reachable")
        return self.world.record

    def swap(self, old, new):
        if self.read() != old:
            return False
        self.world.record = new
        if self.world.lost_reply:
            raise StoreError("no answer")
        return True


class World:
    """without_nas: what main does when only its NAS route is gone.
    "ask" (the choice): run on while the watcher promises that slim stays off
    "run": run on, no questions; "stop": stop, no second route
    """

    def __init__(self, lease=True, without_nas="ask", dt=DT, main_drift=0.0, vm_drift=0.0,
                 wall_offset=0, clock_jumps=True, kill_s=0, phase=0, cas=False):
        self.with_lease, self.without_nas, self.dt = lease, without_nas, dt
        self.main_rate, self.vm_rate = 1 + main_drift, 1 + vm_drift
        self.wall_offset, self.clock_jumps, self.kill_s, self.phase = wall_offset, clock_jumps, kill_s, phase
        self.main_clock, self.vm_clock = 5000.0, 90000.0   # monotonic clocks have no common zero
        self.cas = cas   # True: the stores run through the CAS adapter logic (nas_cas.py) instead of the bare record
        self._rec = Record(FREE, 7, 0, 90)
        if cas:
            self.core = CasCore()
            self.core._seq = self.core._mark = 1
            self.core._rec = self._rec
        self.lost_reply = self.cut_main_nas = self.cut_slim_nas = False
        self.cut_twin_watcher = False   # the old pod reaches the NAS but not the Mini
        self.rules = Rules()
        self.guard = MainGuard(instance="pod1")
        self.main_store = self._store(MAIN, lambda: self.nas and self.pod_lan() and not self.cut_main_nas)
        self.slim_lease = Lease(SLIM)
        self.slim_store = self._store(SLIM, lambda: self.nas and self.vm_lan() and not self.cut_slim_nas)
        self.main_dying = self.slim_dying = None  # seconds left until really off
        self.slim_addr = False
        self.wake_t, self.wake_overlap, self.nobody_s = None, [], 0
        self.promise_overlap = []
        self.w = Watcher(rules=self.rules)
        self.t = 0
        # house and network
        self.power = self.mini = self.router = self.hue = self.nas = True
        self.vm_net = self.watcher_alive = True
        self.vm_frozen = self.waking = self.cut_mini_cluster = self.maintenance = False
        self.unknown = set()          # probe names whose measurement fails
        # cluster
        self.node_on = [True] * NODES
        self.node_cut = [False] * NODES
        self.api_fault = self.ceph_fault = False
        self.cluster_boot = 0
        # main
        self.replicas, self.main_broken, self.main_hung = 1, False, False
        self.pod, self.active, self.port_age = 2, True, BOOT_S  # pod: node number or None
        self.ghosts, self.dead_node_s, self.term_s = [], 0, 0
        self.pod_age, self.pods_made = BOOT_S + LeaseRules().wait_s(), 1
        # slim
        self.slim = False
        self.twin = self.twin_active = None   # a second main pod, see twin_returns()
        self.actions, self.states, self.overlap = [], [], []
        if lease:   # the world starts with a main that has been running for longer than the takeover wait
            self.guard.start(self.main_clock - LeaseRules().takeover_wait_s() - 1, self.main_store, lambda: False)
            self.guard.start(self.main_clock, self.main_store, lambda: False)

    # derived ----------------------------------------------------------------
    @property
    def local(self):
        return START + timedelta(seconds=self.t + self.wall_offset)

    def api(self):
        up = sum(on and not cut for on, cut in zip(self.node_on, self.node_cut))
        return self.power and up >= 4 and not self.api_fault and self.cluster_boot <= 0

    def ceph(self):
        return self.api() and not self.ceph_fault

    def node_ok(self, n):
        return self.power and self.node_on[n]

    def vm_lan(self):
        return self.mini and self.vm_net

    def vm_to_cluster(self):
        return self.vm_lan() and not self.cut_mini_cluster

    def pod_lan(self):
        return self.pod is not None and self.node_ok(self.pod) and not self.node_cut[self.pod]

    def port_open(self):
        return (self.active and self.port_age >= BOOT_S and not self.main_broken
                and not self.ceph_fault and self.pod_lan())

    def main_addr(self):
        return self.active and self.pod_lan() and self.guard.may_run(self.main_clock)

    def beat(self):
        """The watcher and the guard of main look every 10 seconds, not every step."""
        return (self.t + self.phase) % DT < self.dt

    # one step -----------------------------------------------------------------
    @property
    def record(self):
        return self.core._rec if self.cas else self._rec

    @record.setter
    def record(self, rec):
        if self.cas:   # somebody else changed the record behind the NAS's back: a new version
            self.core._seq += 1
            self.core._mark = max(self.core._mark, self.core._seq)
            self.core._rec = rec
        self._rec = rec

    def _store(self, role, reachable):
        if not self.cas:
            return NasStore(self, reachable)
        world, call = self, core_transport(self.core, role, reachable)

        def transport(method, headers, body):
            out = call(method, headers, body)
            if method == "PUT" and out[0] == 200 and world.lost_reply:
                raise StoreError("no answer")
            return out
        store = CasStore(transport)
        store.reachable = reachable
        return store

    def step(self):
        self.t += self.dt
        self.main_clock += self.dt * self.main_rate
        if not self.vm_frozen or self.clock_jumps:
            self.vm_clock += self.dt * self.vm_rate
        self._cluster()
        self._main()
        self._twin()
        self._vm()
        both = self.active and self.slim or self.active and self.twin_active
        address = self.with_lease and self.main_addr() and self.slim_addr
        if (both or address) and not self.vm_frozen:
            woke = self.wake_t is not None and self.t - self.wake_t < LeaseRules().latest_off_s()
            # Known and named: main lives on the watcher's promise (no NAS for it), the second pod
            # reaches the NAS and takes the stale lock after wait_s. Kept apart, bounded by the test.
            promise = (self.twin_active and self.active and (self.guard._promised is not None
                                                         or self.main_dying is not None)
                       and not self.guard.lease.valid(self.main_clock)
                       and self.twin.lease.valid(self.main_clock))
            (self.promise_overlap if promise else self.wake_overlap if woke else self.overlap).append(self.t)
        self.nobody_s += self.dt * (not self.port_open() and not (self.slim and not self.vm_frozen))
        self.states.append(self.w.state)

    def _cluster(self):
        if not self.power:
            self.cluster_boot = CLUSTER_BOOT_S
        else:
            self.cluster_boot = max(0, self.cluster_boot - self.dt)
        self.ghosts = [n for n in self.ghosts if not (self.api() and self.node_on[n])]
        if self.pod is not None:
            self.pod_age += self.dt
        if self.pod is not None and not self.node_ok(self.pod):
            self._main_off()
            self.dead_node_s += self.dt
            if self.api() and self.dead_node_s >= MOVE_S:
                self.ghosts.append(self.pod)
                self.pod = None
        else:
            self.dead_node_s = 0
        if self.pod is not None and self.replicas == 0 and self.api() and self.pod_lan():
            self.term_s += self.dt
            if self.term_s >= STOP_S:
                self._main_off()   # the guard releases the lease on a clean stop
                self.pod = None
        else:
            self.term_s = 0
        if self.pod is None and self.replicas and self.ceph():
            free = [n for n in range(NODES) if self.node_on[n] and not self.node_cut[n]]
            self.pod, self.port_age, self.pod_age = free[self.t // DT % len(free)], 0, 0
            self.pods_made += 1
            self.guard = MainGuard(instance="pod%d" % self.pods_made)

    def _main_off(self):
        if self.active and self.with_lease and self.pod is not None:
            self.guard.stopped(self.main_clock, self.main_store)
        self.active, self.port_age, self.main_dying = False, 0, None

    def twin_returns(self):
        """An old main pod comes back on a node that was half cut off: the API had given it up
        and started a new pod, but this one still reaches the NAS and keeps trying to run.
        It is its own instance with its own guard; it never answers to the watcher."""
        self.twin, self.twin_active = MainGuard(instance="twin"), False
        self.twin_store = self._store(MAIN, lambda: self.nas)
        return self

    @property
    def twin_back(self):
        return self.twin is not None

    @twin_back.setter
    def twin_back(self, on):
        """For random sequences: on, the old pod returns; off, it is gone (killed, no release)."""
        if on:
            self.twin_returns()
        else:
            self.twin = self.twin_active = None

    def _twin(self):
        if self.twin is None or not self.with_lease or not self.beat():
            return
        if self.twin_active:
            if not self.twin.keep(self.main_clock, self.twin_store, self._twin_ask, self._twin_report):
                self.twin_active = False
                self.twin.stopped(self.main_clock, self.twin_store)
        elif self.twin.start(self.main_clock, self.twin_store, self._twin_ask, self._twin_report):
            self.twin_active = True

    def _ask(self, instance=None, store=None):
        """Main's guard asks the watcher for a promise, when it has no lease."""
        guard = self.guard if instance is None else self.twin
        store = store or self.main_store
        if self.without_nas == "stop":
            return False
        if self.without_nas == "run":
            return not store.reachable()
        return self._watcher_answers() and self.w.promise_to_main(self.vm_clock, guard.lease.me)

    def _twin_ask(self):
        return self._ask("twin", self.twin_store)

    def _report(self):
        if self._watcher_answers():
            return self.w.hold_report(self.vm_clock, self.guard.lease.me)
        return False

    def _twin_report(self):
        if (self.vm_to_cluster() and self.watcher_alive and not self.vm_frozen and not self.cut_twin_watcher):
            return self.w.hold_report(self.vm_clock, self.twin.lease.me)
        return False

    def _watcher_answers(self):
        return (self.vm_to_cluster() and self.pod_lan() and self.watcher_alive and not self.vm_frozen)

    def _main(self):
        if self.pod is None or not self.node_ok(self.pod):
            return
        if self.active:
            self.port_age += self.dt
            if self.main_dying is not None:
                self.main_dying -= self.dt
                if self.main_dying <= 0:
                    self._main_off()
            elif self.main_broken and self.port_age >= BOOT_S and not self.main_hung:
                self._main_off()   # crash loop: asks again at the next start
            elif self.with_lease and self.beat() \
                    and not self.guard.keep(self.main_clock, self.main_store, self._ask, self._report):
                self.main_dying = self.kill_s
                if not self.kill_s:
                    self._main_off()
            return
        if not self.ceph() or not self.beat():
            return
        answer = self.w.answer_main_start() if self._watcher_answers() else Answer.SILENT
        if main_may_ask_for_lease(answer) and (
                not self.with_lease or self.guard.start(self.main_clock, self.main_store, self._ask, self._report)):
            self.active, self.port_age = True, 0

    def probes(self):
        lan, cl = self.vm_lan(), self.vm_to_cluster()
        api = cl and self.api()
        v = {
            "main_port": b(cl and self.port_open()),
            "main_heartbeat": (b(not self.main_hung) if cl and self.port_open() else P.UNKNOWN),
            "router": b(lan and self.router), "hue": b(lan and self.hue), "nas": b(lan and self.nas),
            "maintenance": b(self.maintenance), "cluster_api": b(api),
            "main_scaled_0": (b(self.replicas == 0 and self.pod is None and not self.ghosts)
                              if api else P.UNKNOWN),
            "ceph": b(self.ceph()) if api else P.UNKNOWN,
            "slim": b(self.slim),
            "lease": b(not self.with_lease or self.slim_lease.valid(self.vm_clock)),
            "main_starting": (main_starting_probe(self.t - self.pod_age, self.t, slack=DT,
                                                  running=self.pod is not None and self.pod_lan(),
                                                  ready=self.port_open())
                              if api else P.UNKNOWN),
        }
        if self.with_lease:   # the watcher reads the lock with its own NAS view
            try:
                v["lease_rec"], v["lease_rec_read"] = self.slim_store.read(), P.UP
            except StoreRefused:
                v["lease_rec_read"] = P.DOWN
            except StoreError:
                pass
        v.update({k: P.UNKNOWN for k in self.unknown if k in v})
        nodes = tuple(b(cl and self.node_ok(n) and not self.node_cut[n]) for n in range(NODES))
        if "nodes" in self.unknown:
            nodes = nodes[:-1] + (P.UNKNOWN,)
        return Probes(nodes=nodes, **v)

    def _slim_off(self):
        self.slim, self.slim_addr, self.slim_dying = False, False, None

    def _slim_stop(self):
        if self.slim and self.slim_dying is None:
            self.slim_dying = self.kill_s
            if not self.kill_s:
                self._slim_off()

    def _vm(self):
        if not self.mini:
            self._slim_off()
            self.slim_lease = Lease(SLIM)
            self.w = Watcher.restore(self.w.snapshot(), self.rules)
            return
        if self.vm_frozen:
            self.waking = True
            return
        if self.waking:  # slim runs again before anything in the VM looks at the clock
            self.waking, self.wake_t = False, self.t
            return
        if self.slim_dying is not None:
            self.slim_dying -= self.dt
            if self.slim_dying <= 0:
                self._slim_off()
        if self.with_lease and self.slim and not self.slim_lease.valid(self.vm_clock):
            self._slim_stop()   # the guard beside slim, looks every second, needs no watcher
        if not self.watcher_alive:
            self.w = Watcher.restore(self.w.snapshot(), self.rules)
            return
        if not self.beat():
            return
        if self.with_lease:
            now = self.vm_clock
            if self.slim_lease.valid(now):
                self.slim_lease.renew(now, self.slim_store)
            else:
                try:
                    self.slim_lease.observe(now, self.slim_store)
                except StoreError:
                    pass
        for act, _ in self.w.tick(self.vm_clock, self.local, self.probes()):
            self.do(act)

    def do(self, act):
        self.actions.append((self.t, act))
        if act is Action.START_SLIM:
            self.slim, self.slim_dying = True, None
        elif act is Action.STOP_SLIM:
            self._slim_stop()
        elif act is Action.ACQUIRE_LEASE:
            self.slim_lease.acquire(self.vm_clock, self.slim_store)
        elif act is Action.RELEASE_LEASE:
            self.slim_lease.release(self.vm_clock, self.slim_store)
        elif act is Action.CLAIM_ADDRESS:
            self.slim_addr = True
        elif act is Action.DROP_ADDRESS:
            self.slim_addr = False
        elif act in (Action.SCALE_MAIN_0, Action.SCALE_MAIN_1) and self.vm_to_cluster() and self.api():
            self.replicas = int(act is Action.SCALE_MAIN_1)

    # helpers for tests -----------------------------------------------------------
    def run(self, seconds):
        for _ in range(int(seconds // self.dt)):
            self.step()
        return self

    def run_to(self, hour, minute=0, day=0):
        goal = START.replace(hour=hour, minute=minute) + timedelta(days=day)
        return self.run((goal - self.local).total_seconds())

    def set(self, **kw):
        for k, v in kw.items():
            if not hasattr(self, k):
                raise AttributeError(k)
            setattr(self, k, v)
        return self

    def count(self, act):
        return sum(a is act for _, a in self.actions)


__all__ = ["World", "State", "DT"]
