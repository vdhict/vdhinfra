"""Offline tests for forge-t1-readback.py (wq-168): drift detection and rc mapping with a fake forge."""
import importlib.util, json, os, sys, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("t1rb", os.path.join(HERE, "forge-t1-readback.py"))
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)

R = {"repo": "vdhict/x", "kind": "branch", "rule": "**", "can_push": "true", "whitelist": "true", "deploy_keys": "false",
     "admins": "true", "merge_whitelist": "false", "push_users": ["admforgejo", "sheijden"], "push_teams": [], "merge_users": []}


class Fake:
    def __init__(self, rules): self.rules = rules


class DiffTests(unittest.TestCase):
    def test_identical(self):
        self.assertEqual(m.diff([R], [dict(R)]), [])

    def test_added_removed_changed(self):
        wider = dict(R, push_users=["admforgejo", "mypka-bot", "sheijden"])
        self.assertEqual(len(m.diff([R], [wider])), 1)
        self.assertIn("CHANGED", m.diff([R], [wider])[0])
        self.assertIn("push_users", m.diff([R], [wider])[0])
        self.assertTrue(m.diff([R], [])[0].startswith("REMOVED"))
        self.assertTrue(m.diff([], [R])[0].startswith("ADDED"))
        tagged = dict(R, kind="tag", rule="*")
        self.assertTrue(m.diff([R], [R, tagged])[0].startswith("ADDED"))

    def test_deploy_key_flag_flip_is_drift(self):
        self.assertTrue(m.diff([R], [dict(R, deploy_keys="true")]))


class RcTests(unittest.TestCase):
    def run_main(self, base, live, t3=(1, 1), unreadable=False):
        with tempfile.TemporaryDirectory() as d:
            b = os.path.join(d, "b.json"); json.dump(base, open(b, "w")); hb = os.path.join(d, "hb")
            def fetch(_):
                if unreadable: raise RuntimeError("down")
                return live
            m.fetch = fetch; m.t3_state = lambda _f: ("2026-12-20T00:00:00Z", t3[1])
            sys.modules["forge_admin_token"] = type(sys)("forge_admin_token")
            rc = m.main(["--baseline", b, "--heartbeat", hb])
            return rc, os.path.exists(hb)

    def test_clean_writes_heartbeat(self):
        self.assertEqual(self.run_main([R], [R]), (0, True))

    def test_drift_rc1_no_heartbeat(self):
        self.assertEqual(self.run_main([R], []), (1, False))

    def test_unreadable_rc2(self):
        self.assertEqual(self.run_main([R], [R], unreadable=True), (2, False))

    def test_t3_due_rc3(self):
        self.assertEqual(self.run_main([R], [R], t3=(1, 0)), (3, False))


if __name__ == "__main__":
    unittest.main()
