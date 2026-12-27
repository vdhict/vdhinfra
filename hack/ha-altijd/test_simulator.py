#!/usr/bin/env python3
"""Plays the design's failures and random sequences over simworld.World.

Invariant: main and slim are never active at the same moment.

Every gap is played twice: with the lease it must stay clean, without it (the design before
the lock had an expiry) or with one of its rules broken the simulator must find two active.
What is left is the moment after a frozen VM wakes; WakeWindow measures it.
"""
import json
import os
import random
import sys
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nas_cas
import nas_herstel
import simworld  # noqa: E402
from lease import Lease, LeaseRules, MainGuard, Record, StoreError, StoreRefused  # noqa: E402
from simworld import DT, World  # noqa: E402
from watcher import Action, P, State, Watcher  # noqa: E402

SEEDS = range(20261221, 20261221 + 150)
HOURS = 6

# name: (fields that start the fault, fields that end it)
FAULTS = {
    "main broken": ({"main_broken": True}, {"main_broken": False}),
    "main hung": ({"main_hung": True}, {"main_hung": False}),
    "main hung, port dead": ({"main_hung": True, "main_broken": True},
                             {"main_hung": False, "main_broken": False}),
    "ceph": ({"ceph_fault": True}, {"ceph_fault": False}),
    "api": ({"api_fault": True}, {"api_fault": False}),
    "power": ({"power": False}, {"power": True}),
    "node off": ("node_on", False),
    "hue": ({"hue": False}, {"hue": True}),
    "nas": ({"nas": False}, {"nas": True}),
    "maintenance": ({"maintenance": True}, {"maintenance": False}),
    "mini off": ({"mini": False}, {"mini": True}),
    "probe unknown": ("unknown", None),
}
# These alone or with others break the design without the lease.
GAP_FAULTS = {
    "node cut": ("node_cut", True),
    "vm network": ({"vm_net": False}, {"vm_net": True}),
    "router": ({"router": False}, {"router": True}),
    "watcher dead": ({"watcher_alive": False}, {"watcher_alive": True}),
    "mini-cluster cut": ({"cut_mini_cluster": True}, {"cut_mini_cluster": False}),
    "main-nas cut": ({"cut_main_nas": True}, {"cut_main_nas": False}),
    "cluster island": ({"cut_mini_cluster": True, "cut_main_nas": True},
                       {"cut_mini_cluster": False, "cut_main_nas": False}),
    "nas answer lost": ({"lost_reply": True}, {"lost_reply": False}),
    "flux sets main to 1": ({"replicas": 1}, {}),
}
# Argus V2, the triple fault: the first pod (the twin) still reaches the NAS while the watcher and the
# new main pod do not. The watcher cannot read the lock, so by AGR-142 it promises. Not part of EVERY:
# it is a known, named residual risk (README), measured on its own below.
TRIPLE = {**FAULTS, **GAP_FAULTS,
          "second main pod": ({"twin_back": True}, {"twin_back": False}),
          "nas gone for watcher and main, not for the first pod": (
              {"cut_slim_nas": True, "cut_main_nas": True}, {"cut_slim_nas": False, "cut_main_nas": False})}
FREEZE = {"vm frozen": ({"vm_frozen": True}, {"vm_frozen": False})}
EVERY = {**FAULTS, **GAP_FAULTS, **FREEZE}
PROBE_NAMES = ["main_port", "main_heartbeat", "router", "hue", "nas", "maintenance", "cluster_api",
               "main_scaled_0", "ceph", "slim", "nodes", "lease", "lease_rec_read", "main_starting"]


def _longest_run(ts):
    """Longest run of consecutive ticks (DT apart) in a list of overlap times, in seconds."""
    run = longest = 0
    prev = None
    for t in ts:
        run = run + DT if prev is not None and t - prev <= DT else DT
        longest, prev = max(longest, run), t
    return longest


def play(seed, faults, hours=HOURS, **world):
    """Random overlapping faults, and per seed other clocks and stop times. Returns world and log."""
    rnd, log, running = random.Random(seed), [], {}
    drift = LeaseRules().max_drift
    w = World(**{**dict(main_drift=rnd.uniform(-drift, drift), vm_drift=rnd.uniform(-drift, drift),
                        wall_offset=rnd.randint(-3600, 3600), clock_jumps=rnd.random() < 0.5,
                        kill_s=rnd.choice([0, 10, 20])), **world})
    for _ in range(hours * 3600 // DT):
        for name in [n for n, (end, _) in running.items() if end <= w.t]:
            undo = running.pop(name)[1]
            undo()
            log.append((w.t, "end " + name))
        if rnd.random() < DT / 900:
            name = rnd.choice(sorted(faults))
            if name not in running:
                on, off = faults[name]
                if on == "unknown":
                    probe = rnd.choice(PROBE_NAMES)
                    w.unknown.add(probe)
                    undo = (lambda p=probe: w.unknown.discard(p))
                elif isinstance(on, str):
                    n = rnd.choice([w.pod if w.pod is not None else 0, rnd.randrange(6)])
                    getattr(w, on)[n] = off
                    undo = (lambda a=on, i=n, v=off: getattr(w, a).__setitem__(i, not v))
                else:
                    w.set(**on)
                    undo = (lambda o=off: w.set(**o))
                running[name] = (w.t + rnd.choice([20, 60, 200, 600, 1800, 5400]), undo)
                log.append((w.t, "start " + name))
        w.step()
        if w.overlap:
            break
    return w, log


class Failures(unittest.TestCase):
    """The table "Hoe het nu is" and the rules of the lock, as designed."""

    def tearDown(self):
        self.assertEqual(self.w.overlap, [], "both active")

    def world(self):
        self.w = World().run(300)
        self.assertFalse(self.w.actions)
        return self.w

    def test_main_broken_after_update_and_return(self):
        w = self.world().set(main_broken=True)
        w.run(420)
        self.assertTrue(w.slim)
        self.assertEqual(w.replicas, 0)
        w.set(main_broken=False).run_to(3, 59)
        self.assertTrue(w.slim, "no return before 04:00")
        w.run_to(4, 10)
        self.assertFalse(w.slim)
        self.assertTrue(w.port_open())
        self.assertIs(w.w.state, State.STANDBY)

    def test_return_fails_retake_one_attempt_per_night(self):
        w = self.world().set(main_broken=True)
        w.run_to(4, 5)
        self.assertFalse(w.slim)
        w.run_to(4, 20)
        self.assertTrue(w.slim, "slim retakes after 10 minutes")
        w.run_to(23, 0)
        self.assertEqual(w.count(Action.SCALE_MAIN_1), 1)
        w.set(main_broken=False).run_to(4, 10, day=1)
        self.assertTrue(w.port_open(), "next night, new attempt")

    def test_heartbeat_stale_with_open_port(self):
        w = self.world().set(main_hung=True).run(300)
        self.assertTrue(w.slim)

    def test_node_lost_main_moves(self):
        w = self.world()
        w.node_on[w.pod] = False
        w.run(170)
        self.assertFalse(w.slim)
        w.run(120)
        self.assertFalse(w.port_open(), "the new pod waits out the lock of the lost pod (B1)")
        w.run(40)   # the new pod also waits out a possible promise of the lost main (85 s)
        self.assertFalse(w.port_open())
        w.run(70)
        self.assertTrue(w.port_open(), "open about 400 s after the node was lost")
        self.assertEqual(w.count(Action.START_SLIM), 0)

    def test_main_starting_covers_the_lock_wait_and_the_takeover_wait(self):
        """Argus V5: a new main pod waits out the lost pod's lock (wait_s) and then the promise TTL
        plus margin (takeover_wait_s) before it opens its port. The probe main_starting must be UP
        for that whole time, or the watcher counts the waiting pod as dead and takes over."""
        w = self.world()
        w.node_on[w.pod] = False
        gaps = []
        for _ in range(60):
            w.run(10)
            if w.pod is not None and w.pod_lan() and not w.port_open() and w.pod_age < 60 + 120 + 85:
                if w.probes().main_starting is not P.UP:
                    gaps.append((w.t, w.pod_age))
        self.assertEqual(gaps, [])

    def test_node_cut_off_with_main_running_is_no_proof(self):
        w = self.world()
        w.node_cut[w.pod] = True
        w.run(3600)
        self.assertIsNotNone(w.pod)
        self.assertFalse(w.active, "without NAS and watcher main stops itself")
        self.assertFalse(w.slim)
        self.assertGreaterEqual(w.count(Action.NOTIFY), 1)

    def test_ceph_lost(self):
        w = self.world().set(ceph_fault=True).run(300)
        self.assertTrue(w.slim)
        w.run_to(4, 40)
        self.assertTrue(w.slim, "no return without Ceph")

    def test_cluster_gone_then_back_main_waits_until_0400(self):
        w = self.world().set(power=False).run(300)
        self.assertTrue(w.slim)
        w.set(power=True).run(3600)
        self.assertTrue(w.slim)
        self.assertFalse(w.active, "main waits at the question")
        w.run_to(4, 10)
        self.assertTrue(w.port_open())

    def test_power_back_everywhere_mini_first(self):
        w = self.world().set(power=False, mini=False).run(600)
        w.set(mini=True).run(100)
        self.assertFalse(w.slim, "VM boot does not start slim")
        w.run(500)
        self.assertTrue(w.slim, "slim within 10 minutes when main stays away")

    def test_api_dead_but_nodes_answer_is_no_proof(self):
        w = self.world().set(api_fault=True, main_broken=True).run(3600)
        self.assertFalse(w.slim)

    def test_mini_gone_main_starts_anyway(self):
        w = self.world().set(mini=False, power=False).run(60)
        w.set(power=True).run(400)
        self.assertTrue(w.port_open())

    def test_maintenance_blocks(self):
        w = self.world().set(maintenance=True, main_broken=True).run(3600)
        self.assertEqual(w.count(Action.SCALE_MAIN_0), 0)
        self.assertFalse(w.slim)

    def test_every_unknown_probe_blocks_takeover(self):
        for name in ("main_port", "router", "hue", "nas", "maintenance", "cluster_api", "main_scaled_0", "slim"):
            with self.subTest(name):
                w = self.world().set(main_broken=True)
                w.unknown = {name}
                self.assertFalse(w.run(1800).slim)
        w = self.world().set(power=False)
        w.unknown = {"nodes"}
        self.assertFalse(w.run(1800).slim)

    def test_vm_network_lost_slim_stops_within_a_minute(self):
        w = self.world().set(power=False).run(300)
        self.assertTrue(w.slim)
        w.set(vm_net=False).run(50)
        self.assertFalse(w.slim)
        w.set(vm_net=True).run(300)
        self.assertTrue(w.slim, "takes over again with fresh proof")

    def test_hue_lost_while_active_keeps_slim(self):
        w = self.world().set(power=False).run(300)
        self.assertTrue(w.set(hue=False).run(600).slim)

    def test_network_lost_then_hue_gone_puts_main_back(self):
        w = self.world().set(main_hung=True).run(300)
        w.set(vm_net=False, main_hung=False).run(100)
        w.set(vm_net=True, hue=False).run(600)
        self.assertTrue(w.port_open(), "main must not stay on 0 with nobody active")


def frozen_slim(w):
    """The Mini freezes the VM with slim active and wakes it when main runs."""
    w.set(power=False).run(600)
    assert w.slim
    w.set(power=True, vm_frozen=True).run(600)
    w.set(vm_frozen=False).run(120)


class Gaps(unittest.TestCase):
    """Each known sequence, with the lease and without it."""

    @staticmethod
    def gap1(w):
        """Slim active, cluster boots, the VM loses its network just before main asks."""
        w.set(power=False).run(600)
        assert w.slim
        w.set(power=True).run(170)
        w.set(vm_net=False).run(600)

    @staticmethod
    def gap2(w):
        """Slim active, the watcher dies, main gets no answer."""
        w.set(power=False).run(600)
        assert w.slim
        w.set(power=True, watcher_alive=False).run(600)

    @staticmethod
    def gap3(w):
        """Only the path between Mini and cluster breaks; both still see the home."""
        w.set(cut_mini_cluster=True).run(600)

    @staticmethod
    def gap3b(w):
        """Slim active, then the same break while the cluster boots."""
        w.set(power=False).run(600)
        assert w.slim
        w.set(power=True, cut_mini_cluster=True).run(600)

    @staticmethod
    def gap5(w):
        """Slim active, main waits on a node; that one node loses its network."""
        w.set(power=False).run(600)
        assert w.slim
        w.set(power=True).run(600)
        assert w.pod is not None and not w.active
        w.node_cut[w.pod] = True
        w.run(600)

    @staticmethod
    def gap3_hung(w):
        """Gap 3 with a main that hangs but still switches."""
        w.set(main_hung=True).run(20)
        w.set(cut_mini_cluster=True).run(600)

    @staticmethod
    def gap3_node(w):
        """Main runs on a node without network, then the rest of the cluster falls silent too."""
        w.node_cut[w.pod] = True
        w.run(100)
        w.set(cut_mini_cluster=True).run(600)

    @staticmethod
    def gap3_nas(w):
        """Gap 3b with the NAS gone as well: a double fault."""
        w.set(power=False).run(600)
        w.set(power=True, cut_mini_cluster=True, nas=False).run(600)

    @staticmethod
    def island(w):
        """The cluster loses Mini and NAS together, and still reaches the devices."""
        w.set(cut_mini_cluster=True, cut_main_nas=True).run(900)

    @staticmethod
    def flux(w):
        """Slim active because main was put on 0; Flux puts it back, with the Mini cut off."""
        w.set(main_broken=True).run(420)
        assert w.slim and w.replicas == 0
        w.set(replicas=1, main_broken=False, cut_mini_cluster=True).run(900)

    ALL = ("gap1", "gap2", "gap3", "gap3b", "gap5", "gap3_hung", "gap3_node", "gap3_nas", "island", "flux")

    def test_never_two_with_the_lease(self):
        for name in self.ALL:
            for kill_s in (0, LeaseRules().kill_s):
                with self.subTest(name, kill_s=kill_s):
                    w = World(kill_s=kill_s).run(300)
                    getattr(self, name)(w)
                    self.assertEqual(w.overlap + w.wake_overlap, [])

    def test_the_simulator_sees_every_gap_without_the_lease(self):
        for name in self.ALL:
            with self.subTest(name):
                w = World(lease=False).run(300)
                getattr(self, name)(w)
                self.assertNotEqual(w.overlap, [])

    def test_flux_puts_main_back_main_waits_and_slim_keeps_running(self):
        w = World().run(300).set(main_broken=True).run(420)
        w.set(replicas=1, main_broken=False).run(1800)
        self.assertTrue(w.slim)
        self.assertFalse(w.active)
        self.assertFalse(w.main_addr())
        self.assertTrue(w.run_to(4, 10).port_open())

    def test_clock_an_hour_off_changes_nothing(self):
        for offset in (-3600, 3600):
            for name in self.ALL:
                w = World(wall_offset=offset, main_drift=0.02, vm_drift=-0.02, kill_s=20).run(300)
                getattr(self, name)(w)
                self.assertEqual(w.overlap + w.wake_overlap, [], name)


class TwoMains(unittest.TestCase):
    """Argus B1: an old main pod that comes back beside a running one. On the lease of
    841e8d56 the two took the lock from each other at every tick."""

    def test_second_main_instance_never_runs_beside_the_first(self):
        w = World().run(300).twin_returns().run(3600)
        self.assertEqual(w.overlap + w.wake_overlap, [])
        self.assertTrue(w.port_open())
        self.assertFalse(w.twin_active)

    def test_second_main_takes_over_only_after_the_first_is_gone(self):
        w = World().run(300).twin_returns().run(60)
        w.set(replicas=0).run(600)
        self.assertEqual(w.overlap + w.wake_overlap, [])


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data, self.marks = Path(tmp.name) / "data", Path(tmp.name) / "marks"
        self.data.mkdir()
        self.marks.mkdir()
        w = self.world = World(cas=True)
        self.record = self.data / "lock.json"
        seq, rec = w.core.get()
        self.record.write_text(json.dumps({"seq": seq, "record": asdict(rec)}))
        (self.marks / "mark").write_text(str(seq))
        self.start_server()
        w.run(300)

    def start_server(self):
        w = self.world
        w.core = nas_cas.CasCore(self.data, self.marks)
        self.addCleanup(w.core._flock.close)
        # Keep each client's memory across the server restart.
        for role, store in (("main", w.main_store), ("slim", w.slim_store)):
            store._t = nas_cas.core_transport(w.core, role, store.reachable)

    def repair(self):
        self.world.core._flock.close()
        nas_herstel.repair(self.data, self.marks)
        self.start_server()

    def test_main_runs_through_rollback_and_repair(self):
        w = self.world
        old = self.record.read_bytes()
        w.run(60)
        before = w.nobody_s
        self.record.write_bytes(old)
        self.assertEqual(nas_herstel.status(self.data, self.marks).verdict, "record older than mark")
        w.run(300)
        during = w.nobody_s - before
        promised = w.guard._promised
        self.repair()
        w.run(400)
        self.assertEqual(w.overlap + w.promise_overlap, [])
        self.assertEqual((during, w.nobody_s - before, w.active, promised is not None),
                         (0, 0, True, True), "outage during rollback, total outage, main active, promise held")

    def test_slim_stops_then_waits_for_repaired_record(self):
        w = self.world.set(main_broken=True).run(420)
        self.assertTrue(w.slim)
        self.record.write_bytes(b"{")
        w.run(80)
        self.assertFalse(w.slim)
        starts = w.count(Action.START_SLIM)
        w.run(300)
        self.assertEqual(w.count(Action.START_SLIM), starts)
        self.repair()
        repaired = w.t
        w.run(900)
        self.assertEqual(w.overlap + w.promise_overlap, [])
        self.assertTrue(w.slim)
        first = min(t for t, action in w.actions if t > repaired and action is Action.START_SLIM)
        self.assertGreaterEqual(first - repaired, w.slim_lease.rules.wait_s())


class NasGone(unittest.TestCase):
    """The choice for main when its NAS route is gone: run on only with the watcher's promise."""

    def test_only_the_nas_gone_main_runs_on_and_can_restart(self):
        w = World().run(300).set(nas=False).run(7200)
        self.assertTrue(w.port_open())
        self.assertEqual(w.nobody_s, 0)
        w._main_off()
        self.assertTrue(w.run(120).port_open())
        w.set(nas=True).run(600)
        self.assertEqual(w.nobody_s, 60)  # the 60 seconds of that restart
        self.assertEqual(w.count(Action.START_SLIM), 0)

    def test_new_main_process_during_nas_outage_runs_on_when_nas_returns(self):
        """AGR-142: main runs on the watcher's promise, gets a new process with the same name
        (record is its own, fence unknown), then the NAS returns: acquire waits, so main must keep
        asking the watcher meanwhile. Nobody-time after the NAS is back must be zero."""
        w = World().run(300).set(nas=False).run(200)
        w._main_off()
        w.guard = MainGuard(instance=w.guard.instance)
        w.run(120)
        before = w.nobody_s
        w.set(nas=True).run(400)
        self.assertTrue(w.active)
        self.assertEqual(w.nobody_s - before, 0)
        self.assertEqual(w.overlap + w.promise_overlap, [])

    def test_watcher_cannot_read_while_nas_up_and_another_main_takes_the_lock(self):
        """Argus 21-12 (2): main A lived on a promise, has its lease again, then main B takes the lock
        while the watcher cannot read the record (router and NAS up). A must stop at once and not ask:
        0 s with two HAs, and the watcher's last record is still A's."""
        from lease import MAIN, Record
        w = World().run(300).set(cut_main_nas=True).run(100)
        self.assertTrue(w.active)
        self.assertIsNotNone(w.guard._promised)
        w.set(cut_main_nas=False).run(200)
        w.slim_store.reachable = lambda: False   # the watcher cannot read, the network and the NAS are fine
        w.record = Record(MAIN + "/pod2", w.record.fence + 1, 0, 90)   # B holds the lock
        w.run(10)
        self.assertFalse(w.active, "A stops at its first look")
        w.run(300)
        self.assertEqual(w.overlap + w.promise_overlap + w.wake_overlap, [])

    def test_a_refusing_lock_server_does_not_stop_main(self):
        """503 from the server: nobody can write, so the watcher keeps promising (AGR-142). No answer at all
        still ends the promise."""
        w = World().run(300)
        read = w.slim_store.read

        def refuse():
            raise StoreRefused("503")
        w.slim_store.read = w.main_store.read = refuse
        before = w.nobody_s
        w.run(1800)
        self.assertEqual((w.nobody_s - before, w.active, w.overlap + w.promise_overlap), (0, True, []))
        w.slim_store.read = w.main_store.read = read
        w.run(600)
        self.assertEqual((w.nobody_s - before, w.active), (0, True))

    @staticmethod
    def no_answer():
        raise StoreError("connection refused")

    def test_refused_on_one_side_only_never_gives_two(self):
        """A firewall or a wrong address can refuse the watcher and the main pod while an old pod, cut off
        from the Mini, still reaches the server. A refused connection is therefore no proof (23-12)."""
        w = World().run(300).twin_returns().set(cut_twin_watcher=True)
        w.slim_store.read = w.main_store.read = self.no_answer
        w.run(3600)
        self.assertEqual(w.overlap + w.promise_overlap + w.wake_overlap, [])

    def test_a_server_restart_within_30_s_keeps_main(self):
        """Why the recovery procedure stops, repairs and starts in one go."""
        for phase in range(0, 60, 10):
            w = World().run(300 + phase)
            read = w.slim_store.read
            before = w.nobody_s

            def refuse():
                raise StoreRefused("503")
            w.slim_store.read = w.main_store.read = refuse
            w.run(300)
            w.slim_store.read = w.main_store.read = self.no_answer
            w.run(30)
            w.slim_store.read = w.main_store.read = read
            w.run(600)
            self.assertEqual((w.nobody_s - before, w.active), (0, True), phase)

    def test_nas_and_path_gone_nobody_runs_and_main_returns_with_either(self):
        for back in ({"nas": True}, {"cut_mini_cluster": False}):
            w = World().run(300).set(nas=False, cut_mini_cluster=True).run(120)
            self.assertFalse(w.active or w.slim)
            self.assertTrue(w.set(**back).run(200).active)
            self.assertEqual(w.overlap, [])

    def test_running_on_without_a_question_gives_two(self):
        w = World(without_nas="run").run(300)
        Gaps.island(w)
        self.assertNotEqual(w.overlap, [])

    def test_slim_stops_when_the_nas_goes(self):
        w = World(kill_s=20).run(300).set(power=False).run(300)
        self.assertTrue(w.slim)
        self.assertFalse(w.set(nas=False).run(80).slim)


class WakeWindow(unittest.TestCase):
    """A frozen VM can send until its guard looks. Measured with steps of one second."""

    def longest(self, **kw):
        nas_gone, worst = kw.pop("nas_gone", False), 0
        for phase in range(DT):
            w = World(dt=1, phase=phase, **kw).run(300)
            w.set(power=False).run(600)
            assert w.slim
            w.set(power=True, vm_frozen=True).run(600)
            assert w.active
            if nas_gone:  # and the VM does not see main either
                w.slim_store.reachable = lambda: False
                w.set(cut_mini_cluster=True)
            w.set(vm_frozen=False).run(200)
            self.assertEqual(w.overlap, [])
            self.assertFalse(w.slim)
            worst = max(worst, len(w.wake_overlap))
        return worst

    def test_window(self):
        for kill in (0, 20):
            self.assertEqual(self.longest(clock_jumps=True, kill_s=kill), 1 + kill)
            self.assertEqual(self.longest(clock_jumps=False, kill_s=kill), 10 + kill)
            self.assertEqual(self.longest(clock_jumps=False, kill_s=kill, nas_gone=True), 44 + kill)
            self.assertEqual(self.longest(clock_jumps=True, kill_s=kill, nas_gone=True), 1 + kill)

    def test_short_freeze_is_harmless(self):
        w = World(dt=1).run(300).set(power=False).run(600)
        w.set(power=True, vm_frozen=True).run(30)
        w.set(vm_frozen=False).run(600)
        self.assertEqual(w.overlap + w.wake_overlap, [])


class BrokenLease(unittest.TestCase):
    """Take one rule out: the simulator must turn red. Else the green tests prove nothing."""

    def red(self, *patches, story=None, **world):
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        if story:
            w = World(**world).run(300)
            story(w)
            self.assertNotEqual(w.overlap, [])
        else:
            self.assertTrue(any(play(s, EVERY)[0].overlap for s in SEEDS))

    def test_no_lease_at_all(self):
        self.assertTrue(any(play(s, EVERY, lease=False)[0].overlap for s in SEEDS))

    def test_holder_does_not_stop_itself(self):
        self.red(mock.patch.object(MainGuard, "may_run", lambda *_: True), story=Gaps.island)

    def test_other_side_does_not_wait(self):
        self.red(mock.patch.object(Lease, "free", lambda *_: True))

    def test_promise_is_not_kept(self):
        real = Watcher.promise_to_main

        def forget(w, now, instance=""):
            ok = real(w, now, instance)
            w._promised_until = 0
            return ok

        def story(w):
            # Main lives on a promise; then the path to the Mini breaks, long after the lease went stale.
            w.set(main_hung=True, cut_main_nas=True).run(170)
            w.set(cut_mini_cluster=True).run(200)
        w = World(kill_s=20).run(300)
        story(w)
        self.assertEqual(w.overlap, [])
        self.red(mock.patch.object(Watcher, "promise_to_main", forget), story=story, kill_s=20)

    def test_write_does_not_check_the_old_record(self):
        def blind(store, old, new):
            store.world.record = new
            return True

        def no_look(lease, now, store):
            return lease.valid(now) and store.swap(None, Record(lease.me, 1, 0, 90)) \
                and (setattr(lease, "_renewed", now) or True)
        self.red(mock.patch.object(simworld.NasStore, "swap", blind),
                 mock.patch.object(Lease, "renew", no_look))


class RandomSequences(unittest.TestCase):
    def test_second_main_pod_with_other_faults(self):
        """A second main pod beside the others. The watcher refuses its promise when it reads the
        lock itself and sees another main instance renewing it, and a main that takes over from
        another main waits out the promise TTL plus a margin. Strict overlap and promise_overlap
        must both be empty."""
        faults = {**FAULTS, **GAP_FAULTS, "second main pod": ({"twin_back": True}, {"twin_back": False})}
        bad, promise = [], []
        for s in SEEDS:
            w = play(s, faults)[0]
            if w.overlap:
                bad.append(s)
            if w.promise_overlap:
                promise.append(s)
        self.assertEqual(bad, [], f"{len(bad)} of {len(SEEDS)} seeds have two active")
        self.assertEqual(promise, [], f"{len(promise)} of {len(SEEDS)} seeds: promise overlap")

    def test_the_same_sequences_through_the_nas_adapter(self):
        """The stores run through nas_cas.CasStore and CasCore (If-Match, seq, fail closed) instead of the bare
        record. Nothing may get worse than without the adapter: the 150 regular seeds, with and without the
        second pod, and the seeds that once had an overlap.
        The long series are measured in the README (6000, 20000 sequences)."""
        faults = {**FAULTS, **GAP_FAULTS, "second main pod": ({"twin_back": True}, {"twin_back": False})}
        for s in SEEDS:
            w = play(s, faults, cas=True)[0]
            self.assertEqual((w.overlap, w.promise_overlap), ([], []), s)
        for seed in (1002540, 1003590, 1005558):
            self.assertEqual(play(seed, faults, cas=True)[0].promise_overlap, [], seed)
        self.assertEqual(play(1004462, TRIPLE, cas=True)[0].overlap, [])

    def test_second_main_pod_promise_overlap_known_seeds(self):
        """tsk-2026-12-21-122: seeds that once had promise_overlap. 1000348: the second pod stopped
        without the NAS confirming, its old record stayed; main started on the watcher's promise;
        when the NAS came back the pod took its own old record as continuous and went active at once.
        Now an own record counts as continuous only if the instance did not stop since."""
        faults = {**FAULTS, **GAP_FAULTS, "second main pod": ({"twin_back": True}, {"twin_back": False})}
        for s in (1000058, 1000150, 1000199, 1000218, 1000348, 1000390, 1000421, 1000517,
                  1000880, 1001521, 1001763, 1002497, 1004433, 1004774, 1005192, 1005313, 1005428):
            self.assertEqual(play(s, faults)[0].promise_overlap, [], s)

    def test_triple_fault_is_played_and_measured(self):
        """Argus V2: the triple fault is played now (it was not: the second pod always had the NAS and
        lease_rec_read was never made unknown). Measured 21-12: 1 of 6000 sequences from 1000000 has two
        active (1004462, one step of 10 s, measured 22-12) and 42 of 6000 a promise_overlap. That is the named residual risk of the
        README (owner Hestia, closed by the NAS adapter of step 4). The 150 regular seeds stay clean."""
        self.assertEqual([s for s in SEEDS if play(s, TRIPLE)[0].overlap], [])

    def test_double_and_triple_fault_seeds_stay_closed(self):
        """Seeds that had two active (1004462) or a promise_overlap (the others; 1005491 and 1005593 ran
        820 and 1020 s) before guards reported the lock to the watcher and a lapsed record stopped counting
        as continuous (23-12)."""
        faults = {**FAULTS, **GAP_FAULTS, "second main pod": ({"twin_back": True}, {"twin_back": False})}
        for s, f in ((1002540, faults), (1003590, faults), (1005558, faults), (1005925, faults),
                     (1004462, TRIPLE), (1005491, TRIPLE), (1005593, TRIPLE)):
            w = play(s, f)[0]
            self.assertEqual((w.overlap, w.promise_overlap), ([], []), s)

    def test_quadruple_fault_is_the_residual(self):
        """The old pod also cannot reach the Mini: its report never arrives. Measured 23-12, 6000 sequences:
        0 two active, 3 promise_overlap, longest 70 s."""
        faults = {**TRIPLE, "old pod cut from the Mini": ({"cut_twin_watcher": True},
                                                          {"cut_twin_watcher": False})}
        longest = []
        for s in (1000245, 1002248, 1004915):
            w = play(s, faults)[0]
            self.assertEqual(w.overlap, [], s)
            longest.append(_longest_run(w.promise_overlap))
        self.assertEqual(longest, [20, 50, 70])

    def test_watcher_restart_during_a_nas_outage_stops_main_about_140_s(self):
        """Argus V4 (d): a restarted watcher remembers no promise (restore: promised to '?'), so main's
        next question gets no for wait_s. Measured 21-12: main's port closed 140 s (120 s wait plus
        ticks), the same for outage ages 200 s to 7200 s and any phase of the promise. No overlap."""
        for before in (200, 1000, 7200):
            for phase in (0, 20, 45, 70):
                w = World().run(300).set(nas=False).run(before + phase)
                self.assertTrue(w.port_open())
                w.w = Watcher.restore(w.w.snapshot(), w.rules)
                start = w.nobody_s
                w.run(400)
                self.assertEqual(w.nobody_s - start, 140, (before, phase))
                self.assertTrue(w.active)
                self.assertEqual(w.overlap + w.promise_overlap, [])

    def test_every_fault_together(self):
        bad, starts = [], 0
        for seed in SEEDS:
            w, log = play(seed, EVERY)
            starts += w.count(Action.START_SLIM)
            if w.overlap:
                bad.append((seed, w.overlap[0], log[-12:]))
        self.assertGreater(starts, len(SEEDS) // 4, "the sequences must really reach a takeover")
        self.assertEqual(bad[:3], [], f"{len(bad)} of {len(SEEDS)} seeds have both active")

    def test_strictly_never_two_without_a_frozen_vm(self):
        for seed in SEEDS:
            w, log = play(seed, {**FAULTS, **GAP_FAULTS})
            self.assertEqual(w.overlap + w.wake_overlap, [], (seed, log[-12:]))


if __name__ == "__main__":
    unittest.main()
