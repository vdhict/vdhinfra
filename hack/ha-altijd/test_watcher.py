#!/usr/bin/env python3
"""Unit tests of the decision rules, one rule at a time (no simulator)."""
import os
import sys
import unittest
from dataclasses import replace
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lease import Record
from watcher import (MAIN_BOOT_S, NODES, Action, Answer, P, Probes, Rules, State, Watcher,  # noqa: E402
                     main_may_ask_for_lease, main_starting_probe, proof_main_off)

NIGHT, FOUR = datetime(2027, 1, 10, 1, 0), datetime(2027, 1, 10, 4, 0)
OK = Probes(main_port=P.UP, main_heartbeat=P.UP, router=P.UP, hue=P.UP, nas=P.UP, maintenance=P.DOWN,
            cluster_api=P.UP, main_scaled_0=P.DOWN, nodes=(P.UP,) * NODES, ceph=P.UP, slim=P.DOWN, lease=P.DOWN)
DEAD = replace(OK, main_port=P.DOWN, main_heartbeat=P.UNKNOWN)
OFF = replace(DEAD, main_scaled_0=P.UP, lease=P.UP)
GONE = replace(DEAD, cluster_api=P.DOWN, main_scaled_0=P.UNKNOWN, ceph=P.UNKNOWN, nodes=(P.DOWN,) * NODES)


def acts(out):
    quiet = (Action.NOTIFY, Action.CLAIM_ADDRESS, Action.DROP_ADDRESS, Action.RELEASE_LEASE)
    return [a for a, _ in out if a not in quiet]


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


class LeaseRules(unittest.TestCase):
    """What the watcher does with the lease; the lease itself is in test_lease.py."""

    def test_proof_is_not_enough_without_the_lease(self):
        for lease in (P.DOWN, P.UNKNOWN):
            w = Watcher()
            w.tick(0, NIGHT, OFF)
            self.assertEqual(acts(w.tick(180, NIGHT, replace(OFF, lease=lease))), [Action.ACQUIRE_LEASE])
            self.assertEqual(acts(w.tick(190, NIGHT, OFF)), [Action.START_SLIM])

    def test_lease_is_not_enough_without_proof(self):
        w = Watcher()
        w.tick(0, NIGHT, DEAD)
        self.assertEqual(acts(w.tick(180, NIGHT, replace(DEAD, lease=P.UP))), [Action.SCALE_MAIN_0])

    def test_slim_stops_without_a_valid_lease(self):
        for lease in (P.DOWN, P.UNKNOWN):
            self.assertEqual(acts(active().tick(190, NIGHT, replace(OFF, slim=P.UP, lease=lease))),
                             [Action.STOP_SLIM])

    def test_address_comes_after_the_start_and_goes_before_the_stop(self):
        w = Watcher()
        w.tick(0, NIGHT, OFF)
        out = [a for a, _ in w.tick(180, NIGHT, OFF)]
        self.assertEqual(out[:2], [Action.START_SLIM, Action.CLAIM_ADDRESS])
        out = [a for a, _ in w.tick(190, NIGHT, replace(OFF, slim=P.UP, main_port=P.UP))]
        self.assertEqual(out[:2], [Action.DROP_ADDRESS, Action.STOP_SLIM])

    def test_release_only_after_slim_is_measured_off(self):
        w = active()
        for t, slim, want in ((190, P.UP, False), (200, P.UNKNOWN, False), (210, P.DOWN, True)):
            out = [a for a, _ in w.tick(t, FOUR, replace(OFF, slim=slim))]
            self.assertEqual(Action.RELEASE_LEASE in out, want)

    def test_a_promise_goes_to_one_main_instance_at_a_time(self):
        w = Watcher()
        w.tick(0, NIGHT, DEAD)
        self.assertTrue(w.promise_to_main(10, "main/a"))
        self.assertFalse(w.promise_to_main(20, "main/b"), "B1: not to a second instance")
        w.tick(20, NIGHT, replace(DEAD, lease_rec_read=P.UP))   # the NAS answers: a renewal needs a fresh read
        self.assertTrue(w.promise_to_main(20, "main/a"))
        self.assertTrue(w.promise_to_main(20 + w.rules.lease.wait_s(), "main/b"), "after it ran out")
        r = Watcher.restore(w.snapshot())
        r.tick(500, NIGHT, DEAD)
        self.assertFalse(r.promise_to_main(510, "main/b"), "restarted: whom it promised is unknown")

    def test_no_promise_while_another_main_instance_renews_the_lock(self):
        from lease import Record
        rec = lambda beat, owner="main/a": replace(OK, lease_rec_read=P.UP,
                                                    lease_rec=Record(owner, 3, beat, 90))
        w = Watcher()
        w.tick(0, NIGHT, rec(1))
        self.assertFalse(w.promise_to_main(5, "main/b"), "a renews within wait_s")
        self.assertTrue(w.promise_to_main(5, "main/a"), "the holder itself may ask")
        w.tick(10, NIGHT, rec(2))
        self.assertFalse(w.promise_to_main(125, "main/b"))
        self.assertTrue(w.promise_to_main(10 + w.rules.lease.wait_s(), "main/b"), "unchanged for wait_s")
        w.tick(300, NIGHT, rec(3, "slim"))
        self.assertTrue(w.promise_to_main(301, "main/b"), "slim's record is no main")
        w.tick(310, NIGHT, rec(4, "main/a"))
        self.assertFalse(w.promise_to_main(311, "main/b"))
        w.tick(320, NIGHT, replace(OK, lease_rec_read=P.UNKNOWN))
        self.assertFalse(w.promise_to_main(321, "main/b"), "cannot read now: the last read still counts")
        w.tick(310 + w.rules.lease.wait_s(), NIGHT, rec(4, "main/a"))
        self.assertTrue(w.promise_to_main(310 + w.rules.lease.wait_s(), "main/b"), "no change for wait_s")

    def test_renewal_needs_a_fresh_read_while_the_nas_answers(self):
        """Argus 21-12 (1): a renewal with the NAS up but no record read this tick is refused;
        slim holding a valid lease, or unknown, gives no promise either."""
        w = Watcher()
        w.tick(0, NIGHT, DEAD)
        self.assertTrue(w.promise_to_main(10, "main/a"))
        w.tick(20, NIGHT, replace(DEAD, lease_rec_read=P.UNKNOWN))
        self.assertFalse(w.promise_to_main(20, "main/a"), "NAS up, record not read")
        w.tick(30, NIGHT, replace(DEAD, nas=P.DOWN, lease_rec_read=P.UNKNOWN))
        self.assertTrue(w.promise_to_main(30, "main/a"), "NAS gone: AGR-142, the promise goes on")
        for lease in (P.UP, P.UNKNOWN):
            w.tick(40, NIGHT, replace(DEAD, nas=P.DOWN, lease=lease))
            self.assertFalse(w.promise_to_main(40, "main/a"), lease)

    def test_no_promise_right_after_the_watcher_was_blind(self):
        """tsk-2026-12-21-122, seed 1000880: after a blind spell the remembered record is old."""
        from lease import Record
        rec = lambda beat: replace(OK, lease_rec_read=P.UP, lease_rec=Record("main/a", 3, beat, 90))
        w = Watcher()
        w.tick(0, NIGHT, rec(1))
        blind = replace(OK, router=P.DOWN, nas=P.DOWN, lease_rec_read=P.UNKNOWN)
        w.tick(500, NIGHT, blind)
        self.assertFalse(w.promise_to_main(501, "main/b"), "blind: the old record proves nothing")
        w.tick(510, NIGHT, rec(40))
        self.assertFalse(w.promise_to_main(511, "main/b"), "first read after the blindness")
        w.tick(520, NIGHT, rec(40))
        self.assertFalse(w.promise_to_main(521, "main/b"), "the record changed at 510: it renews")
        w.tick(520 + w.rules.lease.wait_s(), NIGHT, rec(40))
        self.assertTrue(w.promise_to_main(521 + w.rules.lease.wait_s(), "main/b"), "unchanged for wait_s")

    def test_nas_down_with_router_up_is_no_blindness(self):
        from lease import Record
        w = Watcher()
        w.tick(0, NIGHT, replace(OK, lease_rec_read=P.UP, lease_rec=Record("main/a", 3, 1, 90)))
        w.tick(500, NIGHT, replace(OK, nas=P.DOWN, lease_rec_read=P.UNKNOWN))
        self.assertTrue(w.promise_to_main(501, "main/b"), "AGR-142: main goes on when only the NAS fails")

    def test_a_promise_to_main_delays_the_takeover(self):
        w = Watcher()
        w.tick(0, NIGHT, DEAD)
        w.tick(170, NIGHT, DEAD)
        self.assertTrue(w.promise_to_main(170))
        self.assertEqual(acts(w.tick(280, NIGHT, OFF)), [])
        self.assertFalse(w.promise_to_main(281), "not while a takeover is running")
        self.assertEqual(acts(w.tick(290, NIGHT, OFF)), [Action.START_SLIM])

    def test_no_promise_before_slim_is_measured_off_or_while_it_has_the_lease(self):
        w = Watcher()
        self.assertFalse(w.promise_to_main(0))
        for p in (replace(OK, slim=P.UNKNOWN), replace(OK, slim=P.UP), replace(OK, lease=P.UP)):
            w.tick(10, NIGHT, p)
            self.assertFalse(w.promise_to_main(10))
        self.assertFalse(active().promise_to_main(181))

    def test_restarted_watcher_honours_forgotten_promises(self):
        w = Watcher.restore(Watcher().snapshot())
        w.tick(0, NIGHT, OFF, takeover=True)
        self.assertEqual(acts(w.tick(110, NIGHT, OFF)), [])
        self.assertEqual(acts(w.tick(120, NIGHT, OFF)), [Action.START_SLIM])


class MainStart(unittest.TestCase):
    def test_wait_is_the_only_no(self):
        self.assertEqual([main_may_ask_for_lease(a) for a in (Answer.GO, Answer.WAIT, Answer.SILENT)],
                         [True, False, True])

    def test_restarted_watcher_stops_a_running_slim(self):
        self.assertEqual(acts(Watcher().tick(0, NIGHT, replace(OK, slim=P.UP))), [Action.STOP_SLIM])


class MainStartingProbe(unittest.TestCase):
    """Argus 21-12 (c): the main_starting window is boot + wait_s + takeover_wait_s, and the age comes
    from the creation time of the pod (the API's creationTimestamp), never from when the watcher first saw it."""

    def window(self):
        r = Rules().lease
        return MAIN_BOOT_S + r.wait_s() + r.takeover_wait_s()

    def test_window_is_boot_plus_lock_wait_plus_takeover_wait(self):
        w = self.window()
        self.assertEqual(w, 60 + 120 + 85)
        self.assertIs(main_starting_probe(1000, 1000 + w - 1, running=True, ready=False), P.UP)
        self.assertIs(main_starting_probe(1000, 1000 + w, running=True, ready=False), P.DOWN)

    def test_age_is_from_the_creation_time_not_from_first_sight(self):
        """A watcher that restarts at pod age 200 s must not start a fresh window: the age is the pod's."""
        self.assertIs(main_starting_probe(0, 200, running=True, ready=False), P.UP)
        self.assertIs(main_starting_probe(0, 300, running=True, ready=False), P.DOWN)

    def test_unknown_without_creation_time_and_down_when_not_waiting(self):
        self.assertIs(main_starting_probe(None, 50, running=True, ready=False), P.UNKNOWN)
        self.assertIs(main_starting_probe(0, 50, running=True, ready=True), P.DOWN)
        self.assertIs(main_starting_probe(0, 50, running=False, ready=False), P.DOWN)


class Reports(unittest.TestCase):
    def watcher(self):
        w = Watcher()
        w._slim = w._leased = P.DOWN
        return w

    def test_no_promise_to_another_instance_after_a_report(self):
        w = self.watcher()
        self.assertFalse(w.hold_report(1000, "main/a"))
        self.assertFalse(w.promise_to_main(1010, "main/b"))
        self.assertTrue(w.promise_to_main(1010, "main/a"))
        self.assertTrue(w.promise_to_main(1000 + w.rules.lease.wait_s() + 200, "main/b"))

    def test_report_says_when_another_holds_a_promise(self):
        w = self.watcher()
        self.assertTrue(w.promise_to_main(1000, "main/b"))
        self.assertTrue(w.hold_report(1010, "main/a"))
        self.assertFalse(w.hold_report(1010, "main/b"))
        self.assertFalse(w.hold_report(1000 + w.rules.lease.wait_s(), "main/a"))

    def test_a_read_release_ends_the_report(self):
        w = self.watcher()
        w.hold_report(1000, "main/a")
        w.tick(1010, datetime(2027, 1, 10), Probes(lease_rec_read=P.UP, lease_rec=Record("", 3, 4, 90, "main/a"),
                                                   slim=P.DOWN, lease=P.DOWN))
        self.assertNotIn("main/a", w._holders)

    def test_after_a_restart_the_unknown_promise_counts(self):
        w = Watcher.restore(Watcher().snapshot())
        w.tick(1000, datetime(2027, 1, 10), Probes(slim=P.DOWN, lease=P.DOWN))
        self.assertTrue(w.hold_report(1010, "main/a"))
        self.assertFalse(w.hold_report(1000 + w.rules.lease.wait_s(), "main/a"))


if __name__ == "__main__":
    unittest.main()
