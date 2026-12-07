#!/usr/bin/env python3
"""Unit tests for kubernetes/main/apps/vikunja/intent-drain/app/code/intent_drain.py (wq-362).

Synthetic data only: every intent is written here through vault_core.write_intent with the text
"synthetic"; no real queue, vault or family content is read. Run:
    python3 -I hack/intent-drain/test_intent_drain.py
"""
import io
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SHARED = ROOT / "kubernetes/main/apps/vikunja/vikunja-sync/app/code"
DRAIN = ROOT / "kubernetes/main/apps/vikunja/intent-drain/app/code"
os.environ["INTENT_SHARED_CODE"] = str(SHARED)
sys.path.insert(0, str(DRAIN))
import intent_drain as d  # noqa: E402
import vault_core  # noqa: E402

NOW = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)


def sh(cwd, *args):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


def git(cwd, *args):
    sh(cwd, "git", "-c", "user.name=t", "-c", "user.email=t@t", *args)


class Repo:
    """A bare origin, a work clone of the queue and a vault clone with ledger names."""

    def __init__(self, tmp):
        self.tmp = Path(tmp)
        self.origin = self.tmp / "origin.git"
        sh(self.tmp, "git", "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.seed = self.tmp / "seed"
        sh(self.tmp, "git", "clone", "-q", str(self.origin), str(self.seed))
        (self.seed / "README.md").write_text("synthetic queue\n")
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-q", "-m", "init")
        git(self.seed, "push", "-q", "origin", "HEAD:main")
        self.vault = self.tmp / "vault"
        self.vault.mkdir()
        sh(self.vault, "git", "init", "-q", "-b", "main")
        (self.vault / "x").write_text("")
        git(self.vault, "add", "-A")
        git(self.vault, "commit", "-q", "-m", "init")

    def intent(self, n, verb="comment", text="synthetic", audio=None, when=NOW - timedelta(hours=1)):
        iid = f"int-{when.strftime('%Y%m%d-%H%M%S')}-{n:06x}"
        vault_core.write_intent(self.seed, verb, task="tsk-2026-01-01-001" if verb == "comment" else None,
                                text=text, surface="vikunja", now=when, intent_id=iid,
                                audio=audio, audio_type="audio/ogg" if audio else None)
        return iid

    def raw(self, name, data):
        p = self.seed / name
        p.write_bytes(data) if isinstance(data, bytes) else p.write_text(data)

    def push_seed(self):
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-q", "-m", "seed")
        git(self.seed, "push", "-q", "origin", "HEAD:main")

    def ledger(self, *ids):
        for iid in ids:
            p = self.vault / f"Team Knowledge/intents/applied/{iid[4:8]}/{iid[8:10]}/{iid}.md"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("")
        git(self.vault, "add", "-A")
        git(self.vault, "commit", "-q", "-m", "ledger")

    def clone(self, name="work"):
        w = self.tmp / name
        sh(self.tmp, "git", "clone", "-q", str(self.origin), str(w))
        return w

    def head(self, repo=None):
        return subprocess.run(["git", "-C", str(repo or self.origin), "rev-parse", "main"],
                              capture_output=True, check=True, text=True).stdout.strip()


def run_main(work, vault, env):
    out, err = io.StringIO(), io.StringIO()
    old = dict(os.environ)
    os.environ.update(env)
    try:
        with redirect_stdout(out), redirect_stderr(err):
            code = d.main(["--intents", str(work), "--vault", str(vault)])
    finally:
        os.environ.clear()
        os.environ.update(old)
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    assert len(lines) == 1, "exactly one summary line on stdout"
    return code, lines[0], out.getvalue(), err.getvalue()


class GuardTests(unittest.TestCase):
    def test_default_is_dry(self):
        self.assertEqual(d.mode_from_env({}), (True, None))

    def test_live_refused_without_ack_enabled(self):
        for v in ("0", "", "no", "false"):
            dry, err = d.mode_from_env({"DRY_RUN": v})
            self.assertTrue(dry)
            self.assertIsNotNone(err)

    def test_live_only_with_ack_enabled(self):
        self.assertEqual(d.mode_from_env({"DRY_RUN": "0", "ACK_ENABLED": "1"}), (False, None))

    def test_main_exits_78_and_touches_nothing(self):
        with tempfile.TemporaryDirectory() as t:
            r = Repo(t)
            iid = r.intent(1)
            r.push_seed()
            r.ledger(iid)
            w = r.clone()
            before = r.head()
            code, s, _, _ = run_main(w, r.vault, {"DRY_RUN": "0"})
            self.assertEqual(code, 78)
            self.assertEqual(s["exit"], 78)
            self.assertEqual(r.head(), before)
            self.assertTrue((w / f"{iid}.md").exists())


class DrainTests(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.r = Repo(self._t.name)

    def tearDown(self):
        self._t.cleanup()

    def test_dry_run_counts_and_never_commits(self):
        a, b = self.r.intent(1), self.r.intent(2, verb="capture")
        self.r.push_seed()
        self.r.ledger(a)
        w = self.r.clone()
        before, wbefore = self.r.head(), self.r.head(w)
        code, s, out, _ = run_main(w, self.r.vault, {"DRY_RUN": "1"})
        self.assertEqual(code, 0)
        self.assertEqual((s["acked"], s["pending"], s["dead_lettered"], s["dry_run"]), (1, 1, 0, True))
        self.assertEqual(s["pending_by_verb"], {"capture": 1})
        self.assertEqual(s["pending_by_surface"], {"vikunja": 1})
        self.assertEqual(s["invariant"], "ok")
        self.assertEqual(self.r.head(), before, "origin unchanged")
        self.assertEqual(self.r.head(w), wbefore, "no local commit")
        self.assertNotIn(b, out)

    def test_c4_summary_has_counts_only(self):
        ids = [self.r.intent(i) for i in range(1, 4)]
        self.r.raw("int-bad.md", "x")
        self.r.push_seed()
        self.r.ledger(ids[0])
        _, s, out, err = run_main(self.r.clone(), self.r.vault, {"DRY_RUN": "1"})
        self.assertNotIn("int-", out)
        self.assertNotIn("synthetic", out + err)
        self.assertIn("dead_letter", err)

    def test_live_ack_writes_index_and_pushes(self):
        a, b = self.r.intent(1), self.r.intent(2)
        self.r.push_seed()
        self.r.ledger(a)
        w = self.r.clone()
        code, s, _, _ = run_main(w, self.r.vault, {"DRY_RUN": "0", "ACK_ENABLED": "1"})
        self.assertEqual((code, s["acked"], s["pending"], s["pushed"]), (0, 1, 1, True))
        check = self.r.clone("check")
        self.assertTrue((check / f"acked/{a[4:8]}/{a[8:10]}/{a}.md").exists())
        self.assertTrue((check / f"{b}.md").exists())
        idx = (check / "acked/index").read_text().split()
        self.assertEqual(idx[0], a)
        self.assertEqual(idx[1], d.sha256((check / f"acked/{a[4:8]}/{a[8:10]}/{a}.md").read_bytes()))
        # second run: nothing to do (idempotent)
        code, s, _, _ = run_main(self.r.clone("again"), self.r.vault, {"DRY_RUN": "0", "ACK_ENABLED": "1"})
        self.assertEqual((code, s["acked"], s["pushed"]), (0, 0, False))

    def test_max_ack(self):
        ids = [self.r.intent(i) for i in range(1, 4)]
        self.r.push_seed()
        self.r.ledger(*ids)
        _, s, _, _ = run_main(self.r.clone(), self.r.vault, {"DRY_RUN": "1", "MAX_ACK": "1"})
        self.assertEqual((s["acked"], s["ack_deferred"]), (1, 2))

    def _ack_then_return(self, same_bytes, age_days=0):
        a = self.r.intent(1)
        self.r.push_seed()
        self.r.ledger(a)
        run_main(self.r.clone("w1"), self.r.vault, {"DRY_RUN": "0", "ACK_ENABLED": "1"})
        if age_days:
            # age the index line, then purge on a live run: the file goes, the hash stays (C2)
            w = self.r.clone("age")
            idx = (w / "acked/index").read_text().split()
            old = (NOW - timedelta(days=age_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
            (w / "acked/index").write_text(" ".join(idx[:3] + [old]) + "\n")
            git(w, "commit", "-qam", "age")
            git(w, "push", "-q", "origin", "HEAD:main")
            _, s, _, _ = run_main(self.r.clone("w2"), self.r.vault, {"DRY_RUN": "0", "ACK_ENABLED": "1"})
            self.assertEqual(s["purged"], 1)
        # the sync re-emits the same id (deterministic ids, state loss); write_intent is
        # deterministic for identical inputs, so same_bytes gives byte-identical files.
        self.r.seed = self.r.clone("seed2")
        self.r.intent(1, text="synthetic" if same_bytes else "synthetic but different")
        self.r.push_seed()
        return a

    def test_c2_duplicate_same_bytes_is_removed(self):
        a = self._ack_then_return(same_bytes=True)
        code, s, _, _ = run_main(self.r.clone("w3"), self.r.vault, {"DRY_RUN": "0", "ACK_ENABLED": "1"})
        self.assertEqual((code, s["duplicates"], s["conflicts"]), (0, 1, 0))
        self.assertFalse((self.r.clone("chk") / f"{a}.md").exists())

    def test_c2_conflict_different_bytes_is_refused(self):
        a = self._ack_then_return(same_bytes=False)
        code, s, _, err = run_main(self.r.clone("w3"), self.r.vault, {"DRY_RUN": "0", "ACK_ENABLED": "1"})
        self.assertEqual((code, s["conflicts"], s["acked"], s["dead_lettered_by_cause"]),
                         (0, 1, 0, {"conflict": 1}))
        chk = self.r.clone("chk")
        self.assertTrue((chk / f"dead-letter/{a[4:8]}/{a[8:10]}/{a}.md").exists())
        self.assertEqual((chk / f"dead-letter/{a[4:8]}/{a[8:10]}/{a}.md.reason").read_text(), "conflict\n")

    def test_c2_conflict_detected_after_purge(self):
        """The 14-day window is gone: the hash outlives the file, so a changed re-emit is still caught."""
        self._ack_then_return(same_bytes=False, age_days=20)
        _, s, _, _ = run_main(self.r.clone("w3"), self.r.vault, {"DRY_RUN": "1"})
        self.assertEqual((s["conflicts"], s["acked"], s["index_entries"]), (1, 0, 1))

    def test_dead_letter_causes(self):
        ok = self.r.intent(1)
        self.r.raw("int-nonsense.md", "x")                                        # name
        bad_fm = "int-20261207-110000-00000b"
        self.r.raw(f"{bad_fm}.md", "no frontmatter\n")                           # frontmatter
        big = self.r.intent(3)
        p = self.r.seed / f"{big}.md"
        p.write_text(p.read_text() + "y" * (vault_core.MAX_TEXT + 100))         # too-large
        self.r.raw("int-20261207-110000-00000d.ogg", b"OggS")                    # orphan-audio
        voice = self.r.intent(5, verb="voice", audio=b"OggS synthetic")
        (self.r.seed / f"{voice}.ogg").unlink()                                  # audio-missing
        link = "int-20261207-110000-00000f.md"
        os.symlink(f"{ok}.md", self.r.seed / link)                               # symlink
        self.r.push_seed()
        code, s, _, err = run_main(self.r.clone(), self.r.vault, {"DRY_RUN": "1"})
        self.assertEqual(code, 0)
        self.assertEqual(s["dead_lettered_by_cause"], {"name": 1, "frontmatter": 1, "too-large": 1,
                                                       "orphan-audio": 1, "audio-missing": 1, "symlink": 1})
        self.assertEqual(s["pending"], 1)
        self.assertTrue(set(s["dead_lettered_by_cause"]) <= set(d.DEAD_CAUSES))
        self.assertIn("name_sha", err)

    def test_voice_with_audio_is_acked_together(self):
        v = self.r.intent(1, verb="voice", audio=b"OggS synthetic")
        self.r.push_seed()
        self.r.ledger(v)
        code, s, _, _ = run_main(self.r.clone(), self.r.vault, {"DRY_RUN": "0", "ACK_ENABLED": "1"})
        self.assertEqual((code, s["acked"], s["dead_lettered"]), (0, 1, 0))
        chk = self.r.clone("chk")
        self.assertTrue((chk / f"acked/{v[4:8]}/{v[8:10]}/{v}.ogg").exists())
        self.assertNotEqual(chk.joinpath("acked/index").read_text().split()[2], "-")


class InvariantTests(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.r = Repo(self._t.name)
        self.a = self.r.intent(1)
        self.b = self.r.intent(2)
        self.r.push_seed()
        self.r.ledger(self.a)
        self.w = self.r.clone()

    def tearDown(self):
        self._t.cleanup()

    def test_deleting_an_unledgered_pending_file_exits_3(self):
        git(self.w, "rm", "-q", f"{self.b}.md")
        with self.assertRaises(d.InvariantError):
            d.check_invariant(self.w, {self.a})

    def test_main_exits_3_on_hand_made_bad_diff(self):
        real = d.plan_and_stage

        def evil(repo, ledger, now, max_ack=None):
            c = real(repo, ledger, now, max_ack)
            git(repo, "rm", "-q", f"{self.b}.md")          # a bug that would lose an owner intent
            return c
        d.plan_and_stage = evil
        try:
            code, s, _, _ = run_main(self.w, self.r.vault, {"DRY_RUN": "1"})
        finally:
            d.plan_and_stage = real
        self.assertEqual((code, s["exit"]), (3, 3))

    def test_ack_without_ledger_name_exits_3(self):
        (self.w / "acked/2026/12").mkdir(parents=True)
        git(self.w, "mv", f"{self.b}.md", f"acked/2026/12/{self.b}.md")
        with self.assertRaises(d.InvariantError):
            d.check_invariant(self.w, {self.a})

    def test_modifying_a_pending_file_exits_3(self):
        (self.w / f"{self.b}.md").write_text("changed\n")
        git(self.w, "add", "-A")
        with self.assertRaises(d.InvariantError):
            d.check_invariant(self.w, {self.a})

    def test_index_rewrite_exits_3(self):
        d.plan_and_stage(self.w, {self.a}, NOW)
        git(self.w, "commit", "-qm", "ack")
        (self.w / "acked/index").write_text("")
        git(self.w, "add", "-A")
        with self.assertRaises(d.InvariantError):
            d.check_invariant(self.w, {self.a})

    def test_good_plan_passes(self):
        d.plan_and_stage(self.w, {self.a}, NOW)
        d.check_invariant(self.w, {self.a})


class DnsGuardTests(unittest.TestCase):
    """C5: a fake resolver that answers like the CNP's DNS proxy (REFUSED for unlisted names)."""

    def setUp(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.allowed = {"forgejo-ssh.devtools.svc.cluster.local"}
        threading.Thread(target=self._serve, daemon=True).start()
        self._t = tempfile.TemporaryDirectory()
        self.resolv = Path(self._t.name) / "resolv.conf"
        self.resolv.write_text("search x\nnameserver 127.0.0.1\noptions ndots:1\n")

    def tearDown(self):
        self.sock.close()
        self._t.cleanup()

    def _serve(self):
        while True:
            try:
                q, addr = self.sock.recvfrom(512)
            except OSError:
                return
            i, labels = 12, []
            while q[i]:
                labels.append(q[i + 1:i + 1 + q[i]].decode())
                i += 1 + q[i]
            rcode = 0 if ".".join(labels) in self.allowed else 5
            self.sock.sendto(q[:2] + struct.pack(">HHHHH", 0x8180 | rcode, 1, 0, 0, 0) + q[12:], addr)

    def test_guard_ok_when_policy_refuses(self):
        res, ok = d.dns_guard("forgejo-ssh.devtools.svc.cluster.local",
                              ["vikunja.vikunja.svc.cluster.local", "example.com"], str(self.resolv), self.port)
        self.assertTrue(ok)
        self.assertEqual(res["denied_refused"], 2)

    def test_guard_fails_when_a_denied_name_resolves(self):
        self.allowed.add("vikunja.vikunja.svc.cluster.local")
        res, ok = d.dns_guard("forgejo-ssh.devtools.svc.cluster.local",
                              ["vikunja.vikunja.svc.cluster.local"], str(self.resolv), self.port)
        self.assertFalse(ok)
        self.assertEqual(res["dns_guard"], "fail")


if __name__ == "__main__":
    unittest.main(verbosity=1)
