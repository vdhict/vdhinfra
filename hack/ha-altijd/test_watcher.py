#!/usr/bin/env python3
"""Unit tests of the decision rules, one rule at a time (no simulator)."""
import os
import sys
import unittest
from dataclasses import replace
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from watcher import (NODES, Action, Answer, P, Probes, State, Watcher,  # noqa: E402
                     main_start_decision, proof_main_off)

NIGHT, FOUR = datetime(2027, 1, 10, 1, 0), datetime(2027, 1, 10, 4, 0)
OK = Probes(main_port=P.UP, main_heartbeat=P.UP, router=P.UP, hue=P.UP, nas=P.UP, maintenance=P.DOWN,
            cluster_api=P.UP, main_scaled_0=P.DOWN, nodes=(P.UP,) * NODES, ceph=P.UP, slim=P.DOWN)
DEAD = replace(OK, main_port=P.DOWN, main_heartbeat=P.UNKNOWN)
OFF = replace(DEAD, main_scaled_0=P.UP)
GONE = replace(DEAD, cluster_api=P.DOWN, main_scaled_0=P.UNKNOWN, ceph=P.UNKNOWN, nodes=(P.DOWN,) * NODES)


def acts(out):
    return [a for a, _ in out if a is not Action.NOTIFY]


def active():
    w = Watcher()
    w.tick(0, NIGHT, OFF)
    assert acts(w.tick(180, NIGHT, OFF)) == [Action.START_SLIM]
    return w


class Proof(unittest.TestCase):
    def test_table(self):
        for name, p, want in (
                ("nothing measured", Probes(), False), ("healthy", OK, False),
                ("api: on 0 and port closed", OFF, True), ("api: not on 0", DEAD, False),
                ("api: on 0, port open", replace(OFF, main_port=P.UP), False),
                ("api: on 0, port unknown", replace(OFF, main_port=P.UNKNOWN), False),
                ("api unknown, nodes silent", replace(GONE, cluster_api=P.UNKNOWN), False),
                ("all silent", GONE, True),
                ("one node answers", replace(GONE, nodes=(P.UP,) + (P.DOWN,) * 5), False),
                ("one node unknown", replace(GONE, nodes=(P.UNKNOWN,) + (P.DOWN,) * 5), False),
                ("only five nodes", replace(GONE, nodes=(P.DOWN,) * 5), False)):
            with self.subTest(name):
                self.assertIs(proof_main_off(p), want)


class Takeover(unittest.TestCase):
    def test_three_minutes_then_scale_then_start(self):
        w = Watcher()
        self.assertEqual(w.tick(0, NIGHT, DEAD), [])
        self.assertEqual(w.tick(179, NIGHT, DEAD), [])
        self.assertEqual(acts(w.tick(180, NIGHT, DEAD)), [Action.SCALE_MAIN_0])
        self.assertIs(w.answer_main_start(), Answer.WAIT)
        self.assertEqual(acts(w.tick(190, NIGHT, OFF)), [Action.START_SLIM])

    def test_an_unknown_in_between_restarts_the_timer(self):
        w = Watcher()
        w.tick(0, NIGHT, DEAD)
        w.tick(100, NIGHT, replace(DEAD, main_port=P.UNKNOWN))
        w.tick(110, NIGHT, DEAD)
        self.assertEqual(w.tick(200, NIGHT, DEAD), [])

    def test_blocked_is_told_once(self):
        w, n = Watcher(), 0
        for t in range(0, 3600, 10):
            n += len(w.tick(t, NIGHT, replace(DEAD, maintenance=P.UP)))
        self.assertEqual(n, 1)

    def test_team_takeover_still_needs_proof(self):
        w = Watcher()
        self.assertEqual(acts(w.tick(0, NIGHT, OK, takeover=True)), [Action.SCALE_MAIN_0])
        self.assertEqual(acts(w.tick(10, NIGHT, OFF)), [Action.START_SLIM])

    def test_main_recovers_during_claim_goes_back_to_1(self):
        w = Watcher()
        w.tick(0, NIGHT, DEAD)
        w.tick(180, NIGHT, DEAD)
        self.assertEqual(acts(w.tick(190, NIGHT, OK)), [Action.SCALE_MAIN_1])
        self.assertIs(w.state, State.STANDBY)


class Active(unittest.TestCase):
    RUN = replace(OFF, slim=P.UP)

    def test_network_loss(self):
        for bad in ({"router": P.DOWN}, {"router": P.UNKNOWN}, {"hue": P.DOWN, "nas": P.DOWN}):
            with self.subTest(bad):
                w = active()
                w.tick(190, NIGHT, replace(self.RUN, **bad))
                self.assertEqual(acts(w.tick(220, NIGHT, replace(self.RUN, **bad))), [Action.STOP_SLIM])

    def test_yields_when_main_answers(self):
        self.assertEqual(acts(active().tick(190, NIGHT, replace(self.RUN, main_port=P.UP))),
                         [Action.STOP_SLIM])

    def test_return_waits_for_measured_stop(self):
        w = active()
        self.assertEqual(acts(w.tick(190, FOUR, self.RUN)), [Action.STOP_SLIM])
        self.assertEqual(acts(w.tick(200, FOUR, replace(self.RUN, slim=P.UNKNOWN))), [Action.STOP_SLIM])
        self.assertIs(w.answer_main_start(), Answer.WAIT)
        self.assertEqual(acts(w.tick(210, FOUR, OFF)), [Action.SCALE_MAIN_1])
        self.assertIs(w.answer_main_start(), Answer.GO)

    def test_no_return_when_cluster_unhealthy_or_other_hour(self):
        for local, bad in ((NIGHT, {}), (FOUR.replace(hour=5), {}), (FOUR, {"ceph": P.UNKNOWN}),
                           (FOUR, {"nodes": (P.DOWN,) + (P.UP,) * 5})):
            with self.subTest(bad):
                self.assertEqual(active().tick(190, local, replace(self.RUN, **bad)), [])

    def test_attempt_survives_a_restart(self):
        w = active()
        w.tick(190, FOUR, self.RUN)
        w = Watcher.restore(w.snapshot())
        self.assertIs(w.answer_main_start(), Answer.WAIT, "slim not measured yet")
        w.tick(200, FOUR, OFF)
        w.tick(380, FOUR, OFF)
        self.assertIs(w.state, State.ACTIVE)
        self.assertEqual(w.tick(390, FOUR, self.RUN), [])

    def test_team_return(self):
        self.assertEqual(acts(active().tick(190, NIGHT, self.RUN, give_back=True)), [Action.STOP_SLIM])


class MainGuard(unittest.TestCase):
    def test_as_designed(self):
        self.assertTrue(main_start_decision(Answer.GO))
        self.assertFalse(main_start_decision(Answer.WAIT, 9999))
        self.assertTrue(main_start_decision(Answer.SILENT))

    def test_proposals(self):
        s = Answer.SILENT
        self.assertFalse(main_start_decision(s, 80, silence_s=90))
        self.assertTrue(main_start_decision(s, 90, silence_s=90))
        self.assertFalse(main_start_decision(s, 90, silence_s=90, sees_router=P.DOWN))
        self.assertFalse(main_start_decision(s, 90, P.UP, 90))

    def test_restarted_watcher_stops_a_running_slim(self):
        self.assertEqual(acts(Watcher().tick(0, NIGHT, replace(OK, slim=P.UP))), [Action.STOP_SLIM])


if __name__ == "__main__":
    unittest.main()
