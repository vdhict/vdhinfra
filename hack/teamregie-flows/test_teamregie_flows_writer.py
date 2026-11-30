#!/usr/bin/env python3
"""N4 unit test for the teamregie-flows writer (chg-2026-10-30-003, wq-145; Argus C3, C5, C6).

Run:  python3 -I hack/teamregie-flows/test_teamregie_flows_writer.py   (from the repo root, or any dir)
No network beyond 127.0.0.1, no cluster access. Fixtures are synthetic (no real names/paths).
"""
import copy
import http.server
import json
import os
import socket
import sys
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(REPO, "kubernetes/main/apps/observability/teamregie-flows/app/files"))
import teamregie_flows_writer as w  # noqa: E402

HOSTS = frozenset({"vdhmini01", "vdhllmsrv01"})


def series(name, **labels):
    m = {"__name__": name}
    m.update(labels)
    return {"metric": m, "value": [1764480000.0, "1764479000"]}


def prom(result):
    return {"status": "success", "data": {"resultType": "vector", "result": result}}


GOOD = [
    series("teamregie:cronjob_last_success_timestamp_seconds", cronjob="school"),
    series("teamregie:cronjob_suspended", cronjob="tennis"),
    series("teamregie:wires_heartbeat_stale", host="vdhmini01"),
]

CM = {
    "apiVersion": "v1", "kind": "ConfigMap",
    "metadata": {"name": "teamregie-flows", "namespace": "mypka", "resourceVersion": "4242",
                 "labels": {"vdhinfra.io/boundary": "platform"}},
    "data": {"flows.json": '{"generated_at": 0, "series": []}'},
}


class FakeKube:
    def __init__(self, cm):
        self.cm = cm
        self.puts = []
        self.calls = []

    def get_cm(self, ns, name):
        self.calls.append(("GET", ns, name))
        return copy.deepcopy(self.cm)

    def put_cm(self, ns, name, obj):
        self.calls.append(("PUT", ns, name))
        self.puts.append(obj)
        return obj


def run(result=None, cm=CM, prom_exc=None, hosts=HOSTS):
    kube = FakeKube(copy.deepcopy(cm))

    def fetch():
        if prom_exc:
            raise prom_exc
        return prom(result)
    return w.run(fetch, kube, hosts, now=1764480000), kube


class Contract(unittest.TestCase):
    def test_happy_path_put_carries_rv_and_only_flows_json(self):
        rc, k = run(GOOD)
        self.assertEqual(rc, 0)
        self.assertEqual([c[0] for c in k.calls], ["GET", "PUT"])
        put = k.puts[0]
        self.assertEqual(put["metadata"]["resourceVersion"], "4242")
        self.assertEqual(list(put["data"]), ["flows.json"])
        doc = json.loads(put["data"]["flows.json"])
        self.assertEqual(doc["generated_at"], 1764480000)
        self.assertEqual(len(doc["series"]), 3)
        for s in doc["series"]:
            self.assertEqual(set(s), {"name", "labels", "value"})

    def test_extra_name_exit1_nothing_written(self):
        rc, k = run(GOOD + [series("teamregie:bad", cronjob="school")])
        self.assertEqual((rc, k.calls), (1, []))

    def test_extra_label_instance_exit1_nothing_written(self):
        rc, k = run([series("teamregie:cronjob_suspended", cronjob="school", instance="10.0.0.1:8080")])
        self.assertEqual((rc, k.calls), (1, []))

    def test_wrong_label_for_record_exit1(self):
        rc, k = run([series("teamregie:cronjob_suspended", host="vdhmini01")])
        self.assertEqual((rc, k.calls), (1, []))

    def test_more_than_64_series_exit1(self):
        many = [series("teamregie:cronjob_suspended", cronjob="c%d" % i) for i in range(65)]
        rc, k = run(many)
        self.assertEqual((rc, k.calls), (1, []))

    def test_64_series_ok(self):
        rc, k = run([series("teamregie:cronjob_suspended", cronjob="c%d" % i) for i in range(64)])
        self.assertEqual(rc, 0)

    def test_label_value_pattern_exit1(self):
        for bad in ["Upper", "a.b", "a/b", "", "x" * 64, "/Users/x"]:
            rc, k = run([series("teamregie:cronjob_suspended", cronjob=bad)])
            self.assertEqual((rc, k.calls), (1, []), bad)

    def test_host_not_in_allowlist_exit1(self):  # C6
        rc, k = run([series("teamregie:wires_heartbeat_stale", host="otherhost")])
        self.assertEqual((rc, k.calls), (1, []))

    def test_non_finite_value_exit1(self):
        s = series("teamregie:cronjob_suspended", cronjob="school")
        s["value"][1] = "NaN"
        rc, k = run([s])
        self.assertEqual((rc, k.calls), (1, []))

    def test_size_cap(self):
        orig = w.MAX_BYTES
        try:
            w.MAX_BYTES = 100
            rc, k = run(GOOD)
            self.assertEqual((rc, k.calls), (1, []))
        finally:
            w.MAX_BYTES = orig

    def test_prom_unavailable_exit0_nothing_written(self):
        rc, k = run(prom_exc=w.PromUnavailable("URLError"))
        self.assertEqual((rc, k.calls), (0, []))

    def test_scraped_lookalike_never_reaches_writer(self):  # C5
        # The look-alike (job/instance set) is excluded SERVER-side by the query's job=""/instance=""
        # matchers (proven by promtool T3 on the same string). Here: the constant is exactly that, and
        # IF one ever got through anyway the writer fails closed (exit 1, nothing written).
        self.assertEqual(w.QUERY, '{__name__=~"teamregie:.+",job="",instance=""}')
        with open(os.path.join(REPO, "hack/promtool-tests/teamregie-flows.test.yaml")) as f:
            test_yaml = f.read()
        self.assertIn("- expr: '" + w.QUERY + "'", test_yaml)
        rc, k = run(GOOD + [series("teamregie:wires_heartbeat_stale", host="vdhmini01", job="mac-node",
                                   instance="192.0.2.1:9100", role="agent-host")])
        self.assertEqual((rc, k.calls), (1, []))


class Target(unittest.TestCase):  # C3
    def test_missing_boundary_label_refused(self):
        cm = copy.deepcopy(CM)
        cm["metadata"]["labels"] = {}
        rc, k = run(GOOD, cm=cm)
        self.assertEqual(rc, 1)
        self.assertEqual(k.puts, [])

    def test_owner_references_refused(self):
        cm = copy.deepcopy(CM)
        cm["metadata"]["ownerReferences"] = [{"kind": "Deployment", "name": "x", "uid": "u", "apiVersion": "apps/v1"}]
        rc, k = run(GOOD, cm=cm)
        self.assertEqual(rc, 1)
        self.assertEqual(k.puts, [])

    def test_get_404_refused_never_creates(self):
        class Gone(FakeKube):
            def get_cm(self, ns, name):
                raise w.TargetError("GET -> HTTP 404")
        k = Gone(CM)
        self.assertEqual(w.run(lambda: prom(GOOD), k, HOSTS), 1)
        self.assertEqual(k.puts, [])

    def test_client_has_no_create_list_or_apply(self):
        names = set(dir(w.KubeClient))
        self.assertEqual({n for n in names if not n.startswith("__")}, {"_req", "get_cm", "put_cm"})
        with open(w.__file__) as f:
            src = f.read()
        for forbidden in ['"POST"', "'POST'", "apply-patch", "fieldManager", "?watch", "/configmaps\"", "PATCH"]:
            self.assertNotIn(forbidden, src)


class _H(http.server.BaseHTTPRequestHandler):
    answer = b""
    seen = []

    def do_GET(self):
        _H.seen.append(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(_H.answer)

    def log_message(self, *a):
        pass


class PromHTTP(unittest.TestCase):
    def setUp(self):
        self.srv = http.server.HTTPServer(("127.0.0.1", 0), _H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.srv.server_port
        _H.seen = []

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def test_exactly_one_request_with_the_fixed_query(self):
        _H.answer = json.dumps(prom(GOOD)).encode()
        doc = w.prom_query(self.url)
        self.assertEqual(len(_H.seen), 1)
        from urllib.parse import urlparse, parse_qs
        u = urlparse(_H.seen[0])
        self.assertEqual(u.path, "/api/v1/query")
        self.assertEqual(parse_qs(u.query), {"query": [w.QUERY]})
        self.assertEqual(doc["status"], "success")

    def test_error_status_is_unavailable(self):
        _H.answer = b'{"status":"error","errorType":"bad_data"}'
        with self.assertRaises(w.PromUnavailable):
            w.prom_query(self.url)

    def test_connection_refused_is_unavailable(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        with self.assertRaises(w.PromUnavailable):
            w.prom_query("http://127.0.0.1:%d" % port, timeout=2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
