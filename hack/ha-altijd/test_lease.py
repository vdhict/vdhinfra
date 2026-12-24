#!/usr/bin/env python3
"""The lock alone, one rule at a time (no simulator)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lease import FREE, MAIN, SLIM, Lease, LeaseRules, MainGuard, Record, Store, StoreError  # noqa: E402


class Mem(Store):
    def __init__(self, rec=Record(FREE, 7, 0, 90)):
        self.rec, self.up, self.lost_reply = rec, True, False

    def read(self):
        if not self.up:
            raise StoreError
        return self.rec

    def swap(self, old, new):
        if self.read() != old:
            return False
        self.rec = new
        if self.lost_reply:
            raise StoreError
        return True


NO, YES = (lambda: False), (lambda: True)


class LeaseTest(unittest.TestCase):
    def test_one_owner_and_the_fence_goes_up(self):
        s, main, slim = Mem(), Lease(MAIN), Lease(SLIM)
        self.assertTrue(main.acquire(0, s))
        self.assertFalse(slim.acquire(0, s))
        self.assertEqual((s.rec.owner, s.rec.fence), (MAIN, 8))
        self.assertTrue(main.release(1, s))
        self.assertTrue(slim.acquire(1, s))
        self.assertEqual((s.rec.owner, s.rec.fence), (SLIM, 9))

    def test_take_only_after_lifetime_plus_margin_without_a_renewal(self):
        s, main, slim = Mem(), Lease(MAIN), Lease(SLIM)
        main.acquire(0, s)
        slim.observe(1000, s)          # another clock, no common zero
        main.renew(40, s)
        slim.observe(1040, s)          # change seen: the waiting time starts again
        self.assertFalse(slim.acquire(1159, s))
        self.assertTrue(slim.acquire(1160, s))

    def test_every_main_activation_waits_out_the_promise_ttl(self):
        r = LeaseRules()
        w = r.takeover_wait_s()
        self.assertEqual(w, r.stop_after_s + 40)
        other = Mem(Record("main/a", 3, 5, 90))
        m = Lease("main/b")
        m.observe(0, other)
        t = r.wait_s()
        self.assertTrue(m.acquire(t, other))
        self.assertFalse(m.valid(t), "holds the record but is not active yet")
        self.assertFalse(m.valid(t + w - 1))
        self.assertTrue(m.acquire(t + w - 1, other), "own record: keeps the wait, no new one")
        self.assertFalse(m.valid(t + w - 1))
        self.assertTrue(m.acquire(t + w, other))
        self.assertTrue(m.valid(t + w))
        for rec in (None, Record(FREE, 4, 0, 90), Record("slim", 4, 0, 90)):
            s = Mem(rec)
            x = Lease("main/c")
            x.observe(0, s)
            self.assertTrue(x.acquire(r.wait_s(), s))
            self.assertFalse(x.valid(r.wait_s()), f"waits also after {rec}")
            self.assertFalse(x.valid(r.wait_s() + w - 1))
            self.assertTrue(x.acquire(r.wait_s() + w, s))   # own record: the wait stands
            self.assertTrue(x.valid(r.wait_s() + w))
        own = Mem(Record("main/d", 1, 0, 90))
        d = Lease("main/d", fence=1)
        self.assertTrue(d.acquire(0, own))
        self.assertTrue(d.valid(0), "own record: no extra wait")

    def test_holder_stops_long_before_that(self):
        s, main = Mem(Record(MAIN, 1, 0, 90)), Lease(MAIN, fence=1)   # own record: no takeover wait
        main.acquire(0, s)
        s.up = False
        self.assertFalse(main.renew(10, s))
        self.assertTrue(main.valid(44))
        self.assertFalse(main.valid(45))
        s.up = True
        self.assertFalse(main.renew(46, s), "a lease that ended is not renewed")

    def test_clock_backwards_is_not_valid_and_restarts_the_wait(self):
        s, main, slim = Mem(), Lease(MAIN), Lease(SLIM)
        main.acquire(100, s)
        self.assertFalse(main.valid(99))
        slim.observe(500, s)
        slim.observe(100, s)
        self.assertFalse(slim.acquire(219, s))
        self.assertTrue(slim.acquire(220, s))

    def test_taken_lock_ends_the_old_holder_at_its_next_look(self):
        s, main, slim = Mem(), Lease(MAIN), Lease(SLIM)
        slim.acquire(0, s)             # slim freezes here, and its clock stands still
        main.observe(0, s)
        self.assertTrue(main.acquire(120, s))
        self.assertTrue(slim.valid(1), "it cannot know yet")
        self.assertFalse(slim.renew(1, s))
        self.assertFalse(slim.valid(1))
        self.assertEqual(s.rec.owner, MAIN)
        self.assertFalse(slim.release(1, s), "and it cannot give away the lock of the other")

    def test_a_second_instance_of_the_same_role_waits_like_anyone_else(self):
        s, old, new = Mem(), Lease(MAIN + "/a"), Lease(MAIN + "/b")
        old.acquire(0, s)
        self.assertFalse(new.acquire(0, s), "the role is not the owner, the instance is")
        self.assertTrue(old.renew(10, s))
        self.assertFalse(new.acquire(100, s), "renewals keep it taken")

    def test_my_own_old_record_is_not_free_after_a_drop(self):
        s, main = Mem(), Lease(MAIN)
        main.acquire(0, s)
        main.drop()
        self.assertFalse(main.acquire(1, s), "a restarted holder waits out its own old lease")
        self.assertTrue(main.acquire(1 + main.rules.wait_s(), s))

    def test_write_without_an_answer_is_no_renewal_but_heals(self):
        s, main = Mem(), Lease(MAIN)
        main.acquire(0, s)
        s.lost_reply = True
        self.assertFalse(main.renew(40, s))
        self.assertFalse(main.valid(45))
        s.lost_reply = False
        self.assertTrue(main.acquire(46, s))

    def test_missing_record_is_not_free(self):
        s, slim = Mem(None), Lease(SLIM)
        self.assertFalse(slim.acquire(0, s))
        self.assertFalse(slim.acquire(119, s))
        self.assertTrue(slim.acquire(120, s))

    def test_longer_lifetime_in_the_record_wins(self):
        s, slim = Mem(Record(MAIN, 3, 5, 300)), Lease(SLIM)
        self.assertFalse(slim.acquire(0, s))
        self.assertFalse(slim.acquire(329, s))
        self.assertTrue(slim.acquire(330, s))

    def test_rules_that_would_overlap_are_refused(self):
        for bad in ({"stop_after_s": 70}, {"kill_s": 40}, {"max_drift": 0.2}, {"margin_s": 0},
                    {"ttl_s": 60}, {"max_drift": -1}):
            with self.subTest(bad), self.assertRaises(ValueError):
                LeaseRules(**bad)


class MainGuardTest(unittest.TestCase):
    def test_nas_gone_runs_on_a_promise_only(self):
        for ask, runs in ((YES, True), (NO, False)):
            s, g = Mem(), MainGuard()
            self.assertFalse(g.start(0, s, NO), "a fresh start waits out the promise TTL")
            self.assertTrue(g.start(85, s, NO))
            s.up = False
            got = [g.keep(t, s, ask) for t in range(95, 155, 10)]
            self.assertEqual(got[-1], runs)
            self.assertTrue(all(got[:3]), "a short NAS outage changes nothing")

    def test_nas_back_from_promise_to_lease_without_a_stop(self):
        s, g = Mem(Record(MAIN, 1, 0, 90)), MainGuard(lease=Lease(MAIN, fence=1))
        s.up = False
        self.assertTrue(g.start(0, s, YES))
        s.up = True
        self.assertTrue(g.keep(10, s, NO))
        self.assertTrue(g.lease.valid(54))

    def test_nothing_reachable_no_start(self):
        s, g = Mem(), MainGuard()
        s.up = False
        self.assertFalse(g.start(0, s, NO))

    def test_two_main_instances_never_switch_together(self):
        """Argus B1: a second main pod (one that comes back on a half cut node) must not
        take the lock from the first, and the loser must not live on a promise."""
        s, a, b = Mem(), MainGuard(instance="a"), MainGuard(instance="b")
        self.assertFalse(a.start(0, s, YES), "a fresh start waits out the promise TTL")
        both = 0
        for t in range(10, 600, 10):
            ra = a.keep(t, s, YES) if a.may_run(t) else a.start(t, s, YES)
            rb = b.keep(t, s, YES) if b.may_run(t) else b.start(t, s, YES)
            both += ra and rb
        self.assertEqual(both, 0)

    def test_a_lost_fence_never_asks_for_a_promise(self):
        s, a, b = Mem(), MainGuard(instance="a"), MainGuard(instance="b")
        a.start(0, s, NO)
        s.rec = Record(MAIN + "/b", s.rec.fence + 1, 0, 90)   # somebody else holds it now
        asked = []
        self.assertFalse(a.keep(10, s, lambda: asked.append(1) or True))
        self.assertEqual(asked, [], "the NAS answered: no promise route")

    def test_a_valid_lease_ends_the_promise_and_a_taken_lock_stops_without_asking(self):
        s, g = Mem(Record(MAIN, 1, 0, 90)), MainGuard(lease=Lease(MAIN, fence=1))
        s.up = False
        self.assertTrue(g.start(0, s, YES))
        s.up = True
        self.assertTrue(g.keep(10, s, YES))
        self.assertTrue(g.keep(15, s, YES))
        self.assertTrue(g.lease.valid(15))
        self.assertIsNone(g._promised, "a valid lease ends the promise")
        s.rec = Record(MAIN + "/b", 9, 0, 90)
        asked = []
        self.assertFalse(g.keep(20, s, lambda: asked.append(1) or True))
        self.assertEqual(asked, [])
        self.assertFalse(g.may_run(21))

    def test_stopped_releases(self):
        s, g = Mem(), MainGuard()
        g.start(0, s, NO)
        g.stopped(5, s)
        self.assertFalse(g.may_run(5))
        self.assertEqual(s.rec.owner, FREE)

    def test_unconfirmed_release_keeps_the_own_record(self):
        s, g, other = Mem(), MainGuard(instance="a"), MainGuard(instance="b")
        g.start(0, s, NO)
        s.up = False
        g.stopped(5, s)                      # the NAS did not answer the release
        self.assertFalse(g.may_run(5))
        s.up = True
        self.assertFalse(g.start(10, s, NO), "own record again, the takeover wait of the first start stands")
        self.assertEqual(s.rec.owner, MAIN + "/a", "same instance, same fence: its own record")
        self.assertTrue(g.start(95, s, NO))
        self.assertFalse(other.start(10, s, NO), "another instance still waits")


class Reporting(unittest.TestCase):
    def test_a_report_that_raises_never_stops_main(self):
        def boom():
            raise OSError("no route")
        store, g = Mem(), MainGuard(instance="a")
        g.start(0, store, lambda: False, boom)
        now = g.rules.takeover_wait_s() + 1
        for t in range(10, int(now) + 30, 10):
            g.start(t, store, lambda: False, boom)
        self.assertTrue(g.keep(now + 40, store, lambda: False, boom))

    def test_own_promise_needs_no_wait_after_a_lapse(self):
        """Main lives on its promise while the NAS is gone. When it takes its record back the watcher may say
        a promise is out: it is this one, so no takeover wait."""
        store, g = Mem(), MainGuard(instance="a")
        for t in range(0, 130, 10):
            g.start(t, store, NO)
        self.assertTrue(g.may_run(120))
        store.up = False
        for t in range(130, 230, 10):
            self.assertTrue(g.keep(t, store, YES), t)
        self.assertFalse(g.lease.held(230))
        store.up = True
        self.assertTrue(g.keep(230, store, YES, YES))
        self.assertTrue(g.lease.valid(230))


if __name__ == "__main__":
    unittest.main()
