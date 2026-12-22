#!/usr/bin/env python3
"""alarm-judge.py must call every way in which the mirror alarm can be wrong a FAIL, not only the good run a PASS."""
import copy
import importlib.util
import pathlib
import unittest

PATH = pathlib.Path(__file__).parents[1] / "minio-silo/alarm-judge.py"
spec = importlib.util.spec_from_file_location("alarm_judge", PATH)
aj = importlib.util.module_from_spec(spec)
spec.loader.exec_module(aj)

TIMES = {"healthy": [1000, 1600], "restart": [1610, 1670], "after_restart": [1680, 1860], "stall": [1870, 2410],
         "after_stall": [2420, 2660], "no_metric": [2660, 3140], "end": [3140, 3380]}


def fire(name, start, end, bucket=None, state="firing"):
    metric = {"alertname": name, "alertstate": state, **({"bucket": bucket} if bucket else {})}
    return metric, list(range(start, end, 30))


def active(name, receiver="null", namespace="minio-canary"):
    return {"labels": {"alertname": name, "namespace": namespace}, "receivers": [{"name": receiver}]}


GOOD = [fire(aj.LAG, 2230, 2470, "cnpg"), fire(aj.LAG, 2110, 2230, "cnpg", "pending"), fire(aj.NONE, 2990, 3170)]
MARKERS = [({"bucket": b}, list(range(1000, 2660, 30))) for b in ("cnpg", "forge")]
SEEN = [[active(aj.LAG)], [active(aj.NONE), active("Other", "cards")]]


class Judge(unittest.TestCase):
    def judge(self, alerts=GOOD, markers=MARKERS, seen=SEEN):
        return aj.judge(TIMES, copy.deepcopy(alerts), markers, seen)[0]

    def test_good_run(self):
        self.assertEqual(self.judge(), [])

    def test_stall_without_alarm(self):
        self.assertTrue(self.judge(alerts=GOOD[1:]))

    def test_no_metric_without_alarm(self):
        self.assertTrue(self.judge(alerts=GOOD[:2]))

    def test_alarm_in_healthy_or_restart_phase(self):
        for start in (1300, 1650, 1800):
            self.assertTrue(self.judge(alerts=GOOD + [fire(aj.LAG, start, start + 60, "cnpg")]))

    def test_alarm_never_clears(self):
        self.assertTrue(self.judge(alerts=GOOD + [fire(aj.LAG, 2470, 3380, "cnpg")]))
        self.assertTrue(self.judge(alerts=GOOD + [fire(aj.NONE, 3170, 3380)]))

    def test_wrong_bucket(self):
        self.assertTrue(self.judge(alerts=GOOD + [fire(aj.LAG, 2230, 2470, "forge")]))

    def test_metric_never_reached_prometheus(self):
        self.assertTrue(self.judge(markers=MARKERS[:1]))

    def test_someone_was_told(self):
        self.assertTrue(self.judge(seen=SEEN + [[active(aj.LAG, "cards")]]))

    def test_route_not_seen(self):
        self.assertTrue(self.judge(seen=SEEN[:1]))
        self.assertTrue(self.judge(seen=[[active(aj.LAG, namespace="storage")], SEEN[1]]))

    def test_failed_or_missing_result(self):
        for message in ("MIRROR=FAIL x\ntimes={}\n", ""):
            pods = {"items": [{"status": {"containerStatuses": [
                {"name": "driver", "state": {"terminated": {"message": message}}}]}}]}
            with self.assertRaises(SystemExit):
                aj.phases(pods)


if __name__ == "__main__":
    unittest.main()
