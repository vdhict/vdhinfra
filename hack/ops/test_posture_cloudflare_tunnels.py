#!/usr/bin/env python3
"""ar-018 C1: the posture scan's Cloudflare tunnel check. Hermetic: fake API, fake pods.

    python3 -I hack/ops/test_posture_cloudflare_tunnels.py [-v]
"""
import datetime as dt
import io
import http.client
import json
import os
import subprocess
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

    def __call__(self, path, token, **kw):
        assert token == TOKEN
        p = path.split("?")[0]
        for suffix, st in self.status.items():
            if p.endswith(suffix):
                return st, {"success": False}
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
    def go(self, api, pods=2, egress=HOME_IP, token=TOKEN, workdir=None, acc=ACC):
        with mock.patch.dict(os.environ, {"CF_TUNNEL_READ_TOKEN": token, "CF_TUNNEL_ACCOUNT_ID": acc}), \
             mock.patch.object(scan, "_cf_get", side_effect=api), \
             mock.patch.object(scan, "_cf_egress_ips", return_value={egress} if egress else set()), \
             mock.patch.object(scan, "_cf_pod_count", return_value=pods):
            out = scan.check_cloudflare_tunnels(*([workdir] if workdir else []))
        self.last = out
        text = repr(out)
        for secret in (TOKEN, ACC, HOME_IP, "203.0.113.9", "evil-tunnel-name"):
            self.assertNotIn(secret, text)
        return {f["key"]: f["severity"] for f in out}

    def test_green(self):
        self.assertEqual(self.go(Api()), {"summary": "info"})

    def test_no_token(self):
        self.assertEqual(self.go(Api(), token=""), {"no-token": "medium"})

    def test_no_or_bad_account_id(self):
        for acc in ("", "not-hex", "A" * 32):
            with self.subTest(acc=acc):
                self.assertEqual(self.go(Api(), acc=acc), {"no-account": "medium"})

    def test_accounts_list_is_never_asked(self):
        a, seen = Api(), []
        real = a.__call__
        self.go(lambda p, t, **kw: seen.append(p.split("?")[0]) or real(p, t))
        self.assertNotIn("/accounts", seen)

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
        self.assertEqual(self.go(lambda p, t, **kw: ok([{"id": "w"}]) if "workers/scripts" in p else real(p, t))["too-wide"], "high")

    def test_accepted_risks_never_silence_it(self):
        a = Api(); a.conns["t1"].append(client("203.0.113.9"))
        a.tunnels.append({"id": "t2", "name": "x"}); a.conns["t2"] = [client()]
        with mock.patch.dict(os.environ, {"CF_TUNNEL_READ_TOKEN": TOKEN, "CF_TUNNEL_ACCOUNT_ID": ACC}), \
             mock.patch.object(scan, "_cf_get", side_effect=a), \
             mock.patch.object(scan, "_cf_egress_ips", return_value={HOME_IP}), \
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


def previous_run(findings, hours=24):
    """A work dir whose ops log holds the record of one earlier scan with these findings."""
    wd = Path(tempfile.mkdtemp(dir=_DATA.name))
    (wd / "ops").mkdir()
    for f in findings:
        f["check"] = "cloudflare_tunnels"
    (wd / "ops/changes.jsonl").write_text(json.dumps(
        {"actor": "security-engineer", "event": "validated",
         "ts": (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ"),
         "payload": scan.validated_payload(findings, ["cloudflare_tunnels"])}) + "\n")
    return wd


class ArgusFindings(unittest.TestCase):
    """Argus review of 56d4a23f: A1 to A6."""
    go = Tunnels.go

    # A1
    def test_helpers_swallow_timeout_and_http_exception(self):
        with mock.patch.object(scan, "run", side_effect=subprocess.TimeoutExpired("kubectl", 30)):
            self.assertIsNone(scan._cf_pod_count())

        class Opener:
            def open(self, req, timeout):
                raise http.client.IncompleteRead(b"")

        with mock.patch.object(scan.urllib.request, "build_opener", return_value=Opener()):
            self.assertEqual(scan._cf_get("/zones", TOKEN), (0, {}))
        with mock.patch.object(scan.urllib.request, "urlopen", side_effect=http.client.BadStatusLine("x")):
            self.assertEqual(scan._cf_egress_ips(), set())

    def test_late_crash_is_high_and_keeps_earlier_findings(self):
        a = Api(); a.conns["t1"].append(client("203.0.113.9"))
        real = a.__call__

        def api(path, token, **kw):
            if path.startswith("/zones"):
                raise RuntimeError("boom " + TOKEN)
            return real(path, token)

        r = self.go(api)
        self.assertEqual((r["connector-count"], r["origin"], r["crash"]), ("high", "high", "high"))

    def test_crash_outside_the_check_is_high(self):
        with mock.patch.object(scan, "scan_checks", return_value=[("cloudflare_tunnels", lambda: 1 / 0)]), \
             mock.patch.object(scan, "log"):
            self.assertEqual(scan.run_checks(ROOT)[0]["severity"], "high")

    # A2
    def test_not_run_twice_becomes_high(self):
        def down(path, token, **kw):
            return 0, {}

        for api, kw, key in ((Api(), {"token": ""}, "no-token"), (down, {}, "token-not-active"),
                             (Api(), {"pods": None}, "pods-unread"), (Api(), {"egress": ""}, "origin-unmeasured")):
            with self.subTest(key=key):
                self.assertEqual(self.go(api, workdir=previous_run([]), **kw)[key], "medium")
                first = self.last
                self.assertEqual(self.go(api, workdir=previous_run(first), **kw)[key], "high")

    def test_green_run_in_between_resets(self):
        self.go(Api(), token="")
        first = self.last
        wd = previous_run(first)
        self.go(Api())
        with (wd / "ops/changes.jsonl").open("a") as fh:
            fh.write((previous_run(self.last) / "ops/changes.jsonl").read_text())
        self.assertEqual(self.go(Api(), token="", workdir=wd)["no-token"], "medium")

    # R1
    def test_only_a_run_of_12_hours_or_older_escalates(self):
        self.go(Api(), token="")
        first = self.last
        self.assertEqual(self.go(Api(), token="", workdir=previous_run(first, hours=11))["no-token"], "medium")
        self.assertEqual(self.go(Api(), token="", workdir=previous_run(first, hours=12))["no-token"], "high")
        wd = previous_run(first, hours=24)          # a recent manual run does not hide yesterday's
        with (wd / "ops/changes.jsonl").open("a") as fh:
            fh.write((previous_run(first, hours=1) / "ops/changes.jsonl").read_text())
        self.assertEqual(self.go(Api(), token="", workdir=wd)["no-token"], "high")

    # R3
    def test_short_or_repeated_page_below_total_count_is_incomplete(self):
        for later in ([], [{"id": "x"}]):
            def api(path, token, **kw):
                page = int(path.split("page=")[1].split("&")[0])
                rows = [{"id": "x"}] if page == 1 else later
                return 200, {"success": True, "result": rows, "result_info": {"per_page": 1, "total_count": 3}}

            with self.subTest(later=later), mock.patch.object(scan, "_cf_get", side_effect=api):
                self.assertEqual(scan._cf_list("/x", TOKEN)[0], -1)
        a = Api()
        real = a.__call__

        def short(path, token, **kw):
            if path.split("?")[0].endswith("/cfd_tunnel"):
                rows = a.tunnels if "page=1&" in path else []
                return 200, {"success": True, "result": rows, "result_info": {"per_page": 50, "total_count": 2}}
            return real(path, token)

        self.assertEqual(self.go(short)["read-failed"], "high")

    # A3
    def test_pages_without_total_pages(self):
        for with_total in (True, False):
            a = Api()
            a.conns.update(t2=[client()], t3=[])
            rows = a.tunnels + [{"id": "t3", "name": "old"}, {"id": "t2", "name": "evil-tunnel-name"}]
            real = a.__call__

            def api(path, token, **kw):
                if path.split("?")[0].endswith("/cfd_tunnel"):
                    page = int(path.split("page=")[1].split("&")[0])
                    part = rows[(page - 1) * 2:page * 2]
                    info = {"count": len(part), "page": page, "per_page": 2}
                    if with_total:
                        info["total_count"] = len(rows)
                    return 200, {"success": True, "result": part, "result_info": info}
                return real(path, token)

            with self.subTest(with_total=with_total):
                self.assertEqual(self.go(api)["unknown-live"], "high")

    def test_unpaged_endpoint_is_not_read_twice(self):
        rows = [client() for _ in range(50)]
        with mock.patch.object(scan, "_cf_get", return_value=(200, {"success": True, "result": rows})):
            self.assertEqual(scan._cf_list("/x", TOKEN), (200, rows))

    # A4
    def test_tunnel_edit_is_seen_without_reading_the_body(self):
        a = Api(); a.status["/token"] = 200
        self.assertEqual(self.go(a)["too-wide"], "high")

        class Resp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *x):
                return False

            def read(self):
                raise AssertionError("body read")

        class Opener:
            def open(self, req, timeout):
                return Resp()

        with mock.patch.object(scan.urllib.request, "build_opener", return_value=Opener()):
            self.assertEqual(scan._cf_get("/x/token", TOKEN, body=False), (200, {}))

    def test_token_probe_asked(self):
        a = Api(); seen = []
        real = a.__call__

        def api(path, token, **kw):
            seen.append((path.split("?")[0], kw.get("body", True)))
            return real(path, token)

        self.assertEqual(self.go(api), {"summary": "info"})
        nil = "00000000-0000-0000-0000-000000000000"
        self.assertEqual([x for x in seen if x[0].endswith("/token")],
                         [(f"/accounts/{ACC}/cfd_tunnel/{nil}/token", False)])

    # A5
    def test_findings_stay_inside_the_first_50(self):
        others = [{"check": "certs", "severity": "high", "key": str(i)} for i in range(60)]
        mine = [{"check": "cloudflare_tunnels", "severity": "info", "key": "summary"},
                {"check": "cloudflare_tunnels", "severity": "high", "key": "origin"}]
        fids = [r["fid"] for r in scan.validated_payload(others + mine)["findings"]]
        self.assertEqual(len(fids), 50)
        for f in mine:
            self.assertIn(scan.finding_id(f), fids)

    # A6
    def test_no_false_alarm_on_origin(self):
        a = Api(); a.conns["t1"] = [client(), {"id": "c", "conns": [{}, {"origin_ip": None}]}]
        self.assertNotIn("origin", self.go(a))
        v6 = Api(); v6.conns["t1"] = [client("2001:db8:1:100::1"), client("2001:db8:1:1ff::2")]
        self.assertEqual(self.go(v6, egress="2001:db8:1:100::abcd"), {"summary": "info"})
        self.assertNotIn("origin", self.go(Api(), egress="2001:db8:1:100::abcd"))
        self.assertEqual(self.go(v6, egress="2001:db8:2:100::1")["origin"], "high")

    def test_no_high_on_429_or_5xx(self):
        for suffix, st in (("/connections", 429), ("/cfd_tunnel", 503),
                           ("/tokens/verify", 502), ("/zones", 429), ("/members", 500), ("/token", 429)):
            a = Api(); a.status[suffix] = st
            with self.subTest(suffix=suffix):
                r = self.go(a)
                self.assertNotIn("high", r.values())
                self.assertIn("medium", r.values())


class TwoLines(unittest.TestCase):
    """Two internet lines, balanced per destination: an origin on either own line is the house."""
    SECOND = "198.51.100.7"

    def go(self, api):
        def urlopen(url, timeout):
            ip = self.SECOND if url.startswith("https://1.") else HOME_IP
            return io.BytesIO(f"fl=x\nip={ip}\n".encode())

        with mock.patch.dict(os.environ, {"CF_TUNNEL_READ_TOKEN": TOKEN, "CF_TUNNEL_ACCOUNT_ID": ACC}), \
             mock.patch.object(scan, "_cf_get", side_effect=api), \
             mock.patch.object(scan.urllib.request, "urlopen", side_effect=urlopen), \
             mock.patch.object(scan, "_cf_pod_count", return_value=2):
            out = scan.check_cloudflare_tunnels()
        self.assertNotIn(self.SECOND, repr(out))
        return {f["key"]: f["severity"] for f in out}

    def test_second_line_is_our_own(self):
        a = Api(); a.conns["t1"] = [client(), client(self.SECOND)]
        self.assertEqual(self.go(a), {"summary": "info"})

    def test_third_network_stays_high(self):
        a = Api(); a.conns["t1"] = [client(), client("203.0.113.9")]
        self.assertEqual(self.go(a)["origin"], "high")


class MissingResult(unittest.TestCase):
    """success true without a result field is an unreadable answer, never an empty list."""
    BARE = (200, {"success": True})

    def go(self, *suffixes):
        api = Api()
        fake = lambda p, t, **kw: self.BARE if p.split("?")[0].endswith(suffixes) else api(p, t)
        return Tunnels.go(self, fake)

    def test_list_without_result_is_incomplete(self):
        for suffix in ("/cfd_tunnel", "/connections"):
            with self.subTest(suffix=suffix):
                r = self.go(suffix)
                self.assertIn("read-failed", r)
                self.assertNotIn("expected-missing", r)

    def test_zones_without_result_is_not_measured(self):
        self.assertIn("scope-unmeasured", self.go("/zones"))

    def test_probe_without_result_is_too_wide(self):
        for probe in scan.CF_DENIED_PROBES:
            with self.subTest(probe=probe):
                self.assertEqual(self.go("/" + probe)["too-wide"], "high")


class ProbeCounts(unittest.TestCase):
    """tsk-2026-12-22-526: a 200 with nothing in it read nothing; the summary shows counts, never names."""
    go = Tunnels.go

    def run_probe(self, answers):
        a = Api()
        real = a.__call__

        def api(path, token, **kw):
            for probe, answer in answers.items():
                if path.split("?")[0].endswith("/" + probe):
                    return answer
            return real(path, token)

        return self.go(api)

    def evidence(self):
        return " ".join(f["evidence"] for f in self.last)

    def test_empty_200_is_not_access(self):
        r = self.run_probe({"access/apps": ok([]), "workers/scripts": (200, {"success": True, "result": None})})
        self.assertEqual(r, {"summary": "info"})
        self.assertIn("access/apps=200 count=0 workers/scripts=200 count=0 members=403", self.evidence())

    def test_any_result_is_too_wide_and_only_counted(self):
        for probe in ("access/apps", "workers/scripts", "members"):
            with self.subTest(probe=probe):
                r = self.run_probe({probe: ok([{"name": "private-app-name"}, {"name": "other"}])})
                self.assertEqual(r["too-wide"], "high")
                self.assertIn(f"{probe}=200 count=2", self.evidence())
                self.assertNotIn("private-app-name", repr(self.last))

    def test_empty_page_with_a_total_is_too_wide(self):
        answer = (200, {"success": True, "result": [], "result_info": {"total_count": 3}})
        self.assertEqual(self.run_probe({"access/apps": answer})["too-wide"], "high")
        self.assertIn("access/apps=200 count=3", self.evidence())

    def test_200_that_cannot_be_counted_stays_too_wide(self):
        for body in ({}, {"success": False, "result": []}, {"success": True, "result": {"name": "x"}}):
            with self.subTest(body=body):
                self.assertEqual(self.run_probe({"workers/scripts": (200, body)})["too-wide"], "high")
                self.assertIn("workers/scripts=200 count=unknown", self.evidence())


if __name__ == "__main__":
    unittest.main()
