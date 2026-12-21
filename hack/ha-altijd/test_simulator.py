#!/usr/bin/env python3
"""Plays the design's failures and random sequences over simworld.World.

Invariant: main and slim are never active at the same moment.

Tests with @expectedFailure pin the DESIGN GAPS: the rules as written really break the
invariant there. They are left failing on purpose; when the design changes they turn
into an "unexpected success", which makes the run red until the mark is removed.
"""
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from simworld import DT, World  # noqa: E402
from watcher import Action, State  # noqa: E402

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
# These alone or with others break the rules as written (see the pinned gaps).
GAP_FAULTS = {
    "node cut": ("node_cut", True),
    "vm network": ({"vm_net": False}, {"vm_net": True}),
    "router": ({"router": False}, {"router": True}),
    "watcher dead": ({"watcher_alive": False}, {"watcher_alive": True}),
    "mini-cluster cut": ({"cut_mini_cluster": True}, {"cut_mini_cluster": False}),
}
CUT = "mini-cluster cut"
EXCLUSIVE = ((CUT, "nas"), (CUT, "main hung"), (CUT, "main hung, port dead"),
             (CUT, "node cut"))
PROBE_NAMES = ["main_port", "main_heartbeat", "router", "hue", "nas", "maintenance", "cluster_api",
               "main_scaled_0", "ceph", "slim", "nodes"]


def play(seed, faults, proposals=(), exclusive=()):
    """Random overlapping faults; exclusive: pairs that never overlap. Returns world and log."""
    rnd, w, log, running = random.Random(seed), World(proposals), [], {}
    for _ in range(HOURS * 3600 // DT):
        for name in [n for n, (end, _) in running.items() if end <= w.t]:
            undo = running.pop(name)[1]
            undo()
            log.append((w.t, "end " + name))
        if rnd.random() < DT / 900:
            name = rnd.choice(sorted(faults))
            blocked = any(name in pair and (set(pair) - {name}) & set(running) for pair in exclusive)
            if name not in running and not blocked:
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
        self.assertTrue(w.port_open())
        self.assertEqual(w.count(Action.START_SLIM), 0)

    def test_node_cut_off_with_main_running_is_no_proof(self):
        w = self.world()
        w.node_cut[w.pod] = True
        w.run(3600)
        self.assertTrue(w.active)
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


class DesignGaps(unittest.TestCase):
    """The strict invariant on the rules as written. See README, Design gaps."""

    def overlap(self, proposals, story):
        w = World(proposals).run(300)
        story(w)
        self.assertEqual(w.overlap, [], "both active")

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
    def gap4(w):
        """The Mini freezes the VM with slim active and wakes it when main runs."""
        w.set(power=False).run(600)
        assert w.slim
        w.set(power=True, vm_frozen=True).run(600)
        w.set(vm_frozen=False).run(60)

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
        """Gap 3 with a main that hangs but still switches: the residual risk the design names."""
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

    @unittest.expectedFailure
    def test_gap1_vm_network_lost_while_main_asks(self):
        self.overlap((), self.gap1)

    @unittest.expectedFailure
    def test_gap2_watcher_dead_while_slim_active(self):
        self.overlap((), self.gap2)

    @unittest.expectedFailure
    def test_gap3_cut_between_mini_and_cluster(self):
        self.overlap((), self.gap3)

    @unittest.expectedFailure
    def test_gap3b_cut_while_slim_active(self):
        self.overlap((), self.gap3b)

    @unittest.expectedFailure
    def test_gap4_vm_frozen_open_also_with_proposals(self):
        self.overlap((1, 2, 3), self.gap4)

    @unittest.expectedFailure
    def test_gap3_with_nas_gone_open_also_with_proposals(self):
        self.overlap((1, 2, 3), self.gap3_nas)

    @unittest.expectedFailure
    def test_gap5_node_of_waiting_main_cut_off(self):
        self.overlap((), self.gap5)

    @unittest.expectedFailure
    def test_gap3_with_hung_main_open_also_with_proposals(self):
        self.overlap((1, 2, 3), self.gap3_hung)

    @unittest.expectedFailure
    def test_gap3_with_isolated_main_open_also_with_proposals(self):
        self.overlap((1, 2, 3), self.gap3_node)

    def test_gap4_overlap_is_one_tick(self):
        w = World().run(300)
        self.gap4(w)
        self.assertEqual(len(w.overlap), 1, "slim yields at the first tick after waking")

    def test_proposals_close_gap_1_2_3_5(self):
        for n, story in enumerate((self.gap1, self.gap2, self.gap3, self.gap3b, self.gap5)):
            with self.subTest(n):
                self.overlap((1, 2, 3), story)


class RandomSequences(unittest.TestCase):
    def test_same_tick_race_found_by_search(self):
        # Seed 20261333: main and slim decided in one tick until main marked its start first.
        w, _ = play(20261333, {**FAULTS, **GAP_FAULTS}, (1, 2, 3), EXCLUSIVE)
        self.assertEqual(w.overlap, [])

    def check(self, faults, proposals, exclusive=()):
        bad, starts = [], 0
        for seed in SEEDS:
            w, log = play(seed, faults, proposals, exclusive)
            starts += w.count(Action.START_SLIM)
            if w.overlap:
                bad.append((seed, w.overlap[0], log[-12:]))
        self.assertGreater(starts, len(SEEDS) // 4, "the sequences must really reach a takeover")
        self.assertEqual(bad[:3], [], f"{len(bad)} of {len(SEEDS)} seeds have both active")

    def test_design_without_the_gap_faults(self):
        self.check(FAULTS, ())

    @unittest.expectedFailure
    def test_design_with_every_fault(self):
        self.check({**FAULTS, **GAP_FAULTS}, ())

    def test_proposals_with_every_fault(self):
        # Double faults that stay open are pinned above and kept apart here.
        self.check({**FAULTS, **GAP_FAULTS}, (1, 2, 3), exclusive=EXCLUSIVE)


if __name__ == "__main__":
    unittest.main()
