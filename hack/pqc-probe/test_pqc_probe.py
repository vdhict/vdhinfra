"""Offline tests for pqc_probe.py. Run: /usr/bin/python3 -I -m unittest discover -s hack/pqc-probe -p 'test_*.py'
No network: run_cmd is replaced by a fake."""
import contextlib
import datetime
import io
import json
import os
import plistlib
import shlex
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pqc_probe as P  # noqa: E402

TLS_PQ = """Negotiated TLS1.3 group: X25519MLKEM768
New, TLSv1.3, Cipher is TLS_AES_256_GCM_SHA384
Protocol: TLSv1.3
"""
TLS_CLASSIC = """Peer Temp Key: X25519, 253 bits
New, TLSv1.3, Cipher is TLS_AES_256_GCM_SHA384
Protocol: TLSv1.3
"""
TLS_FAIL = """4000:error:0A000410:SSL routines:ssl3_read_bytes:sslv3 alert handshake failure
New, (NONE), Cipher is (NONE)
Protocol: (NONE)
"""
TLS_PLAIN = "140:error:0A0000C6:SSL routines:tls_validate_record_header:wrong version number\n"
SSH_PQ = "debug1: Remote protocol version 2.0, remote software version Go\ndebug1: kex: algorithm: mlkem768x25519-sha256\n"
SSH_CLASSIC = "debug1: Remote protocol version 2.0, remote software version OpenSSH_8.2\ndebug1: kex: algorithm: curve25519-sha256\n"
SSH_REFUSED = "debug1: Remote protocol version 2.0, remote software version OpenSSH_8.2\nno matching key exchange method found\n"
TOKEN = "SECRET-TOKEN-VALUE-123"


def T(group=None, tls=True):
    return {"tls": tls, "group": group if tls else None}


def METRICS(hi=0, hr=0, ci=0, cr=0, drop=None):
    rows = [("wireguard_handshake_hybrid_initiator_completed", hi), ("wireguard_handshake_hybrid_responder_completed", hr),
            ("wireguard_handshake_initiator_completed", ci), ("wireguard_handshake_responder_completed", cr)]
    lines = ["# TYPE localbackend_peer_wireguard_state_handshake gauge", "localbackend_peer_wireguard_state_handshake 0"]
    for n, v in rows:
        if n != drop:
            lines += ["# TYPE %s counter" % n, "%s %d" % (n, v)]
    return "\n".join(lines) + "\n"


class Tailnet(unittest.TestCase):
    OLD = [("vdhnblin01", "1.104.7")]

    def test_versions(self):
        for version in ("1.106.4", "1.106.6-1-tbd219a182", "1.106.10", "2.0.0"):
            self.assertTrue(P.hybrid_capable(version))
        for version in ("1.104.7", "1.106.3-1-build", "1.99.9", "1.106", "unknown"):
            self.assertFalse(P.hybrid_capable(version))

    def test_canary_inside_measurement_before_metrics(self):
        calls = []
        def start():
            calls.append("start")
            return "same"

        def run(cmd, timeout, **kwargs):
            calls.append(cmd[1:])
            return {"ping": (1, ""), "debug": (0, METRICS(hi=1)), "status": (0, '{"Peer":{}}')}[cmd[1]]

        with patch.object(P, "tailscaled_start", start), patch.object(P, "tailscale_bin", return_value="/ts"), \
                patch.object(P, "checked_cmd", run):
            r = P.probe_tailnet(canary="hs-canary")
        self.assertEqual(calls[:4], ["start", ["ping", "--tsmp", "-c", "1", "--timeout", "10s", "hs-canary"],
                                     ["debug", "metrics"], "start"])
        self.assertEqual(r["verdict"], P.PASS)
        self.assertIn("ping to hs-canary failed", r["observed"])

    def test_peer_exception(self):
        peers = {"a": {"TailscaleIPs": ["100.64.0.1"]}, "b": {"TailscaleIPs": ["100.64.0.2"]}}
        def whois(name, version):
            return 0, json.dumps({"Node": {"Name": name + ".example.", "Hostinfo": {"IPNVersion": version}}})

        for version, classic, want in (("1.106.6-1-tbd219a182", 1, P.PASS), ("1.104.7", 1, P.FAIL),
                                       (None, 1, P.FAIL), (None, 0, P.PASS)):
            replies = [(0, METRICS(hi=1, ci=classic)), (0, json.dumps({"Peer": peers})),
                       whois("old", "1.104.7"), whois("other", version)]
            with self.subTest(version=version, classic=classic), patch.object(P, "tailscaled_start", return_value="same"), \
                    patch.object(P, "tailscale_bin", return_value="/ts"), patch.object(P, "checked_cmd", side_effect=replies):
                r = P.probe_tailnet(P.parse_allow_classic("old@2099-01-01"))
                self.assertEqual(r["verdict"], want)
                self.assertIn("old 1.104.7", r["observed"])
                if version == "1.106.6-1-tbd219a182":
                    self.assertNotIn("other", r["observed"])
                else:
                    self.assertIn("other " + (version or "unreadable"), r["observed"])

    def test_hostile_peer_fields(self):
        allowed = "a" * 63
        prefix = "1.106.4-" + "b" * 32
        attack = "\n**[]" * 100
        for name, version, shown in (
                (allowed + attack, prefix + attack, (allowed[:62] + "?", prefix)),
                ("x" + attack, "1.0+" + attack, ("x" + "?" * 62, "1.0+" + "?" * 36))):
            replies = [{"Peer": {"a": {"TailscaleIPs": ["100.64.0.1"]}}},
                       {"Node": {"Name": name, "Hostinfo": {"IPNVersion": version}}}]
            with patch.object(P, "tailnet_json", side_effect=replies):
                old = P.old_peers("/ts")
            self.assertEqual(old, [shown])
            allow = P.parse_allow_classic(allowed + "@2099-01-01")
            self.assertEqual(P.judge_tailnet(0, METRICS(hi=1, ci=1), allow, old=old)[0], P.FAIL)

    def test_unreadable_list_and_restart(self):
        allow = P.parse_allow_classic("old@2099-01-01")
        for reply in ((1, ""), (0, "bad"), (0, '{}'), (0, '{"Peer":{"a":{}}}')):
            with patch.object(P, "checked_cmd", return_value=reply):
                self.assertIsNone(P.old_peers("/ts"))
        for restarted in (False, True):
            for old, reason in ((None, "peer list unreadable"), ([("other", "unreadable")], "outside exception")):
                v, o = P.judge_tailnet(0, METRICS(hi=1, ci=1), allow, prev={}, restarted=restarted, old=old)
                self.assertEqual(v, P.FAIL)
                self.assertIn(reason, o)

    def test_hybrid(self):
        self.assertEqual(P.judge_tailnet(0, METRICS(hi=1, hr=3))[0], P.PASS)
        self.assertTrue(P.judge_tailnet(0, METRICS(hi=1, hr=3))[1].startswith("hybrid"))

    def test_allow_classic_named_timeboxed(self):
        al = P.parse_allow_classic("vdhnblin01@2027-01-04")
        d = datetime.date
        v, o = P.judge_tailnet(0, METRICS(hi=5, ci=1), al, d(2026, 12, 21), old=self.OLD)
        self.assertEqual(v, P.PASS)
        self.assertIn("vdhnblin01", o)
        self.assertEqual(P.judge_tailnet(0, METRICS(hi=5, ci=1), al, d(2027, 1, 5), old=self.OLD)[0], P.FAIL)
        self.assertEqual(P.judge_tailnet(0, METRICS(ci=1), al, d(2026, 12, 21), old=self.OLD)[0], P.FAIL)
        self.assertEqual(P.judge_tailnet(0, METRICS(hi=5, ci=1), None, d(2026, 12, 21))[0], P.FAIL)
        # the end date itself is still tolerated
        self.assertEqual(P.judge_tailnet(0, METRICS(hi=5, ci=1), al, d(2027, 1, 4), old=self.OLD)[0], P.PASS)
        for bad in ("", "vdhnblin01", "x@2027-13-01", "@2027-01-04", "x@", "x@20270104", "x@2027-W01-1",
                    "x@2027-1-4", "x@2027-01-04T00:00", "x@2027-01-04\n"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                P.parse_allow_classic(bad)

    def test_empty_allow_classic_flag_is_an_error(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = P.main(["--force", "--no-push", "--dry-run", "--tailnet-allow-classic", ""])
        self.assertEqual(rc, 2)
        self.assertIn("bad --tailnet-allow-classic", out.getvalue())

    def test_classic_planted_fault(self):
        v, o = P.judge_tailnet(0, METRICS(hi=5, ci=1))
        self.assertEqual(v, P.FAIL)
        self.assertTrue(o.startswith("classic"))
        self.assertEqual(P.judge_tailnet(0, METRICS(cr=2))[0], P.FAIL)

    def test_not_measurable_is_never_ok(self):
        self.assertEqual(P.judge_tailnet(1, METRICS(hi=9))[0], P.ERROR)
        self.assertEqual(P.judge_tailnet(0, "")[0], P.ERROR)
        self.assertEqual(P.judge_tailnet(0, METRICS())[0], P.ERROR)
        for n in P.WG_HYBRID + P.WG_CLASSIC:
            v, o = P.judge_tailnet(0, METRICS(hi=9, hr=9, drop=n))
            self.assertEqual(v, P.ERROR)
            self.assertTrue(o.startswith("not measurable"))

    def test_ambiguous_counters_not_measurable(self):
        base = METRICS(hi=1)
        for extra in ("wireguard_handshake_initiator_completed -1\n", "wireguard_handshake_initiator_completed 0\n",
                      "wireguard_handshake_initiator_completed abc\n"):
            v, o = P.judge_tailnet(0, METRICS(hi=1, ci=1) + extra)
            self.assertEqual(v, P.ERROR, extra)
        v, o = P.judge_tailnet(0, base.replace("initiator_completed 0", "initiator_completed -1"))
        self.assertEqual(v, P.ERROR)

    def test_probe_stopped_tailscaled_and_missing_binary(self):
        with patch.object(P, "tailscale_bin", return_value="/x/tailscale"), \
                patch.object(P, "checked_cmd", return_value=(1, "failed to connect to local tailscaled")):
            r = P.probe_tailnet()
        self.assertEqual((r["verdict"], r["expect"], r["kind"]), (P.ERROR, "hybrid", "tailnet"))
        with patch.object(P, "tailscale_bin", return_value=None):
            self.assertEqual(P.probe_tailnet()["verdict"], P.ERROR)

    def test_run_probe_flag(self):
        with patch.object(P, "tcp_open", return_value=True), patch.object(P, "check_tooling",
                                                                          return_value={"openssl": True, "ssh_mlkem": True, "openssl_text": "t"}), \
                patch.object(P, "tailscale_bin", return_value="/x/tailscale"), \
                patch.object(P, "checked_cmd", return_value=(0, METRICS(ci=1))):
            res = P.run_probe([], discovery=False, tailnet=True)
            self.assertEqual([d[0] for d in res["deviations"]], ["tailnet-wireguard"])
            self.assertTrue(res["deviations"][0][2])
            self.assertEqual(P.run_probe([], discovery=False)["results"], [])


class TailnetDelta(unittest.TestCase):
    """Verdict on the increase since the previous run (counters are cumulative since tailscaled started)."""
    def C(self, hi=0, hr=0, ci=0, cr=0):
        return {"wireguard_handshake_hybrid_initiator_completed": hi, "wireguard_handshake_hybrid_responder_completed": hr,
                "wireguard_handshake_initiator_completed": ci, "wireguard_handshake_responder_completed": cr}

    def test_old_classic_does_not_stay_red(self):
        prev = self.C(hi=1, ci=3)
        v, o = P.judge_tailnet(0, METRICS(hi=4, ci=3), prev=prev)
        self.assertEqual(v, P.PASS)
        self.assertIn("hybrid=3 classic=0", o)

    def test_new_classic_is_fail(self):
        v, o = P.judge_tailnet(0, METRICS(hi=4, ci=4), prev=self.C(hi=1, ci=3))
        self.assertEqual(v, P.FAIL)
        self.assertIn("classic=1", o)

    def test_no_new_handshake_is_not_a_pass(self):
        self.assertEqual(P.judge_tailnet(0, METRICS(hi=1, ci=3), prev=self.C(hi=1, ci=3))[0], P.ERROR)

    def test_first_run(self):
        v, o = P.judge_tailnet(0, METRICS(hi=2), prev=None)  # L1: nothing to compare with, so never a pass
        self.assertEqual(v, P.ERROR)
        self.assertIn("first run", o)
        v, o = P.judge_tailnet(0, METRICS(hi=1, ci=3), prev=None)
        self.assertEqual(v, P.ERROR)
        self.assertIn("baseline", o)
        self.assertEqual(P.judge_tailnet(0, METRICS(), prev=None)[0], P.ERROR)

    def test_counter_reset_after_restart(self):
        prev = self.C(hi=10, ci=3)
        v, o = P.judge_tailnet(0, METRICS(hi=1), prev=prev)
        self.assertEqual(v, P.RESTART)
        self.assertIn("restarted", o)
        self.assertEqual(P.judge_tailnet(0, METRICS(ci=1, hi=1), prev=prev)[0], P.FAIL)
        self.assertEqual(P.judge_tailnet(0, METRICS(), prev=prev)[0], P.RESTART)

    def test_allow_applies_to_the_increase(self):
        al = ("vdhnblin01", datetime.date(2027, 1, 4))
        v, o = P.judge_tailnet(0, METRICS(hi=5, ci=4), al, datetime.date(2026, 12, 23),
                               prev=self.C(hi=1, ci=3), old=Tailnet.OLD)
        self.assertEqual(v, P.PASS)
        self.assertIn("tolerated", o)

    def test_baseline_parse(self):
        self.assertIsNone(P.tailnet_baseline({}))
        self.assertIsNone(P.tailnet_baseline({"tailnet": {"counters": {"x": 1}}}))
        c = self.C(hi=1)
        c["wireguard_handshake_initiator_completed"] = True
        self.assertIsNone(P.tailnet_baseline({"tailnet": {"counters": c}}))
        self.assertEqual(P.tailnet_baseline({"tailnet": {"counters": self.C(hi=2)}}), self.C(hi=2))

    def test_state_roundtrip_through_main(self):
        with tempfile.TemporaryDirectory() as d:
            st = os.path.join(d, "s.json")
            args = ["--force", "--no-push", "--no-discovery", "--tailnet", "--state-file", st,
                    "--evidence-dir", os.path.join(d, "ev"), "--card-url", "http://127.0.0.1:9/x", "--token-file", os.path.join(d, "t")]
            runs = [METRICS(hi=1, ci=3), METRICS(hi=3, ci=3), METRICS(hi=3, ci=3), METRICS(hi=1, ci=3)]
            outs = []
            for m in runs:
                with patch.object(P, "tcp_open", return_value=True), patch.object(P, "check_tooling", return_value={"openssl": True, "ssh_mlkem": True, "openssl_text": "t"}), \
                        patch.object(P, "tailscale_bin", return_value="/x/tailscale"), patch.object(P, "checked_cmd", return_value=(0, m)), \
                        patch.object(P, "tailscaled_start", return_value="2026-12-20T11:01:03Z pid 9373"), \
                        patch.object(P, "post_card", return_value=(True, "ok")), patch.object(P, "load_endpoints", return_value=[]), \
                        contextlib.redirect_stdout(io.StringIO()) as out:
                    P.main(args)
                outs.append(out.getvalue())
            self.assertIn("baseline", outs[0])
            self.assertIn("hybrid: hybrid=2 classic=0", outs[1])
            self.assertIn("no handshake counted since the last run", outs[2])
            self.assertIn("restarted", outs[3])
            self.assertEqual(json.load(open(st))["tailnet"]["counters"]["wireguard_handshake_hybrid_initiator_completed"], 1)


class TailnetRestart(unittest.TestCase):
    """Argus M1 on PR 342: a restart that catches up with the stored counters within one interval must not pass."""
    BEFORE, AFTER = "2026-12-20T11:01:03Z pid 9373", "2026-12-23T03:00:00Z pid 9999"
    AT = "2026-12-22T14:27:46Z"
    HI, CR = "wireguard_handshake_hybrid_initiator_completed", "wireguard_handshake_responder_completed"

    def state(self, start=None, hi=1, cr=3):
        t = {"at": self.AT, "counters": {self.HI: hi, "wireguard_handshake_hybrid_responder_completed": 0,
                                         "wireguard_handshake_initiator_completed": 0, self.CR: cr}}
        if start:
            t["proc_start"] = start
        return {"failing": {}, "tailnet": t}

    ALLOW = ("--tailnet-allow-classic", "old@2099-01-01")

    def run_main(self, state, metrics, starts, extra=ALLOW):
        with tempfile.TemporaryDirectory() as d:
            st = os.path.join(d, "s.json")
            P.save_state(st, state)
            args = ["--force", "--no-push", "--no-discovery", "--tailnet", "--state-file", st, "--evidence-dir",
                    os.path.join(d, "ev"), "--token-file", os.path.join(d, "t")] + list(extra)
            with patch.object(P, "tcp_open", return_value=True), patch.object(P, "load_endpoints", return_value=[]), \
                    patch.object(P, "check_tooling", return_value={"openssl": True, "ssh_mlkem": True, "openssl_text": "t"}), \
                    patch.object(P, "tailscale_bin", return_value="/x/tailscale"), \
                    patch.object(P, "checked_cmd", return_value=(0, metrics)), patch.object(P, "old_peers", return_value=[("old", "1.104.7")]), \
                    patch.object(P, "tailscaled_start", side_effect=list(starts)), \
                    patch.object(P, "post_card", return_value=(True, "ok")) as post, \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                rc = P.main(args)
            row = next(l for l in out.getvalue().splitlines() if l.startswith("tailnet-wireguard"))
            return rc, row, P.load_state(st)["tailnet"], post

    def test_restart_that_caught_up_is_never_pass(self):
        rc, row, t, post = self.run_main(self.state(self.BEFORE), METRICS(hi=2, cr=3), [self.AFTER] * 2)
        self.assertEqual(rc, 1)
        self.assertIn("RESTART", row)
        self.assertNotIn("PASS", row)
        self.assertEqual(t["proc_start"], self.AFTER)
        self.assertEqual(t["counters"][self.HI], 2)
        post.assert_called_once()

    def test_same_process_is_judged_on_the_increase(self):
        rc, row, t, _ = self.run_main(self.state(self.BEFORE), METRICS(hi=2, cr=3), [self.BEFORE] * 2)
        self.assertEqual(rc, 0)
        self.assertIn("increase since the last run", row)

    def test_old_baseline_without_start_time_still_judges(self):
        rc, row, t, _ = self.run_main(self.state(), METRICS(hi=2, cr=3), [self.BEFORE] * 2)
        self.assertEqual(rc, 0)
        self.assertIn("hybrid=1 classic=0 (increase since the last run)", row)
        self.assertEqual(t["proc_start"], self.BEFORE)

    def test_old_baseline_process_younger_than_baseline_is_restart(self):
        rc, row, t, _ = self.run_main(self.state(), METRICS(hi=2, cr=3), [self.AFTER] * 2)
        self.assertEqual(rc, 1)
        self.assertIn("RESTART", row)

    def test_same_second_is_still_a_restart(self):
        prev = {"proc_start": self.BEFORE}
        self.assertTrue(P.restarted_since(prev, "2026-12-20T11:01:03Z pid 9374"))
        self.assertTrue(P.restarted_since({"at": self.AT}, self.AT + " pid 1"))
        self.assertFalse(P.restarted_since({"at": self.AT}, self.BEFORE))

    def test_new_classic_after_restart_is_fail(self):
        rc, row, _, _ = self.run_main(self.state(self.BEFORE), METRICS(hi=2, cr=3), [self.AFTER] * 2, extra=())
        self.assertIn("FAIL", row)
        self.assertIn("classic=3", row)
        v, o = P.judge_tailnet(0, METRICS(hi=2, cr=1), prev=self.state()["tailnet"]["counters"], restarted=True)
        self.assertEqual(v, P.FAIL)
        self.assertIn("restarted", o)

    def test_allow_does_not_turn_a_restart_into_pass(self):
        al = ("vdhnblin01", datetime.date(2027, 1, 4))
        v, _ = P.judge_tailnet(0, METRICS(hi=2, cr=3), al, datetime.date(2026, 12, 28),
                               prev=self.state()["tailnet"]["counters"], restarted=True, old=Tailnet.OLD)
        self.assertEqual(v, P.RESTART)

    def test_unreadable_start_time_keeps_the_baseline(self):
        for starts in ([None, None], [self.BEFORE, None], [self.BEFORE, self.AFTER]):
            with self.subTest(starts=starts):
                rc, row, t, _ = self.run_main(self.state(), METRICS(hi=2, cr=3), starts)
                self.assertEqual(rc, 1)
                self.assertIn("ERROR", row)
                self.assertEqual(t, self.state()["tailnet"])

    def test_first_run_through_main_is_never_pass(self):
        no_counters = {"failing": {}, "tailnet": {"at": self.AT}}
        for state in ({"failing": {}}, no_counters):
            with self.subTest(state=state):
                rc, row, t, _ = self.run_main(state, METRICS(hi=2), [self.BEFORE] * 2)
                self.assertEqual(rc, 1)
                self.assertIn("ERROR", row)
                self.assertEqual(t["proc_start"], self.BEFORE)

    def test_no_readable_start_or_at_counts_as_restart(self):
        for marks in ({}, {"at": "onzin"}, {"at": ""}, {"at": 5, "proc_start": None}, {"proc_start": ""}):
            with self.subTest(marks=marks):
                state = self.state()
                del state["tailnet"]["at"]
                state["tailnet"].update(marks)
                rc, row, t, _ = self.run_main(state, METRICS(hi=2, cr=3), [self.BEFORE] * 2)
                self.assertEqual(rc, 1)
                self.assertIn("RESTART", row)
                self.assertEqual(t["proc_start"], self.BEFORE)

    def test_live_baseline_of_22_12_judges_the_increase(self):
        # ~/.local/state/pqc-probe/state.json as measured 2026-12-22: "at", no "proc_start"; run of Monday 28-12.
        for metrics, rc_want, want in ((METRICS(hi=2, cr=3), 0, "hybrid=1 classic=0 (increase since the last run)"),
                                       (METRICS(hi=1, cr=3), 1, "no handshake counted since the last run"),
                                       (METRICS(hi=2, cr=4), 1, "classic: hybrid=1 classic=1 (increase")):
            with self.subTest(want=want):
                rc, row, t, _ = self.run_main(self.state(), metrics, [self.BEFORE] * 2, extra=())
                self.assertEqual(rc, rc_want)
                self.assertIn(want, row)
                self.assertEqual(t["proc_start"], self.BEFORE)

    def test_start_time_from_ps(self):
        head = "    1     0 Sat Dec 19 09:00:00 2026     /sbin/launchd\n"
        one = " 9373     1 Sun Dec 20 11:01:03 2026     /opt/homebrew/opt/tailscale/bin/tailscaled\n"
        child = " 9400  9373 Wed Dec 23 10:00:00 2026     /opt/homebrew/opt/tailscale/bin/tailscaled\n"
        other = "  555     1 Wed Dec 23 10:00:00 2026     /usr/local/bin/tailscaled\n"
        for rc, text, want in ((0, head + one + child, self.BEFORE), (0, head, None), (0, head + one + other, None),
                               (1, one, None), (0, " 9373 1 garbage /x/tailscaled\n", None)):
            with self.subTest(text=text), patch.object(P, "checked_cmd", return_value=(rc, text)) as run:
                self.assertEqual(P.tailscaled_start(), want)
            self.assertIn("TZ=UTC", run.call_args.args[0])


class Plist(unittest.TestCase):
    """deploy-to-mini.sh copies this plist over the live one, so it must keep the tailnet check on (Argus M2)."""
    def test_scheduled_run_checks_the_tailnet(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "com.sander.pka-pqc-probe.plist"), "rb") as f:
            argv = shlex.split(plistlib.load(f)["ProgramArguments"][-1])
        self.assertIn("--tailnet", argv)
        self.assertEqual(argv[argv.index("--tailnet-canary") + 1], "hs-canary")
        self.assertIn("--tailnet-allow-classic", argv)
        P.parse_allow_classic(argv[argv.index("--tailnet-allow-classic") + 1])


class Verdicts(unittest.TestCase):
    def test_pq(self):
        self.assertEqual(P.judge_tls("pq", True, T("X25519MLKEM768"), T("X25519MLKEM768"))[0], P.PASS)
        self.assertEqual(P.judge_tls("pq", True, T("X25519MLKEM768"), T(tls=False))[0], P.FAIL)
        self.assertEqual(P.judge_tls("pq", True, T("X25519"), T(tls=False))[0], P.FAIL)
        self.assertEqual(P.judge_tls("pq", False, None, None)[0], P.FAIL)

    def test_classic_accepted(self):
        self.assertEqual(P.judge_tls("classic-accepted", True, T("X25519"), T(tls=False))[0], P.PASS)
        self.assertEqual(P.judge_tls("classic-accepted", True, T("X25519MLKEM768"), T("X25519MLKEM768"))[0], P.FAIL)
        self.assertEqual(P.judge_tls("classic-accepted", True, T(tls=False), T(tls=False))[0], P.FAIL)
        self.assertEqual(P.judge_tls("classic-accepted", False, None, None)[0], P.FAIL)

    def test_plain(self):
        self.assertEqual(P.judge_tls("plain", True, T(tls=False), T(tls=False))[0], P.PASS)
        self.assertEqual(P.judge_tls("plain", True, T("X25519"), T(tls=False))[0], P.FAIL)
        self.assertEqual(P.judge_tls("plain", False, None, None)[0], P.FAIL)

    def test_ssh_pq(self):
        ok = {"kex": "mlkem768x25519-sha256", "up": True}
        self.assertEqual(P.judge_ssh("ssh-pq", ok, ok)[0], P.PASS)
        sn = {"kex": "sntrup761x25519-sha512", "up": True}
        self.assertEqual(P.judge_ssh("ssh-pq", sn, ok)[0], P.PASS)
        cl = {"kex": "curve25519-sha256", "up": True}
        self.assertEqual(P.judge_ssh("ssh-pq", cl, {"kex": None, "up": True})[0], P.FAIL)
        self.assertEqual(P.judge_ssh("ssh-pq", ok, {"kex": None, "up": True})[0], P.FAIL)

    def test_ssh_classic_accepted(self):
        cl = {"kex": "curve25519-sha256", "up": True}
        none = {"kex": None, "up": True}
        self.assertEqual(P.judge_ssh("ssh-classic-accepted", cl, none)[0], P.PASS)
        self.assertEqual(P.judge_ssh("ssh-classic-accepted", {"kex": "mlkem768x25519-sha256", "up": True}, none)[0], P.FAIL)
        self.assertEqual(P.judge_ssh("ssh-classic-accepted", {"kex": None, "up": False}, {"kex": None, "up": False})[0], P.FAIL)


class Parsing(unittest.TestCase):
    def test_tls(self):
        self.assertEqual(P.parse_tls(TLS_PQ), {"tls": True, "group": "X25519MLKEM768"})
        self.assertEqual(P.parse_tls(TLS_CLASSIC), {"tls": True, "group": "X25519"})
        self.assertFalse(P.parse_tls(TLS_FAIL)["tls"])
        self.assertFalse(P.parse_tls(TLS_PLAIN)["tls"])

    def test_ssh(self):
        self.assertEqual(P.parse_ssh_kex(SSH_PQ), "mlkem768x25519-sha256")
        self.assertEqual(P.parse_ssh_kex(SSH_CLASSIC), "curve25519-sha256")
        self.assertIsNone(P.parse_ssh_kex(SSH_REFUSED))
        self.assertIsNone(P.parse_ssh_kex("debug1: kex: algorithm: (no match)\n"))
        self.assertTrue(P.ssh_banner_seen(SSH_REFUSED))

    def test_openssl_version(self):
        self.assertTrue(P.openssl_ok("OpenSSL 4.1.1 1 Dec 2026"))
        self.assertTrue(P.openssl_ok("OpenSSL 3.5.0 8 Apr 2025"))
        self.assertFalse(P.openssl_ok("OpenSSL 3.4.1 11 Feb 2025"))
        self.assertFalse(P.openssl_ok("LibreSSL 3.3.6"))
        self.assertFalse(P.openssl_ok(""))

    def test_endpoints_file(self):
        rows = P.load_endpoints(os.path.join(os.path.dirname(os.path.abspath(__file__)), "endpoints.tsv"))
        names = {r["name"] for r in rows}
        for n in ("nas-dsm-envoy", "forge-ssh", "udm-ssh", "pikvm-ssh", "mini-ssh", "studio-ssh", "nas-ssh", "envoy-internal"):
            self.assertIn(n, names)
        self.assertEqual({r["kind"] for r in rows}, {"tls", "ssh"})

    def test_discovery_parse_and_cover(self):
        j = json.dumps({"items": [
            {"metadata": {"namespace": "a", "name": "x"}, "spec": {"type": "LoadBalancer", "ports": [{"port": 443, "protocol": "TCP"}, {"port": 9999, "protocol": "TCP"}]},
             "status": {"loadBalancer": {"ingress": [{"ip": "10.0.0.1"}]}}},
            {"metadata": {"namespace": "a", "name": "y"}, "spec": {"type": "ClusterIP", "ports": [{"port": 80}]}}]})
        svcs = P.parse_lb_services(j)
        self.assertEqual([(s[0], s[1]) for s in svcs], [("10.0.0.1", 443), ("10.0.0.1", 9999)])
        rows = [{"host": "10.0.0.1", "port": 8443, "kind": "tls"}]
        self.assertTrue(P.is_covered("10.0.0.1", 443, rows))      # host alone, tls-ish port
        self.assertFalse(P.is_covered("10.0.0.1", 9999, rows))
        self.assertFalse(P.is_covered("10.0.0.2", 443, rows))


class Quiet(unittest.TestCase):
    def test_hours(self):
        self.assertTrue(P.quiet_hours(datetime.datetime(2026, 12, 21, 23, 0)))
        self.assertTrue(P.quiet_hours(datetime.datetime(2026, 12, 21, 3, 0)))
        self.assertTrue(P.quiet_hours(datetime.datetime(2026, 12, 21, 6, 59)))
        self.assertFalse(P.quiet_hours(datetime.datetime(2026, 12, 21, 7, 0)))
        self.assertFalse(P.quiet_hours(datetime.datetime(2026, 12, 21, 22, 59)))

    def test_refuses_without_force(self):
        calls = []
        old = P.run_cmd
        P.run_cmd = lambda *a, **k: calls.append(a) or (0, "")
        try:
            rc = P.main(["--dry-run"], now_local=datetime.datetime(2026, 12, 21, 2, 0))
        finally:
            P.run_cmd = old
        self.assertEqual(rc, 3)
        self.assertEqual(calls, [])  # no probes at all


def fake_world(control_open=True, tls_pq=True, ssh_pq=True, kubectl_ok=True, curl_rc=0, curl_code="200", sink=None):
    """A run_cmd replacement describing a tiny network."""
    def fake(cmd, timeout, input_text=None, merge_stderr=True):
        exe = os.path.basename(cmd[0])
        if sink is not None:
            sink.append((cmd, input_text))
        if exe == "nc":
            host, port = cmd[-2], cmd[-1]
            if (host, port) == ("172.16.2.241", "443") and not control_open:
                return 1, ""
            return 0, ""
        if exe == "openssl":
            if cmd[1] == "version":
                return 0, "OpenSSL 4.1.1 1 Dec 2026"
            if "-groups" in cmd:
                return 0, TLS_PQ if tls_pq else TLS_FAIL
            return 0, TLS_PQ if tls_pq else TLS_CLASSIC
        if exe == "ssh":
            if cmd[1] == "-Q":
                return 0, "curve25519-sha256\nmlkem768x25519-sha256\n"
            if any("KexAlgorithms" in c for c in cmd):
                return 0, SSH_PQ if ssh_pq else SSH_REFUSED
            return 0, SSH_PQ if ssh_pq else SSH_CLASSIC
        if exe == "kubectl":
            return (0, json.dumps({"items": [{"metadata": {"namespace": "n", "name": "s"},
                     "spec": {"type": "LoadBalancer", "ports": [{"port": 7777, "protocol": "TCP"}]},
                     "status": {"loadBalancer": {"ingress": [{"ip": "172.16.2.99"}]}}}]})) if kubectl_ok else (1, "")
        if exe == "curl":
            return curl_rc, curl_code
        return 0, ""
    return fake


ROWS = [
    {"name": "a-tls", "host": "172.16.2.241", "port": 443, "sni": "x", "expect": "pq", "note": "", "kind": "tls"},
    {"name": "b-ssh", "host": "172.16.2.248", "port": 22, "sni": "-", "expect": "ssh-pq", "note": "", "kind": "ssh"},
]


class Flow(unittest.TestCase):
    def setUp(self):
        self.old = P.run_cmd
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.tok = os.path.join(self.tmp, "tok")
        with open(self.tok, "w") as f:
            f.write(TOKEN + "\n")
        os.chmod(self.tok, 0o600)
        self.state = os.path.join(self.tmp, "state.json")
        self.ev = os.path.join(self.tmp, "ev")
        self.tsv = os.path.join(self.tmp, "e.tsv")
        with open(self.tsv, "w") as f:
            f.write("a-tls\t172.16.2.241\t443\tx\tpq\tn\nb-ssh\t172.16.2.248\t22\t-\tssh-pq\tn\n")

    def tearDown(self):
        P.run_cmd = self.old

    def go(self, world, extra=(), now=datetime.datetime(2026, 12, 21, 10, 0)):
        P.run_cmd = world
        return P.main(["--endpoints", self.tsv, "--force", "--no-push", "--state-file", self.state,
                       "--token-file", self.tok, "--evidence-dir", self.ev] + list(extra),
                      now_utc=now, now_local=now)

    def test_tls_requires_conclusive_measurements(self):
        for expect, default in (("plain", TLS_PLAIN), ("classic-accepted", TLS_CLASSIC)):
            for bad in ((-1, TLS_FAIL), (-2, ""), (1, "exec failed"), (2, TLS_PQ),
                        (0, ""), (0, "Protocol: TLSv1.3")):
                with self.subTest(expect=expect, bad=bad):
                    with patch.object(P, "run_cmd", side_effect=[(0, ""), (0, default), bad]):
                        result = P.probe_endpoint(dict(ROWS[0], expect=expect), {"openssl": True})
                    self.assertEqual(result["verdict"], P.ERROR)
            with patch.object(P, "run_cmd", side_effect=[(0, ""), (0, default), (1, TLS_FAIL)]):
                result = P.probe_endpoint(dict(ROWS[0], expect=expect), {"openssl": True})
            self.assertEqual(result["verdict"], P.PASS)

    def test_ssh_forced_status(self):
        row = dict(ROWS[1], expect="ssh-classic-accepted")
        default = (255, SSH_CLASSIC + "Permission denied (publickey).")
        for rc, text, expected in ((255, SSH_REFUSED, P.PASS), (-1, SSH_REFUSED, P.ERROR),
                                   (-2, "", P.ERROR), (1, SSH_CLASSIC, P.ERROR),
                                   (255, SSH_CLASSIC, P.ERROR), (0, "", P.ERROR)):
            with self.subTest(rc=rc, text=text):
                with patch.object(P, "run_cmd", side_effect=[(0, ""), default, (rc, text)]):
                    result = P.probe_endpoint(row, {"ssh_mlkem": True})
                self.assertEqual(result["verdict"], expected)

    def test_ssh_banner_is_not_classical_kex(self):
        banner = SSH_CLASSIC.splitlines()[0]
        with patch.object(P, "run_cmd", side_effect=[(0, banner), (255, SSH_REFUSED)]):
            default = P.probe_ssh("host", 22)
            forced = P.probe_ssh("host", 22, forced=True)
        self.assertEqual(P.judge_ssh("ssh-classic-accepted", default, forced)[0], P.ERROR)
        self.assertEqual(P.judge_ssh("ssh-classic-accepted", forced, forced)[0], P.FAIL)

    def test_only_confirmed_recoveries_resolve(self):
        previous = {name: {"since": "earlier"} for name in ("a-tls", "b-ssh", "gone", "discovery")}
        P.save_state(self.state, {"failing": previous})
        base = fake_world()

        def missing_openssl(cmd, *args, **kwargs):
            if cmd[0] == P.OPENSSL:
                return -2, ""
            return base(cmd, *args, **kwargs)

        with patch.object(P, "post_card", return_value=(True, "ok")) as post:
            self.assertEqual(self.go(missing_openssl, ["--no-discovery"]), 1)
        resolved = [a["labels"]["cause_scope"] for call in post.call_args_list
                    for a in call.args[0]["alerts"] if a["status"] == "resolved"]
        self.assertEqual(resolved, ["b-ssh"])
        remaining = P.load_state(self.state)["failing"]
        self.assertEqual(set(remaining), {"a-tls", "gone", "discovery", "tooling-openssl"})
        for scope in ("a-tls", "gone", "discovery"):
            self.assertEqual(remaining[scope], previous[scope])

    def test_empty_inventory_refused_before_probing(self):
        for contents in ("", "  # comment\n\n"):
            with open(self.tsv, "w") as f:
                f.write(contents)
            sink = []
            self.assertEqual(self.go(fake_world(sink=sink)), 2)
            self.assertFalse(sink)
            self.assertFalse(os.path.exists(self.state))

    def test_discovery_requires_items_list(self):
        base = fake_world()
        for data in ({}, {"items": None}, {"items": {}}, {"items": ""}, []):
            def malformed(cmd, *args, **kwargs):
                if cmd[0] == P.KUBECTL:
                    return 0, json.dumps(data)
                return base(cmd, *args, **kwargs)

            with self.subTest(data=data), patch.object(P, "run_cmd", malformed):
                result = P.run_probe(ROWS)
                self.assertEqual([d[0] for d in result["deviations"]], ["discovery"])
        self.assertEqual(P.parse_lb_services('{"items": []}'), [])

    def test_all_pass_and_unclassified_is_warning(self):
        self.assertEqual(self.go(fake_world()), 0)
        files = os.listdir(self.ev)
        self.assertEqual(len(files), 1)
        txt = open(os.path.join(self.ev, files[0])).read()
        self.assertIn("UNCLASSIFIED", txt)
        self.assertIn("172.16.2.99:7777", txt)

    def test_blind_one_notice_no_cards(self):
        sink = []
        self.assertEqual(self.go(fake_world(control_open=False, sink=sink)), 1)
        exes = [os.path.basename(c[0][0]) for c in [(s[0],) for s in sink]]
        self.assertNotIn("curl", exes)
        self.assertNotIn("openssl", exes)
        self.assertFalse(os.path.exists(self.state))
        txt = open(os.path.join(self.ev, os.listdir(self.ev)[0])).read()
        self.assertIn("overall=BLIND", txt)
        self.assertEqual(txt.count("\tPASS"), 0)

    def test_regression_card_then_resolved(self):
        sink = []
        self.assertEqual(self.go(fake_world(tls_pq=False, ssh_pq=False, sink=sink)), 1)
        posts = [s for s in sink if os.path.basename(s[0][0]) == "curl"]
        self.assertEqual(len(posts), 1)
        st = json.load(open(self.state))
        self.assertEqual(sorted(st["failing"]), ["a-tls", "b-ssh"])
        self.assertEqual(oct(os.stat(self.state).st_mode & 0o777), "0o600")
        # token is in the curl stdin config only, never argv
        self.assertIn(TOKEN, posts[0][1])
        self.assertNotIn(TOKEN, " ".join(posts[0][0]))
        # later run: everything passes -> resolved post, state cleared
        sink2 = []
        now2 = datetime.datetime(2026, 12, 28, 10, 0)
        self.assertEqual(self.go(fake_world(sink=sink2), now=now2), 0)
        posts2 = [s for s in sink2 if os.path.basename(s[0][0]) == "curl"]
        self.assertEqual(len(posts2), 1)
        self.assertEqual(json.load(open(self.state))["failing"], {})

    def test_payload_shape(self):
        a = P.regression_alert({"name": "a-tls", "hostport": "h:1", "kind": "tls", "expect": "pq",
                                "observed": "default=X25519"}, "2026-12-21T10:00:00Z")
        pl = P.build_payload([a], "firing")
        self.assertEqual(pl["version"], "4")
        self.assertEqual(pl["status"], "firing")
        lab = pl["alerts"][0]["labels"]
        self.assertEqual(lab, {"alertname": "PqcProbeRegression", "severity": "warning",
                               "cause": "pqc-regression", "cause_scope": "a-tls"})
        self.assertRegex(lab["cause"], r"^[a-z0-9-]{1,100}$")
        r = P.resolved_alert("a-tls", "2026-12-28T10:00:00Z")
        self.assertEqual(r["labels"], lab)  # same identity so the card gets its Updates line
        self.assertEqual(r["status"], "resolved")
        blob = json.dumps(pl) + json.dumps(r)
        for bad in ("\u2014", "\u2013", "--"):
            self.assertNotIn(bad, blob)

    def test_dead_card_endpoint_is_a_deviation_not_a_crash(self):
        self.assertEqual(self.go(fake_world(tls_pq=False, curl_rc=7, curl_code="000")), 1)
        # all probes passed in a healthy world but the resolve fails -> still deviation and state kept
        self.assertTrue(os.path.exists(self.state))
        self.assertEqual(self.go(fake_world(curl_rc=7, curl_code="000"), now=datetime.datetime(2026, 12, 29, 10, 0)), 1)
        self.assertEqual(sorted(json.load(open(self.state))["failing"]), ["a-tls"])

    def test_discovery_failure_is_deviation(self):
        self.assertEqual(self.go(fake_world(kubectl_ok=False)), 1)
        self.assertIn("discovery unavailable", open(os.path.join(self.ev, os.listdir(self.ev)[0])).read())

    def test_dry_run_no_state_no_card_no_default_evidence(self):
        sink = []
        P.run_cmd = fake_world(tls_pq=False, sink=sink)
        rc = P.main(["--endpoints", self.tsv, "--force", "--dry-run", "--state-file", self.state, "--token-file", self.tok],
                    now_utc=datetime.datetime(2026, 12, 21, 10, 0), now_local=datetime.datetime(2026, 12, 21, 10, 0))
        self.assertEqual(rc, 1)
        self.assertFalse(os.path.exists(self.state))
        self.assertFalse([s for s in sink if os.path.basename(s[0][0]) == "curl"])

    def test_quiet_boundary_limits_inflight_command(self):
        start = datetime.datetime(2026, 12, 21, 22, 59, 59)
        with patch.object(P.subprocess, "run", side_effect=P.subprocess.TimeoutExpired("nc", 1)) as run:
            self.assertEqual(P.main(["--endpoints", self.tsv, "--state-file", self.state,
                                     "--evidence-dir", self.ev], now_local=start), 3)
        run.assert_called_once()
        self.assertTrue(0 < run.call_args.kwargs["timeout"] <= 1)
        self.assertFalse(os.path.exists(self.state))

        elapsed = [0]
        world = fake_world()

        def cross_boundary(cmd, timeout, **kwargs):
            if elapsed[0]:
                self.fail("Command started during quiet hours")
            if cmd[0] == P.SSH and cmd[1] == "-Q":
                elapsed[0] = 1
            return world(cmd, timeout, **kwargs)

        with patch.object(P.time, "monotonic", side_effect=lambda: elapsed[0]), \
                patch.object(P, "run_cmd", cross_boundary):
            self.assertEqual(P.main(["--endpoints", self.tsv, "--no-discovery", "--dry-run"],
                                    now_local=start), 3)

    def test_evidence_not_published_on_flush_failure(self):
        with patch.object(P.os, "fsync", side_effect=OSError), patch.object(P.os, "link") as link:
            with self.assertRaises(OSError):
                P.write_evidence(self.ev, "stamp", "incomplete")
        link.assert_not_called()
        self.assertEqual(os.listdir(self.ev), [])

    def test_bad_state_preserved(self):
        for data in ("{", '{"failing": []}', '{"failing": {"a-tls": null}}'):
            with open(self.state, "w") as f:
                f.write(data)
            output = io.StringIO()
            with contextlib.redirect_stdout(output), patch.object(P, "post_card") as post:
                self.assertEqual(self.go(fake_world(tls_pq=False)), 1)
            post.assert_not_called()
            self.assertIn("state load failed", output.getvalue())
            with open(self.state) as f:
                self.assertEqual(f.read(), data)

    def test_failed_resolution_changes_final_verdict(self):
        P.save_state(self.state, {"failing": {"a-tls": {"since": "earlier"}}})
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(self.go(fake_world(curl_rc=7, curl_code="000")), 1)
        self.assertIn("VERDICT DEVIATION", output.getvalue())
        with open(os.path.join(self.ev, os.listdir(self.ev)[0])) as f:
            evidence = f.read()
        self.assertIn("overall=DEVIATION", evidence)
        self.assertIn("card endpoint failed", evidence)

    def test_evidence_write_once(self):
        p1 = P.write_evidence(self.ev, "20261221T1000Z", "one\n")
        p2 = P.write_evidence(self.ev, "20261221T1000Z", "two\n")
        self.assertNotEqual(p1, p2)
        self.assertEqual(open(p1).read(), "one\n")

    def test_token_never_in_output_or_evidence(self):
        import io
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.go(fake_world(tls_pq=False))
        self.assertNotIn(TOKEN, buf.getvalue())
        for fn in os.listdir(self.ev):
            self.assertNotIn(TOKEN, open(os.path.join(self.ev, fn)).read())
        self.assertNotIn(TOKEN, open(self.state).read())

    def test_openssl_too_old_is_deviation(self):
        base = fake_world()

        def old(cmd, timeout, input_text=None, merge_stderr=True):
            if os.path.basename(cmd[0]) == "openssl" and cmd[1] == "version":
                return 0, "OpenSSL 3.0.2 15 Mar 2022"
            return base(cmd, timeout, input_text)
        self.assertEqual(self.go(old), 1)


if __name__ == "__main__":
    unittest.main()


class NonTlsServerTest(unittest.TestCase):
    def test_eof_and_reset_count_as_no_tls_not_error(self):
        for out in ("error:0A000126:SSL routines::unexpected eof while reading", "write:errno=104", "write:errno=54"):
            with patch.object(P, "checked_cmd", return_value=(1, "CONNECTED(00000003)\n" + out)):
                r = P.probe_tls("h", 1, "-")
            self.assertFalse(r["tls"])
            self.assertNotIn("error", r)
