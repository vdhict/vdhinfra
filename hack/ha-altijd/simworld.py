"""Model of both HAs, the cluster, the VM and the network, for test_simulator.py.

Pessimistic where the design is unsure: a main HA that lost Ceph, its port or its
heartbeat still counts as running (its automations may go on). Seconds are simulated.
Simplified: a pod on a cut-off node is not replaced elsewhere.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from watcher import (NODES, Action, Answer, P, Probes, Rules, State, Watcher,
                     main_start_decision)

DT = 10
START = datetime(2027, 1, 10, 0, 30)
BOOT_S, STOP_S, CLUSTER_BOOT_S, MOVE_S = 60, 20, 180, 120
LEASE_S = 50  # PROPOSAL 2


def b(x):
    return P.UP if x else P.DOWN


class World:
    """proposals: subset of {1, 2, 3}; see README. Empty is the design as written."""

    def __init__(self, proposals=()):
        self.prop = set(proposals)
        self.rules = Rules(nas_mark=3 in self.prop)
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
        self.ghosts, self.dead_node_s, self.term_s, self.silent_s = [], 0, 0, 0
        self.nas_main_mark = self.nas_slim_mark = 0             # time of the last write
        # slim
        self.slim, self.lease = False, 0
        self.actions, self.states, self.overlap = [], [], []

    # derived ----------------------------------------------------------------
    @property
    def local(self):
        return START + timedelta(seconds=self.t)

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

    # one step -----------------------------------------------------------------
    def step(self):
        self.t += DT
        self._cluster()
        self._main()
        self._vm()
        if self.active and self.slim and not self.vm_frozen:
            self.overlap.append(self.t)
        self.states.append(self.w.state)

    def _cluster(self):
        if not self.power:
            self.cluster_boot = CLUSTER_BOOT_S
        else:
            self.cluster_boot = max(0, self.cluster_boot - DT)
        self.ghosts = [n for n in self.ghosts if not (self.api() and self.node_on[n])]
        if self.pod is not None and not self.node_ok(self.pod):
            self.active, self.port_age = False, 0
            self.dead_node_s += DT
            if self.api() and self.dead_node_s >= MOVE_S:
                self.ghosts.append(self.pod)
                self.pod = None
        else:
            self.dead_node_s = 0
        if self.pod is not None and self.replicas == 0 and self.api() and self.pod_lan():
            self.term_s += DT
            if self.term_s >= STOP_S:
                self.pod, self.active, self.port_age = None, False, 0
        else:
            self.term_s = 0
        if self.pod is None and self.replicas and self.ceph():
            free = [n for n in range(NODES) if self.node_on[n] and not self.node_cut[n]]
            self.pod, self.port_age, self.silent_s = free[self.t // DT % len(free)], 0, 0

    def _main(self):
        if self.pod is None or not self.node_ok(self.pod):
            return
        if self.active:
            self.port_age += DT
            if self.main_broken and self.port_age >= BOOT_S and not self.main_hung:
                self.active, self.port_age = False, 0   # crash loop: asks again at the next start
            elif self.pod_lan() and self.nas and not self.main_hung:
                self.nas_main_mark = self.t
            return
        if not self.ceph():
            return
        reach = (self.vm_to_cluster() and self.pod_lan() and self.watcher_alive and not self.vm_frozen)
        answer = self.w.answer_main_start() if reach else Answer.SILENT
        sees = b(self.pod_lan() and self.router)
        counts = answer is Answer.SILENT and not (1 in self.prop and sees is not P.UP)
        self.silent_s = self.silent_s + DT if counts else 0
        if counts and 3 in self.prop and self.nas:
            self.nas_main_mark = self.t  # announces the start, see main_start_decision
        mark = P.UNKNOWN
        if 3 in self.prop and self.nas and self.pod_lan():
            mark = b(self.t - self.nas_slim_mark < 120 and self.nas_slim_mark > 0)
        if main_start_decision(answer, self.silent_s, mark, 90 if 1 in self.prop else 0, sees):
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
            "nas_main_mark": (b(self.t - self.nas_main_mark < 180) if lan and self.nas else P.UNKNOWN),
        }
        v.update({k: P.UNKNOWN for k in self.unknown if k in v})
        nodes = tuple(b(cl and self.node_ok(n) and not self.node_cut[n]) for n in range(NODES))
        if "nodes" in self.unknown:
            nodes = nodes[:-1] + (P.UNKNOWN,)
        return Probes(nodes=nodes, **v)

    def _vm(self):
        if not self.mini:
            self.slim = False
            self.w = Watcher.restore(self.w.snapshot(), self.rules)
            return
        if self.vm_frozen:
            self.waking = True
            return
        if self.waking:  # slim runs again before the watcher's next tick
            self.waking = False
            return
        if not self.watcher_alive:
            self.w = Watcher.restore(self.w.snapshot(), self.rules)
            self.lease += DT
            if 2 in self.prop and self.lease >= LEASE_S:
                self.slim = False
        else:
            self.lease = 0
            for act, _ in self.w.tick(self.t, self.local, self.probes()):
                self.do(act)
        if self.slim and self.vm_lan() and self.nas:
            self.nas_slim_mark = self.t

    def do(self, act):
        self.actions.append((self.t, act))
        if act is Action.START_SLIM:
            self.slim = True
        elif act is Action.STOP_SLIM:
            self.slim = False
        elif act in (Action.SCALE_MAIN_0, Action.SCALE_MAIN_1) and self.vm_to_cluster() and self.api():
            self.replicas = int(act is Action.SCALE_MAIN_1)

    # helpers for tests -----------------------------------------------------------
    def run(self, seconds):
        for _ in range(int(seconds // DT)):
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
