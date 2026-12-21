#!/usr/bin/env python3
"""Tests for dns-snapshot.py. Run: python3 hack/ops/test_dns_snapshot.py"""
import importlib.util
import os
import stat
import subprocess
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("ds", os.path.join(os.path.dirname(__file__), "dns-snapshot.py"))
ds = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ds)

ROUTES = [{"spec": {"hostnames": ["a.example.test", "b.example.test"], "parentRefs": [{"name": "envoy-external"}]}},
          {"spec": {"hostnames": ["c.example.test"], "parentRefs": [{"name": "envoy-internal"}]}}]
EPS = [{"spec": {"endpoints": [{"dnsName": "d.example.test"}]}}]
SVCS = [{"metadata": {"annotations": {"external-dns.alpha.kubernetes.io/hostname": "e.example.test,F.example.test."}}},
        {"metadata": {"annotations": {"other": "x"}}}]


def rec(i, p=None, public=False):
    return {"internal": i, "public_answer": p, "public": public, "sources": []}


def snap(**over):
    base = {"a": rec(["A 192.0.2.1"], ["A 198.51.100.2"], True), "b": rec(["A 192.0.2.2"])}
    base.update(over)
    return {"names": base}


def fake(out, rc=0):
    return lambda *a, **k: subprocess.CompletedProcess(a, rc, stdout=out, stderr="")


class T(unittest.TestCase):
    def test_collect(self):
        n = ds.collect_names(ROUTES, EPS, SVCS)
        self.assertEqual(sorted(n), ["a.example.test", "b.example.test", "c.example.test", "d.example.test",
                                     "e.example.test", "f.example.test"])
        self.assertTrue(n["a.example.test"]["public"])
        self.assertFalse(n["c.example.test"]["public"])
        self.assertTrue(n["d.example.test"]["public"])

    def test_parse_dig(self):
        t = ";; ->>HEADER<<- opcode: QUERY, status: NOERROR, id: 1\nx.test. 60 IN A 10.0.0.1\nx.test. 60 IN CNAME y.test.\n"
        self.assertEqual(ds.parse_dig(t), ("NOERROR", ["A 10.0.0.1", "CNAME y.test"]))

    def test_servfail_and_timeout_not_measured(self):
        self.assertEqual(ds.query("x", "r", fake(";; status: SERVFAIL\n")), ds.NOT_MEASURED)
        self.assertEqual(ds.query("x", "r", fake("", 9)), ds.NOT_MEASURED)

        def boom(*a, **k):
            raise subprocess.TimeoutExpired("dig", 1)
        self.assertEqual(ds.query("x", "r", boom), ds.NOT_MEASURED)

    def test_nxdomain_is_a_measured_empty(self):
        self.assertEqual(ds.query("x", "r", fake(";; status: NXDOMAIN\n")), [])

    def test_equal(self):
        r, rc = ds.compare(snap(), snap())
        self.assertEqual(rc, 0)
        self.assertEqual(r["lost"] + r["changed"] + r["added"], [])

    def test_lost_changed_added(self):
        after = snap()
        del after["names"]["b"]
        r, rc = ds.compare(snap(), after)
        self.assertEqual((r["lost"], rc), (["b"], 1))
        r, rc = ds.compare(snap(), snap(a=rec(["A 192.0.2.9"], ["A 198.51.100.2"], True)))
        self.assertEqual((r["changed"], rc), (["a"], 1))
        r, rc = ds.compare(snap(), snap(z=rec([])))
        self.assertEqual((r["added"], rc), (["z"], 0))

    def test_public_answer_change_counts(self):
        self.assertEqual(ds.compare(snap(), snap(a=rec(["A 192.0.2.1"], ["A 198.51.100.3"], True)))[1], 1)

    def test_not_measured_is_never_equal(self):
        after = snap(b=rec(ds.NOT_MEASURED))
        r, rc = ds.compare(snap(), after)
        self.assertEqual((r["not_measured"], rc), (["b"], 1))
        self.assertEqual(ds.compare(after, after)[1], 1)

    def test_save_mode_600_and_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "sub", "s.json")
            ds.save(snap(), p)
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
            self.assertEqual(ds.load(p), snap())

    def test_api_unreachable_exits_nonzero(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(ds.main(["snapshot", "--dir", d, "--internal-resolver", "127.0.0.1"], run=fake("", 1)), 1)
            self.assertEqual(os.listdir(d), [])

    def test_compare_needs_two(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(ds.main(["compare", "--dir", d]), 2)

    def test_counts_do_not_hold_names(self):
        s = {"names": {"secret.test": rec([])}}
        self.assertNotIn("secret", str(ds.counts(s)))


if __name__ == "__main__":
    unittest.main()
