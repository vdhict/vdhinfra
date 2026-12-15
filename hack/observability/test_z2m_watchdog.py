#!/usr/bin/env python3
"""Unit tests for the pure decide() of cluster-health/scripts/z2m_watchdog.py
(wq-393, chg-2026-12-15-006). No cluster, no network.

    python3 -I hack/observability/test_z2m_watchdog.py
"""
import importlib.util
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / \
    "kubernetes/main/apps/observability/cluster-health/app/scripts/z2m_watchdog.py"
spec = importlib.util.spec_from_file_location("z2m_watchdog", SRC)
w = importlib.util.module_from_spec(spec)
spec.loader.exec_module(w)

NOW = datetime(2026, 12, 10, 4, 55, tzinfo=timezone.utc)
SILENT = {"device_now": 0.0, "device_prev": 0.0, "health": 2.0, "tcp": 1.0, "ready": 1}
HEALTHY = {"device_now": 250.0, "device_prev": 260.0, "health": 2.0, "tcp": 1.0, "ready": 1}
EMPTY = {"restarts": [], "pending": None, "streak": 0}


def st(restarts=(), pending=None, streak=0):
    return {"restarts": [NOW - timedelta(minutes=m) for m in restarts],
            "pending": (NOW - timedelta(minutes=pending)) if pending is not None else None,
            "streak": streak}


class Decide(unittest.TestCase):
    def d(self, obs, state=EMPTY, mode="aan"):
        return w.decide(dict(obs), state, NOW, mode)

    def test_healthy_no_action(self):
        r = self.d(HEALTHY)
        self.assertEqual((r["event"], r["restart"]), ("healthy", False))

    def test_silent_tcp_up_restarts(self):
        r = self.d(SILENT)
        self.assertEqual((r["event"], r["restart"]), ("restart", True))
        self.assertEqual(r["state"]["pending"], NOW)
        self.assertEqual(len(r["state"]["restarts"]), 1)

    def test_only_now_window_silent_is_not_enough(self):        # mirrors for: 5m
        r = self.d({**SILENT, "device_prev": 40.0})
        self.assertFalse(r["restart"])

    def test_availability_burst_below_threshold_still_silent(self):
        r = self.d({**SILENT, "device_now": 16.0, "device_prev": 19.0})
        self.assertTrue(r["restart"])

    def test_tcp_down_never_restarts(self):
        r = self.d({**SILENT, "tcp": 0.0})
        self.assertEqual((r["event"], r["restart"]), ("skip", False))
        self.assertIn("SLZB", r["why"])

    def test_no_health_line_never_restarts(self):            # Z2M or promtail dead
        r = self.d({**SILENT, "health": 0.0})
        self.assertEqual((r["event"], r["restart"]), ("skip", False))

    def test_no_ready_replica_never_restarts(self):
        r = self.d({**SILENT, "ready": 0})
        self.assertFalse(r["restart"])

    def test_query_failures_never_restart(self):
        for k in ("device_now", "device_prev", "health", "tcp"):
            r = self.d({**SILENT, k: None})
            self.assertFalse(r["restart"], k)

    def test_rate_limit_two_per_24h(self):
        r = self.d(SILENT, st(restarts=(60, 600)))
        self.assertEqual((r["event"], r["restart"]), ("rate_limited", False))

    def test_restart_older_than_24h_does_not_count(self):
        r = self.d(SILENT, st(restarts=(60, 24 * 60 + 1)))
        self.assertTrue(r["restart"])
        self.assertEqual(len(r["state"]["restarts"]), 2)

    def test_wait_for_verdict(self):
        r = self.d(SILENT, st(restarts=(10,), pending=10))
        self.assertEqual((r["event"], r["restart"]), ("wait_verify", False))

    def test_verdict_ok_clears_streak(self):
        r = self.d(HEALTHY, st(restarts=(25,), pending=25, streak=1))
        self.assertEqual(r["event"], "restart_ok")
        self.assertEqual((r["state"]["pending"], r["state"]["streak"]), (None, 0))

    def test_first_failure_then_second_restart(self):
        r = self.d(SILENT, st(restarts=(25,), pending=25))
        self.assertEqual((r["event"], r["restart"], r["state"]["streak"]), ("restart_failed", True, 1))

    def test_second_failure_escalates_and_holds(self):
        r = self.d(SILENT, st(restarts=(25, 50), pending=25, streak=1))
        self.assertEqual((r["event"], r["restart"], r["state"]["streak"]), ("restart_failed", False, 2))
        self.assertIn("rate_limited", r["why"])

    def test_healthy_run_breaks_streak(self):
        r = self.d(HEALTHY, st(streak=1))
        self.assertEqual(r["state"]["streak"], 0)

    def test_report_only_modes(self):
        for mode in ("alleen-melden",):
            r = self.d(SILENT, mode=mode)
            self.assertEqual((r["event"], r["restart"]), ("restart_dry", False))
        r = self.d(SILENT, mode="uit")
        self.assertEqual((r["event"], r["restart"]), ("off", False))

    def test_logql_filters_exclude_availability(self):
        import re
        rx = re.compile(r"topic .zigbee2mqtt/0x[0-9a-f]+', payload")
        self.assertTrue(rx.search("MQTT publish: topic 'zigbee2mqtt/0xa4c138000000beef', payload '{\"x\":1}'"))
        self.assertFalse(rx.search("MQTT publish: topic 'zigbee2mqtt/0xa4c138000000beef/availability', "
                                   "payload '{\"state\":\"offline\"}'"))
        self.assertFalse(rx.search("MQTT publish: topic 'zigbee2mqtt/bridge/health', payload '{}'"))


if __name__ == "__main__":
    sys.exit(0 if unittest.main(exit=False, verbosity=1).result.wasSuccessful() else 1)
