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


class CoverageTests(unittest.TestCase):
    def test_no_force_push_fields_in_rules(self):
        class F:
            def lit(self, v): return "'%s'" % v
            def sql(self, q):
                if "information_schema" in q: return "4"  # old proxy/column reading would trigger on this
                if "from \"user\"" in q: return "1|sheijden"
                if "protected_branch" in q: return "a/b|main|true|true|false|true|false|[1]|[]|[]"
                return ""
        r = m.fetch(F())[0]
        self.assertFalse([k for k in r if k.startswith("force_push")])

    def test_coverage_lists_uncovered_default_branches(self):
        rules = [dict(R, repo="a/b", rule="main"), dict(R, repo="a/c", rule="**"), dict(R, repo="a/d", rule="runner/**")]
        repos = [("a/b", "main"), ("A/C", "trunk"), ("a/d", "main"), ("a/e", "main")]
        self.assertEqual(m.coverage(rules, repos), ["a/d:main", "a/e:main"])

    def test_star_does_not_cross_slash(self):
        self.assertEqual(m.coverage([dict(R, repo="a/b", rule="*")], [("a/b", "x/y")]), ["a/b:x/y"])


class GlobTests(unittest.TestCase):
    def cov(self, rule, br):
        return m.coverage([dict(R, repo="a/b", rule=rule)], [("a/b", br)])

    def test_question_mark(self):
        self.assertEqual(self.cov("rel?", "rel1"), [])
        self.assertEqual(self.cov("rel?", "rel/"), ["a/b:rel/"])

    def test_double_star_crosses_slash(self):
        self.assertEqual(self.cov("a/**", "a/b/c"), [])

    def test_unsupported_syntax_is_reported(self):
        for rule in ("rel[12]", "{main,dev}", "a\\*"):
            self.assertEqual(self.cov(rule, "main"), sorted(["a/b:main", "a/b:%s (unsupported pattern)" % rule]))

    def test_many_wildcards_linear(self):
        import time
        t = time.time()
        self.assertEqual(self.cov("*a" * 40 + "b", "a" * 2000), ["a/b:" + "a" * 2000])
        self.assertLess(time.time() - t, 2)


class SchemaGuardTests(unittest.TestCase):
    def setUp(self):
        self.real = m.schema_force_columns
        spec.loader.exec_module(m)  # fresh functions: RcTests monkeypatches the module
    def test_force_columns_found(self):
        class F:
            def lit(self, v): return "'%s'" % v
            def sql(self, q): return "enable_force_push\nforce_push_allowlist_user_i_ds\n"
        self.assertEqual(m.schema_force_columns(F()), ["enable_force_push", "force_push_allowlist_user_i_ds"])

    def test_none_is_clean(self):
        class F:
            def lit(self, v): return "'%s'" % v
            def sql(self, q): return ""
        self.assertEqual(m.schema_force_columns(F()), [])


class RcTests(unittest.TestCase):
    cols = []

    def run_main(self, base, live, t3=(1, 1), unreadable=False):
        with tempfile.TemporaryDirectory() as d:
            b = os.path.join(d, "b.json"); json.dump(base, open(b, "w")); hb = os.path.join(d, "hb")
            def fetch(_):
                if unreadable: raise RuntimeError("down")
                return live
            m.fetch = fetch; m.default_branches = lambda _f: [("vdhict/x", "main")]; m.schema_force_columns = lambda _f, c=self.cols: c; m.t3_state = lambda _f: ("2026-12-20T00:00:00Z", t3[1])
            sys.modules["forge_admin_token"] = type(sys)("forge_admin_token")
            rc = m.main(["--baseline", b, "--heartbeat", hb])
            return rc, os.path.exists(hb)

    def test_clean_writes_heartbeat(self):
        self.assertEqual(self.run_main([R], [R]), (0, True))

    def test_schema_force_columns_rc1_no_heartbeat(self):
        self.cols = ["enable_force_push"]
        try:
            self.assertEqual(self.run_main([R], [R]), (1, False))
        finally:
            self.cols = []

    def test_write_baseline_refused_on_force_columns(self):
        with tempfile.TemporaryDirectory() as d:
            b = os.path.join(d, "b.json")
            m.fetch = lambda _f: [R]; m.schema_force_columns = lambda _f: ["enable_force_push"]
            sys.modules["forge_admin_token"] = type(sys)("forge_admin_token")
            self.assertEqual(m.main(["--baseline", b, "--write-baseline"]), 1)
            self.assertFalse(os.path.exists(b))

    def test_drift_rc1_no_heartbeat(self):
        self.assertEqual(self.run_main([R], []), (1, False))

    def test_unreadable_rc2(self):
        self.assertEqual(self.run_main([R], [R], unreadable=True), (2, False))

    def test_uncovered_default_branch_rc1(self):
        m.default_branches = lambda _f: [("vdhict/x", "main")]
        rc, hb = self.run_main([R], [R]); self.assertEqual((rc, hb), (0, True))
        orig = m.coverage; m.coverage = lambda *_: ["vdhict/y:main"]
        try:
            self.assertEqual(self.run_main([R], [R]), (1, False))
        finally:
            m.coverage = orig

    def test_t3_due_rc3(self):
        self.assertEqual(self.run_main([R], [R], t3=(1, 0)), (3, False))


if __name__ == "__main__":
    unittest.main()
