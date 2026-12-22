#!/usr/bin/env python3
"""ar-018 C1: the posture scan's Cloudflare tunnel check. Hermetic: fake API, fake pods.

    python3 -I hack/ops/test_posture_cloudflare_tunnels.py [-v]
"""
import datetime as dt
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
_DATA = tempfile.TemporaryDirectory()
os.environ["DATA_DIR"] = _DATA.name
sys.path.insert(0, str(ROOT / "kubernetes/main/apps/observability/cluster-health/app/scripts"))
import ops_security_scan as scan  # noqa: E402

ACC, TOKEN, HOME_IP = "a" * 32, "synthetic-token-value", "192.0.2.10"


def ok(result):
    return 200, {"success": True, "result": result, "result_info": {"total_pages": 1}}


def client(ip=HOME_IP):
    return {"id": "c", "conns": [{"origin_ip": ip}, {"origin_ip": ip}]}


class Api:
    def __init__(self):
        self.days = 365
        self.state = "active"
        self.tunnels = [{"id": "t1", "name": "cursus-gast", "remote_config": False}]
        self.conns = {"t1": [client(), client()]}
        self.status = {}
        self.zones = []

    def __call__(self, path, token):
        assert token == TOKEN
        p = path.split("?")[0]
        for suffix, st in self.status.items():
            if p.endswith(suffix):
                return st, {"success": False}
        if p == "/accounts":
            return ok([{"id": ACC}])
        if p.endswith("/tokens/verify"):
            end = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=self.days, hours=1)
            return ok({"status": self.state, "expires_on": end.strftime("%Y-%m-%dT%H:%M:%SZ")})
        if p.endswith("/cfd_tunnel"):
            return ok(self.tunnels)
        if p.endswith("/connections"):
            return ok(self.conns[p.split("/")[-2]])
        if p == "/zones":
            return ok(self.zones)
        return 403, {"success": False}


class Tunnels(unittest.TestCase):
    def go(self, api, pods=2, egress=HOME_IP, token=TOKEN):
        with mock.patch.dict(os.environ, {"CF_TUNNEL_READ_TOKEN": token}), \
             mock.patch.object(scan, "_cf_get", side_effect=api), \
             mock.patch.object(scan, "_cf_egress_ip", return_value=egress), \
             mock.patch.object(scan, "_cf_pod_count", return_value=pods):
            out = scan.check_cloudflare_tunnels()
        text = repr(out)
        for secret in (TOKEN, ACC, HOME_IP, "203.0.113.9", "evil-tunnel-name"):
            self.assertNotIn(secret, text)
        return {f["key"]: f["severity"] for f in out}

    def test_green(self):
        self.assertEqual(self.go(Api()), {"summary": "info"})

    def test_no_token(self):
        self.assertEqual(self.go(Api(), token=""), {"no-token": "medium"})

    def test_rogue_connector(self):
        a = Api(); a.conns["t1"].append(client("203.0.113.9"))
        r = self.go(a)
        self.assertEqual((r["connector-count"], r["origin"]), ("high", "high"))

    def test_rogue_connector_same_network(self):
        a = Api(); a.conns["t1"].append(client())
        self.assertEqual(self.go(a)["connector-count"], "high")

    def test_pod_down(self):
        a = Api(); a.conns["t1"].pop()
        self.assertEqual(self.go(a)["connector-count"], "medium")

    def test_unknown_tunnels(self):
        a = Api()
        a.tunnels += [{"id": "t2", "name": "evil-tunnel-name"}, {"id": "t3", "name": "old"}]
        a.conns.update(t2=[client()], t3=[])
        r = self.go(a)
        self.assertEqual((r["unknown-live"], r["unknown-idle"]), ("high", "low"))

    def test_remote_config(self):
        a = Api(); a.tunnels[0]["remote_config"] = True
        self.assertEqual(self.go(a)["remote-config"], "high")

    def test_tunnel_read_denied(self):
        a = Api(); a.status["/cfd_tunnel"] = 403
        self.assertEqual(self.go(a)["read-failed"], "high")

    def test_expiry(self):
        for days, want in ((59, "medium"), (29, "high")):
            a = Api(); a.days = days
            self.assertEqual(self.go(a)["expiry"], want)
        a = Api(); a.days = 61
        self.assertNotIn("expiry", self.go(a))

    def test_not_active(self):
        a = Api(); a.state = "expired"
        self.assertEqual(self.go(a), {"token-not-active": "high"})

    def test_token_too_wide(self):
        a = Api(); a.zones = [{"id": "z"}]
        self.assertEqual(self.go(a)["too-wide"], "high")
        a = Api()
        real = a.__call__
        self.assertEqual(self.go(lambda p, t: ok([]) if "workers/scripts" in p else real(p, t))["too-wide"], "high")

    def test_accepted_risks_never_silence_it(self):
        a = Api(); a.conns["t1"].append(client("203.0.113.9"))
        a.tunnels.append({"id": "t2", "name": "x"}); a.conns["t2"] = [client()]
        with mock.patch.dict(os.environ, {"CF_TUNNEL_READ_TOKEN": TOKEN}), \
             mock.patch.object(scan, "_cf_get", side_effect=a), \
             mock.patch.object(scan, "_cf_egress_ip", return_value=HOME_IP), \
             mock.patch.object(scan, "_cf_pod_count", return_value=2):
            out = scan.check_cloudflare_tunnels()
        risks = scan.load_accepted_risks(ROOT)
        self.assertTrue(risks)
        self.assertFalse([f for f in scan.apply_accepted_risks(out, risks) if f.get("accepted_risk")])

    def test_only_get(self):
        seen = []

        class Opener:
            def open(self, req, timeout):
                seen.append(req.get_method())
                raise OSError("offline")

        with mock.patch.object(scan.urllib.request, "build_opener", return_value=Opener()):
            self.assertEqual(scan._cf_get("/zones", TOKEN), (0, {}))
        self.assertEqual(seen, ["GET"])


if __name__ == "__main__":
    unittest.main()
