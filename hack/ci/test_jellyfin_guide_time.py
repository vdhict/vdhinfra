#!/usr/bin/env python3
"""jellyfin-bootstrap step h: the guide task runs daily after the list refresh (tsk-2026-10-25-008). Stdlib only."""
import importlib.util
import pathlib
import sys
import unittest

sys.dont_write_bytecode = True
SCRIPT = pathlib.Path(__file__).resolve().parents[2] / "kubernetes/main/apps/jellyfin/jellyfin/bootstrap/bootstrap.py"
spec = importlib.util.spec_from_file_location("jellyfin_bootstrap", SCRIPT)
boot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(boot)
boot.log = lambda *a, **k: None


class GuideTime(unittest.TestCase):
    def test_sets_one_daily_trigger_once(self):
        task = {"Id": "7", "Key": "RefreshGuide", "Triggers": [{"Type": "IntervalTrigger", "IntervalTicks": 1}]}
        writes = []

        def api(method, path, body=None, token=None, **kwargs):
            if method == "GET":
                return 200, [{"Id": "1", "Key": "Other"}, task]
            writes.append(path)
            task["Triggers"] = body
            return 204, None

        boot.api = api
        boot.step_guide_time("t", "05:30")
        boot.step_guide_time("t", "05:30")
        self.assertEqual(writes, ["/ScheduledTasks/7/Triggers"])
        self.assertEqual(task["Triggers"], [{"Type": "DailyTrigger", "TimeOfDayTicks": 198000000000}])


if __name__ == "__main__":
    unittest.main()
