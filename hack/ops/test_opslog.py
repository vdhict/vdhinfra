#!/usr/bin/env python3
"""wq-342 tests for the ops-log write route (hack/ops/opslog.py, ops/ops _sync_guard, scan rebuild_on_remote).

    python3 -I hack/ops/test_opslog.py [-v]

Each test builds a temp bare "origin" + clones; no real remote is touched. Covers Argus conditions C1-C6
(argus-opslog-20261206T085037Z), including the redaction-resurrection case, a real pre-push hook run and a
hook refusal. Needs the real client/family lists (ops/ops term lint) and gitleaks, like test-ops-lint.sh.
"""
import base64
import contextlib
import datetime as dt
import hashlib
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "kubernetes/main/apps/observability/cluster-health/app/scripts"
TEST_CMDB = ROOT / "hack/ops/fixtures/ops-cmdb.yaml"      # never the live ops/cmdb.yaml
# A made-up key that gitleaks always recognises (a random one is missed now and then). Computed, so no literal here.
SAMPLE_KEY = base64.b32encode(hashlib.sha256(b"opslog test sample").digest()).decode().lower().rstrip("=")[:40]
TODAY = dt.date.today().isoformat()
GENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t.invalid", "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t.invalid", "GIT_CONFIG_GLOBAL": "/dev/null"}
LOGS = ("ops/changes.jsonl", "ops/incidents.jsonl")
NAMES = ("changes.jsonl", "incidents.jsonl", "cmdb.yaml")


def sh(*a, cwd=None, env=None, check=True):
    e = dict(os.environ, **GENV, **(env or {}))
    p = subprocess.run(a, cwd=cwd, capture_output=True, text=True, env=e, timeout=180)
    if check and p.returncode:
        raise AssertionError(f"{a} rc={p.returncode}\n{p.stderr[-600:]}")
    return p


def line(i, ev="requested", **kw):
    r = {"actor": "infra-ops", "chg": i, "event": ev, "payload": kw or {"summary": "seed"}, "ts": "2026-12-01T00:00:00Z"}
    return json.dumps(r, separators=(",", ":"), sort_keys=True) + "\n"


class Base(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp(prefix="opslog-test."))
        self.addCleanup(shutil.rmtree, self.t)          # also after a red test or a failed setUp
        self.origin = self.t / "origin.git"
        sh("git", "init", "-q", "--bare", "-b", "main", str(self.origin))
        seed = self.t / "seed"
        sh("git", "init", "-q", "-b", "main", str(seed))
        for rel in ("ops/ops", "ops/privacy_redact.py", "ops/freeze.yaml", "hack/git-hooks/owner-allow.txt",
                    "hack/git-hooks/term-allow.txt", "hack/ops/opslog.py", "hack/ops/opslog.sh", ".gitleaks.toml",
                    "hack/git-hooks/pre-push", "hack/git-hooks/pre-push-pin-guard.py"):
            src = ROOT / rel
            if src.exists():
                (seed / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, seed / rel)
        shutil.copy2(TEST_CMDB, seed / "ops/cmdb.yaml")
        (seed / "ops/changes.jsonl").write_text(line("chg-2026-12-01-001") + line("chg-2026-12-01-002", summary="UNREDACTED-MARKER"))
        (seed / "ops/incidents.jsonl").write_text("")
        sh("git", "add", "-A", cwd=seed)
        sh("git", "commit", "-qm", "seed", cwd=seed)
        sh("git", "push", "-q", str(self.origin), "main", cwd=seed)
        self.A = self.clone("A")                 # another writer (the posture scan), plain clone on main
        self.C = self.clone("C", detach=True)    # the ops-log worktree
        sh("git", "config", "user.email", "atlas@vdhmini01.vdh.lan", cwd=self.C)
        sh("git", "config", "user.name", "Owner Name", cwd=self.C)
        self.hooks(self.C, None)

    def clone(self, name, detach=False):
        d = self.t / name
        sh("git", "clone", "-q", str(self.origin), str(d))
        if detach:
            sh("git", "checkout", "-q", "--detach", "origin/main", cwd=d)
        return d

    def hooks(self, repo, script):
        hd = self.t / f"hooks-{repo.name}"
        hd.mkdir(exist_ok=True)
        hook = hd / "pre-push"
        if script is None:
            hook.write_text("#!/bin/bash\nexit 0\n")
        else:
            hook.write_text(script)
        hook.chmod(hook.stat().st_mode | stat.S_IEXEC)
        sh("git", "config", "core.hooksPath", str(hd), cwd=repo)

    def opslog(self, *args, env=None):
        e = {"OPSLOG_WT": str(self.C), **(env or {})}
        e.pop("GIT_AUTHOR_NAME", None)
        p = subprocess.run([str(self.C / "hack/ops/opslog.sh"), *args], capture_output=True, text=True,
                           env=dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", **e), timeout=300)
        return p

    def a_push(self, mutate=None, new=False):
        sh("git", "pull", "-q", "--ff-only", cwd=self.A)
        if new:
            sh("python3", str(self.A / "ops/ops"), "change", "new", "test.res", "low", "--actor", "security-engineer",
               "--summary", "scan", cwd=self.A)
        if mutate:
            mutate(self.A)
        sh("git", "commit", "-qam", "a", cwd=self.A)
        sh("git", "push", "-q", "origin", "main", cwd=self.A)

    def main_log(self, f="ops/changes.jsonl"):
        return sh("git", "show", f"main:{f}", cwd=self.origin).stdout

    def head(self, repo, ref="HEAD"):
        return sh("git", "rev-parse", ref, cwd=repo).stdout.strip()


class TestOpslog(Base):
    def test_stale_direct_ops_refused(self):
        self.a_push(new=True)
        p = sh("python3", str(self.C / "ops/ops"), "change", "new", "test.res", "low", "--actor", "infra-ops",
               "--summary", "x", cwd=self.C, check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("REFUSED (wq-342)", p.stderr)

    def test_ff_alloc_push_identity(self):
        self.a_push(new=True)
        p = self.opslog("change", "new", "test.res", "low", "--actor", "infra-ops", "--summary", "via opslog")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f'"chg-{TODAY}-002"', self.main_log())
        who = sh("git", "log", "-1", "--format=%an|%cn|%ae", "main", cwd=self.origin).stdout.strip()
        self.assertEqual(who, "Atlas ops-log|Atlas ops-log|atlas@vdhmini01.vdh.lan")      # C4
        self.assertIn("actor=infra-ops", sh("git", "log", "-1", "--format=%s", "main", cwd=self.origin).stdout)

    def test_c1_redaction_not_resurrected(self):
        # C queues a line on the old base; main then redacts a line; C's next run must not bring it back
        p = self.opslog("change", "event", "chg-2026-12-01-001", "executed", "--actor", "infra-ops",
                        env={"OPSLOG_NOPUSH": "1"})
        self.assertEqual(p.returncode, 0, p.stderr)
        def redact(repo):
            f = repo / "ops/changes.jsonl"
            f.write_text(f.read_text().replace("UNREDACTED-MARKER", "<withheld>"))
        self.a_push(mutate=redact)
        before = self.main_log()
        p = self.opslog("change", "event", "chg-2026-12-01-001", "validated", "--actor", "infra-ops")
        self.assertEqual(p.returncode, 0, p.stderr)
        after = self.main_log()
        self.assertNotIn("UNREDACTED-MARKER", after)
        self.assertTrue(after.startswith(before))
        tail = after[len(before):].splitlines()
        self.assertEqual([json.loads(x)["event"] for x in tail], ["executed", "validated"])

    def test_c1_non_append_local_history_stops(self):
        f = self.C / "ops/changes.jsonl"
        f.write_text(f.read_text().replace("seed", "edited", 1))
        sh("git", "commit", "-qam", "edit", cwd=self.C)
        self.a_push(new=True)
        before = self.main_log()
        p = self.opslog("change", "event", "chg-2026-12-01-001", "executed", "--actor", "infra-ops")
        self.assertEqual(p.returncode, 6, p.stderr)
        self.assertEqual(self.main_log(), before)

    def test_c2_secret_refused(self):
        fake = SAMPLE_KEY
        before = (self.C / "ops/changes.jsonl").read_text()
        p = self.opslog("change", "event", "chg-2026-12-01-001", "executed", "--actor", "infra-ops",
                        "--payload-json", json.dumps({"api_key": fake}))
        if p.returncode == 1 and "REFUSED" in p.stderr:
            self.skipTest("ops/ops field lint refused the payload shape before the secret scan")
        self.assertEqual(p.returncode, 5, p.stderr)
        self.assertNotIn(fake, p.stderr + p.stdout)
        self.assertEqual((self.C / "ops/changes.jsonl").read_text(), before)
        self.assertEqual(self.head(self.C), self.head(self.C, "origin/main"))

    def test_c3_hook_refusal_stops_once(self):
        cnt = self.t / "hookcount"
        self.hooks(self.C, f"#!/bin/bash\necho x >> '{cnt}'\necho 'pre-push: BLOCKED' >&2\nexit 1\n")
        before = self.main_log()
        p = self.opslog("change", "event", "chg-2026-12-01-001", "executed", "--actor", "infra-ops")
        self.assertEqual(p.returncode, 4, p.stderr)
        self.assertEqual(len(cnt.read_text().splitlines()), 1)          # no retries
        self.assertEqual(self.head(self.C), self.head(self.C, "origin/main"))   # own commit dropped
        self.assertEqual(self.main_log(), before)

    def test_real_prepush_hook_passes_clean_line(self):
        hook = ROOT / "hack/git-hooks/pre-push"
        if not hook.exists():
            self.skipTest("no pre-push hook in repo")
        hd = self.t / "hooks-real"
        hd.mkdir()
        for n in ("pre-push", "pre-push-pin-guard.py"):
            if (ROOT / "hack/git-hooks" / n).exists():
                shutil.copy2(ROOT / "hack/git-hooks" / n, hd / n)
        sh("git", "config", "core.hooksPath", str(hd), cwd=self.C)
        p = self.opslog("change", "event", "chg-2026-12-01-001", "executed", "--actor", "infra-ops")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('"executed"', self.main_log())

    def test_c4_every_record_has_actor(self):
        p = self.opslog("change", "event", "chg-2026-12-01-001", "executed")   # no --actor: ops/ops defaults it
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(json.loads(self.main_log().splitlines()[-1]).get("actor"))

    def test_c2_scan_ignores_path_allowlist(self):
        self.assertIn("ops/changes", (ROOT / ".gitleaks.toml").read_text())   # why the scan uses stdin

    def test_c5_offline_queue_then_flush(self):
        sh("git", "remote", "set-url", "origin", str(self.t / "nowhere.git"), cwd=self.C)
        p = self.opslog("incident", "new", "sev3", "--actor", "infra-ops", "--summary", "x")
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn("offline", p.stderr)
        p = self.opslog("change", "event", "chg-2026-12-01-001", "executed", "--actor", "infra-ops")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("QUEUED", p.stdout)
        sh("git", "remote", "set-url", "origin", str(self.origin), cwd=self.C)
        self.a_push(new=True)
        p = self.opslog("change", "event", "chg-2026-12-01-001", "validated", "--actor", "infra-ops")
        self.assertEqual(p.returncode, 0, p.stderr)
        tail = [json.loads(x) for x in self.main_log().splitlines()[-3:]]
        self.assertEqual([(x["actor"], x["event"]) for x in tail],
                         [("security-engineer", "requested"), ("infra-ops", "executed"), ("infra-ops", "validated")])

    def auth_hook(self, marker):
        """pre-push that behaves like github without a keychain: refuses unless the App header arrives via GIT_CONFIG_*."""
        self.hooks(self.C, "#!/bin/bash\n"
                   "if [ \"${GIT_CONFIG_KEY_1:-}\" = 'http.https://github.com/.extraheader' ] && "
                   "[[ \"${GIT_CONFIG_VALUE_1:-}\" == 'AUTHORIZATION: basic '?* ]] && [ -z \"${GIT_CONFIG_VALUE_0-x}\" ]; then\n"
                   f"  echo ok >> '{marker}'; exit 0\nfi\n"
                   "echo \"fatal: could not read Username for 'https://github.com': terminal prompts disabled\" >&2\nexit 1\n")

    def test_c6_app_token_route_when_keychain_missing(self):
        marker = self.t / "app-route"
        self.auth_hook(marker)
        p = self.opslog("change", "event", "chg-2026-12-01-001", "executed", "--actor", "infra-ops",
                        env={"OPSLOG_APP_TOKEN_CMD": "echo TOKEN-SECRET-123"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("pushed", p.stdout)
        self.assertTrue(marker.exists())
        self.assertNotIn("TOKEN-SECRET-123", p.stdout + p.stderr)
        self.assertNotIn("VE9LRU4tU0VDUkVULTEyMw", p.stdout + p.stderr)   # base64 of the token prefix
        self.assertEqual(json.loads(self.main_log().splitlines()[-1])["event"], "executed")

    def test_c6_no_credential_queues_never_drops_then_flush(self):
        marker = self.t / "app-route"
        self.auth_hook(marker)
        env = {"OPSLOG_APP_TOKEN_CMD": "false", "OPSLOG_GH_APP_PLIST": str(self.t / "none.plist")}
        p = self.opslog("change", "event", "chg-2026-12-01-001", "executed", "--actor", "infra-ops", env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("QUEUED", p.stdout)
        self.assertEqual(sh("git", "log", "--oneline", "origin/main..HEAD", cwd=self.C).stdout.count("\n"), 1)
        self.assertNotIn("executed", self.main_log())
        p = self.opslog("flush", env={"OPSLOG_APP_TOKEN_CMD": "echo tok"})   # a credential appears later
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("executed", self.main_log())
        self.assertIn("nothing queued", self.opslog("flush").stdout)

    def test_c6_read_only_run_drains_queue(self):
        marker = self.t / "app-route"
        self.auth_hook(marker)
        env = {"OPSLOG_APP_TOKEN_CMD": "false", "OPSLOG_GH_APP_PLIST": str(self.t / "none.plist")}
        self.opslog("change", "event", "chg-2026-12-01-001", "executed", "--actor", "infra-ops", env=env)
        self.assertNotIn("executed", self.main_log())
        p = self.opslog("change", "list", env={"OPSLOG_APP_TOKEN_CMD": "echo tok"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("executed", self.main_log())

    def test_c6_hook_refusal_is_not_a_credential_problem(self):
        self.hooks(self.C, "#!/bin/bash\necho 'pre-push: BLOCKED' >&2\nexit 1\n")
        p = self.opslog("change", "event", "chg-2026-12-01-001", "executed", "--actor", "infra-ops",
                        env={"OPSLOG_APP_TOKEN_CMD": "echo tok"})
        self.assertEqual(p.returncode, 4, p.stderr)
        self.assertEqual(self.head(self.C), self.head(self.C, "origin/main"))

    def test_behind_on_push_rebuilds_and_retries(self):
        flag = self.t / "raced"
        # the hook simulates another writer pushing between our fetch and our push (first call only)
        script = (f"#!/bin/bash\n[ -e '{flag}' ] && exit 0\n: > '{flag}'\n"
                  f"cd '{self.A}' && git pull -q --ff-only && python3 ops/ops change event chg-2026-12-01-001 "
                  f"executed --actor security-engineer >/dev/null && git commit -qam race && git push -q origin main\nexit 0\n")
        self.hooks(self.C, script)
        p = self.opslog("change", "event", "chg-2026-12-01-001", "validated", "--actor", "infra-ops", env=GENV_A)
        self.assertEqual(p.returncode, 0, p.stderr)
        tail = [json.loads(x)["event"] for x in self.main_log().splitlines()[-2:]]
        self.assertEqual(tail, ["executed", "validated"])

    def test_same_id_taken_meanwhile_is_renumbered(self):
        # tsk-2026-12-20-148: two writers allocate the same id; the loser is renumbered before the retry, no stop.
        flag = self.t / "raced"
        script = (f"#!/bin/bash\n[ -e '{flag}' ] && exit 0\n: > '{flag}'\n"
                  f"cd '{self.A}' && git pull -q --ff-only && python3 ops/ops change new test.res low --actor "
                  f"security-engineer --summary scan >/dev/null && git commit -qam race && git push -q origin main\nexit 0\n")
        self.hooks(self.C, script)
        p = self.opslog("change", "new", "test.res", "low", "--actor", "infra-ops", "--summary", "mine", env=GENV_A)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("RENUMBERED", p.stderr)
        self.assertIn(f"chg-{TODAY}-002", p.stdout)
        log = self.main_log()
        self.assertEqual(log.count(f'"chg-{TODAY}-001"'), 1)   # the winner's line, untouched
        self.assertEqual(log.count(f'"chg-{TODAY}-002"'), 1)   # ours, renumbered
        recs = [json.loads(x) for x in log.splitlines()]
        self.assertEqual([r["actor"] for r in recs if r["chg"].endswith("-002") and r["chg"].startswith("chg-" + TODAY)],
                         ["infra-ops"])
        self.assertEqual(len({(r["chg"], r["event"]) for r in recs}), len(recs))


GENV_A = {k: v for k, v in GENV.items() if k != "GIT_CONFIG_GLOBAL"}


class TestScanRebuild(Base):
    def setUp(self):
        super().setUp()
        os.environ.setdefault("DATA_DIR", str(self.t / "data"))
        sys.path.insert(0, str(SCRIPTS))
        try:
            import ops_security_scan as scan   # noqa: E402
        except Exception as e:  # noqa: BLE001
            self.skipTest(f"scan module not importable here: {type(e).__name__}")
        self.scan = scan

    def test_timeout_above_guard_fetch(self):
        self.assertGreaterEqual(self.scan.NEW_ID_TIMEOUT, 90)

    def test_rebuild_after_reject_keeps_redaction(self):
        X = self.clone("X")
        f = X / "ops/changes.jsonl"
        f.write_text(f.read_text() + line("chg-2026-12-01-001", "validated"))
        sh("git", "commit", "-qam", "scan", cwd=X)
        def redact(repo):
            g = repo / "ops/changes.jsonl"
            g.write_text(g.read_text().replace("UNREDACTED-MARKER", "<withheld>") + line("chg-2026-12-01-003"))
        self.a_push(mutate=redact)
        self.assertNotEqual(sh("git", "push", "-q", "origin", "main", cwd=X, check=False).returncode, 0)
        before = self.main_log()
        why = self.scan.rebuild_on_remote(X, str(self.origin), "main", dict(os.environ, **GENV))
        self.assertEqual(why, "")
        sh("git", "push", "-q", "origin", "HEAD:main", cwd=X)
        after = self.main_log()
        self.assertEqual(after, before + line("chg-2026-12-01-001", "validated"))
        self.assertNotIn("UNREDACTED-MARKER", after)

    def test_rebuild_refuses_taken_id(self):
        X = self.clone("X")
        f = X / "ops/changes.jsonl"
        f.write_text(f.read_text() + line("chg-2026-12-01-009"))
        sh("git", "commit", "-qam", "scan", cwd=X)
        self.a_push(mutate=lambda r: (r / "ops/changes.jsonl").write_text(
            (r / "ops/changes.jsonl").read_text() + line("chg-2026-12-01-009", summary="other")))
        why = self.scan.rebuild_on_remote(X, str(self.origin), "main", dict(os.environ, **GENV))
        self.assertIn("taken on main", why)


class TestDrainSpool(Base):
    """drain-spool (2026-12-07): unattended Mini writers -> spool -> main. Never touches a real remote or spool."""

    def setUp(self):
        super().setUp()
        self.spool = self.t / "spool"
        self.sf = self.spool / "ops/changes.jsonl"
        self.sf.parent.mkdir(parents=True)
        self.sf.write_text("")

    def drain(self, *a):
        return self.opslog("drain-spool", *a, env={"OPSLOG_SPOOL": str(self.spool)})

    def files(self, prefix):
        return sorted(n for n in os.listdir(self.sf.parent) if n.startswith(prefix))

    def test_empty_spool_without_worktree_is_silent(self):
        p = self.opslog("drain-spool", env={"OPSLOG_WT": str(self.t / "no-worktree"), "OPSLOG_SPOOL": str(self.spool)})
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))

    def test_empty_spool_never_fetched_origin_is_silent(self):
        sh("git", "update-ref", "-d", "refs/remotes/origin/main", cwd=self.C)
        p = self.drain()
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))

    def test_happy_dedupe_bot_and_move(self):
        on_main = line("chg-2026-12-01-001")                                   # already on main: skipped
        a = line("chg-2026-12-01-001", "executed", step="waker", jobs=1)
        b = line("chg-2026-12-01-002", "validated", step="team-trash")
        self.sf.write_text(on_main + a + a + b)                                # a twice: deduped in the batch
        p = self.drain()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(self.main_log().endswith(line("chg-2026-12-01-002", summary="UNREDACTED-MARKER") + a + b))
        self.assertEqual(self.main_log().count(a), 1)
        who = sh("git", "log", "-1", "--format=%an|%s", "main", cwd=self.origin).stdout.strip()
        self.assertTrue(who.startswith("Atlas ops-log|ops(log): drain-spool 2 line(s)"), who)
        self.assertTrue(self.sf.exists())                                      # the waker needs the path
        self.assertEqual(self.sf.read_text(), "")
        self.assertEqual(self.files("pending-"), [])
        self.assertEqual(len(self.files("drained-")), 1)
        self.assertEqual(self.head(self.C), self.head(self.C, "origin/main"))

    def test_idempotent_rerun(self):
        a = line("chg-2026-12-01-001", "executed", step="waker")
        self.sf.write_text(a)
        self.assertEqual(self.drain().returncode, 0)
        main1 = self.head(self.origin, "main")
        p = self.drain()                                                       # empty spool: nothing at all
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))
        self.sf.write_text(a)                                                  # same line again: no commit
        p = self.drain()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.head(self.origin, "main"), main1)
        self.assertEqual(self.main_log().count(a), 1)
        self.assertEqual(len(self.files("drained-")), 2)

    def test_dry_run_writes_nothing(self):
        a = line("chg-2026-12-01-001", "executed", step="waker")
        self.sf.write_text(a)
        main1 = self.head(self.origin, "main")
        p = self.drain("--dry-run")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("DRY-RUN: 1 spool line(s), 1 new", p.stdout)
        self.assertEqual(self.sf.read_text(), a)
        self.assertEqual(self.files("pending-") + self.files("drained-"), [])
        self.assertEqual(self.head(self.origin, "main"), main1)

    def test_unknown_id_kept(self):
        self.sf.write_text(line("chg-2026-12-01-777", "executed"))
        main1 = self.head(self.origin, "main")
        p = self.drain()
        self.assertEqual(p.returncode, 6, p.stderr)
        self.assertEqual(self.head(self.origin, "main"), main1)
        self.assertEqual(len(self.files("pending-")), 1)                       # kept for the next run / a human
        self.assertEqual(self.sf.read_text(), "")

    def test_not_json_and_no_actor_kept(self):
        self.sf.write_text("not json\n")
        self.assertEqual(self.drain().returncode, 6)
        os.replace(self.sf.parent / self.files("pending-")[0], self.t / "bad1")
        r = json.loads(line("chg-2026-12-01-001", "executed"))
        r.pop("actor")
        self.sf.write_text(json.dumps(r) + "\n")
        self.assertEqual(self.drain().returncode, 7)
        self.assertEqual(len(self.files("pending-")), 1)

    def test_secret_refused_kept(self):
        fake = SAMPLE_KEY
        self.sf.write_text(line("chg-2026-12-01-001", "executed", api_key=fake))
        main1 = self.head(self.origin, "main")
        p = self.drain()
        self.assertEqual(p.returncode, 5, p.stderr)
        self.assertNotIn(fake, p.stderr + p.stdout)
        self.assertEqual(self.head(self.origin, "main"), main1)
        self.assertEqual(len(self.files("pending-")), 1)
        self.assertEqual(sh("git", "status", "--porcelain", cwd=self.C).stdout.strip(), "")

    def test_term_fence_fails_closed(self):
        self.sf.write_text(line("chg-2026-12-01-001", "executed", step="waker"))
        main1 = self.head(self.origin, "main")
        p = self.opslog("drain-spool", env={"OPSLOG_SPOOL": str(self.spool), "OPS_LINT_TEST": "1",
                                            "OPS_LINT_FAMILY_LIST": str(self.t / "missing-list")})
        self.assertEqual(p.returncode, 5, p.stderr)
        self.assertIn("term fence refused", p.stderr)
        self.assertEqual(self.head(self.origin, "main"), main1)
        self.assertEqual(len(self.files("pending-")), 1)

    def test_hook_refusal_kept_commit_dropped(self):
        self.hooks(self.C, "#!/bin/bash\necho 'pre-push: BLOCKED' >&2\nexit 1\n")
        self.sf.write_text(line("chg-2026-12-01-001", "executed", step="waker"))
        main1 = self.head(self.origin, "main")
        p = self.drain()
        self.assertEqual(p.returncode, 4, p.stderr)
        self.assertEqual(self.head(self.origin, "main"), main1)
        self.assertEqual(self.head(self.C), self.head(self.C, "origin/main"))
        self.assertEqual(len(self.files("pending-")), 1)
        self.hooks(self.C, None)                                               # hook fixed: next run drains it
        p = self.drain()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.files("pending-"), [])

    def test_verifier_record_drained_and_resend_deduped(self):
        # wq-368: the shape the root verifier v3 writes (json.dumps sort_keys, default separators), sent twice.
        ev = {"actor": "user", "chg": "chg-2026-12-01-002", "event": "approved",
              "payload": {"approved_by": "user", "scope": "this_change_only", "method": "ssh-sig", "nonce": "0" * 32,
                          "proposal_sha256": "1" * 64, "approval_sha256": "2" * 64, "signer_key": "SHA256:test",
                          "sk_flags": 5, "uv_set": True,
                          "authority": "grant record at /usr/local/var/atlas-approval/granted/x.json \u2014 this log "
                                       "line is a RECORD, not the authority"},
              "resource": "", "risk": "", "ts": "2026-12-07T00:00:00Z"}
        rec = json.dumps(ev, sort_keys=True) + "\n"
        self.sf.write_text(rec + rec)
        p = self.drain()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.main_log().count(rec), 1)
        main1 = self.head(self.origin, "main")
        self.sf.write_text(rec)                                                # outbox re-send after a drain
        self.assertEqual(self.drain().returncode, 0)
        self.assertEqual(self.head(self.origin, "main"), main1)

    def test_symlinked_or_foreign_spool_stops(self):
        other = self.t / "other.jsonl"
        other.write_text(line("chg-2026-12-01-001", "executed", step="x"))
        os.replace(self.sf, self.t / "spool-real")
        os.symlink(other, self.sf)
        main1 = self.head(self.origin, "main")
        p = self.drain()
        self.assertEqual(p.returncode, 6, p.stderr)
        self.assertIn("not a regular file owned by this user", p.stderr)
        self.assertEqual(self.head(self.origin, "main"), main1)
        os.replace(self.sf, self.t / "old-link")
        os.replace(self.t / "spool-real", self.sf)
        os.symlink(other, self.sf.parent / "pending-20261207T000000000000Z.jsonl")
        self.assertEqual(self.drain().returncode, 6)
        self.assertEqual(self.head(self.origin, "main"), main1)

    def test_offline_kept_then_drained(self):
        sh("git", "remote", "set-url", "origin", str(self.t / "nowhere.git"), cwd=self.C)
        a = line("chg-2026-12-01-001", "executed", step="waker")
        self.sf.write_text(a)
        p = self.drain()
        self.assertEqual(p.returncode, 4, p.stderr)
        self.assertEqual(len(self.files("pending-")), 1)
        b = line("chg-2026-12-01-002", "executed", step="team-trash")
        self.sf.write_text(b)                                                  # more lines meanwhile
        sh("git", "remote", "set-url", "origin", str(self.origin), cwd=self.C)
        self.a_push(new=True)                                                  # and main moved
        p = self.drain()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(self.main_log().endswith(a + b))
        self.assertEqual(self.files("pending-"), [])


    def test_empty_spool_pushes_queued_commits(self):
        nowhere = str(self.t / "nowhere.git")
        sh("git", "remote", "set-url", "origin", nowhere, cwd=self.C)
        p = self.opslog("change", "event", "chg-2026-12-01-001", "executed", "--actor", "infra-ops")
        self.assertIn("QUEUED", p.stdout)
        p = self.drain()                                                       # still offline: stays queued
        self.assertEqual(p.returncode, 4, p.stderr)
        sh("git", "remote", "set-url", "origin", str(self.origin), cwd=self.C)
        self.a_push(new=True)
        p = self.drain()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.main_log().count('"executed"'), 1)
        sh("git", "remote", "set-url", "origin", nowhere, cwd=self.C)          # no queue: any fetch would show
        p = self.drain()
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))


    def nopush(self):
        return self.opslog("drain-spool", env={"OPSLOG_SPOOL": str(self.spool), "OPSLOG_NOPUSH": "1"})

    def test_nopush_commits_only_and_keeps_the_spool(self):
        a = line("chg-2026-12-01-001", "executed", step="waker")
        self.sf.write_text(a)
        before = self.main_log()
        p = self.nopush()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("OPSLOG_NOPUSH", p.stdout)
        self.assertEqual(self.main_log(), before)
        self.assertIn(a, (self.C / "ops/changes.jsonl").read_text())
        self.assertEqual(len(self.files("pending-")), 1)
        self.assertEqual(self.files("drained-"), [])
        log = (self.C / "ops/changes.jsonl").read_text()
        self.assertEqual(self.nopush().returncode, 0)                          # again: nothing added
        self.assertEqual((self.C / "ops/changes.jsonl").read_text(), log)
        ahead = sh("git", "rev-list", "--count", "origin/main..HEAD", cwd=self.C).stdout.strip()
        self.assertEqual(ahead, "1")                                           # still the one local commit
        self.assertEqual((self.C / "ops/changes.jsonl").read_text().count(a), 1)

    def test_nopush_then_drain_writes_each_line_once(self):
        a = line("chg-2026-12-01-001", "executed", step="waker")
        b = line("chg-2026-12-01-002", "validated", step="team-trash")
        self.sf.write_text(a)
        self.assertEqual(self.nopush().returncode, 0)
        self.a_push(new=True)                                                  # main moves in between
        with open(self.sf, "a") as fh:
            fh.write(a + b)                                                    # a re-sent, b new
        self.assertEqual(self.nopush().returncode, 0)
        self.assertNotIn(a, self.main_log())
        p = self.drain()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((self.main_log().count(a), self.main_log().count(b)), (1, 1))
        self.assertEqual(self.files("pending-"), [])
        self.assertEqual(self.head(self.C), self.head(self.C, "origin/main"))
        self.assertEqual(self.drain().returncode, 0)
        self.assertEqual((self.main_log().count(a), self.main_log().count(b)), (1, 1))

    def test_nopush_empty_spool_leaves_the_queue(self):
        p = self.opslog("change", "event", "chg-2026-12-01-001", "executed", "--actor", "infra-ops",
                        env={"OPSLOG_NOPUSH": "1"})
        self.assertIn("QUEUED", p.stdout)
        before, head = self.main_log(), self.head(self.C)
        p = self.nopush()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((self.main_log(), self.head(self.C)), (before, head))
        self.assertEqual(self.drain().returncode, 0)                           # without the flag it goes out
        self.assertEqual(self.main_log().count('"executed"'), 1)


class TestOffline(Base):
    """Offline numbers (800-899) and a remote that is gone, hangs or comes back."""
    NEW = ("change", "new", "test.res", "low", "--actor", "infra-ops", "--summary", "offline work")

    def remote(self, url):
        sh("git", "remote", "set-url", "origin", str(url), cwd=self.C)

    def hang(self):
        """An ssh remote whose ssh never answers; returns the env that selects it."""
        fake = self.t / "hang.sh"
        fake.write_text(f"#!/bin/bash\necho $$ >> '{self.t}/hang.pids'\nexec sleep 600\n")
        fake.chmod(0o755)
        self.remote("ssh://git@forge.invalid/x.git")
        return {"GIT_SSH_COMMAND": str(fake), "OPSLOG_NET_TIMEOUT": "2"}

    def today(self, log=None):
        return [json.loads(x)["chg"][-3:] for x in (log or self.main_log()).splitlines() if f"chg-{TODAY}" in x]

    def test_remote_gone_new_event_then_back(self):
        self.remote(self.t / "nowhere.git")
        for want in ("800", "801"):
            p = self.opslog(*self.NEW)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn(f"chg-{TODAY}-{want}", p.stdout)
        p = self.opslog("change", "event", f"chg-{TODAY}-800", "executed", "--actor", "infra-ops")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.today(), [])
        self.a_push(new=True)                       # meanwhile another writer goes on online
        self.remote(self.origin)
        p = self.opslog("flush")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.today(), ["001", "800", "801", "800"])
        p = self.opslog(*self.NEW)                  # the online series ignores the offline numbers
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.today()[-1], "002")

    def test_remote_hangs_is_offline(self):
        slow = self.hang()
        t0 = dt.datetime.now()
        p = self.opslog(*self.NEW, env=slow)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        self.assertIn("treated as offline", p.stderr)
        self.assertIn(f"chg-{TODAY}-800", p.stdout)
        self.assertLess((dt.datetime.now() - t0).total_seconds(), 60)
        for pid in (self.t / "hang.pids").read_text().split():      # nothing left behind
            self.assertNotEqual(subprocess.run(["kill", "-0", pid], capture_output=True).returncode, 0)
        self.assertEqual(list((self.C / ".git").rglob("*.lock")), [])
        self.remote(self.origin)
        p = self.opslog("flush")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.today(), ["800"])

    def test_push_hangs_is_queued(self):
        self.hooks(self.C, "#!/bin/bash\nexec sleep 600\n")
        p = self.opslog("change", "event", "chg-2026-12-01-001", "executed", "--actor", "infra-ops",
                        env={"OPSLOG_NET_TIMEOUT": "4"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("QUEUED", p.stdout)
        self.hooks(self.C, None)
        p = self.opslog("flush")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.main_log().count('"executed"'), 1)

    def test_spool_kept_when_remote_hangs(self):
        spool = self.t / "spool/ops/changes.jsonl"
        spool.parent.mkdir(parents=True)
        spool.write_text(line("chg-2026-12-01-001", "executed"))
        p = self.opslog("drain-spool", env={**self.hang(), "OPSLOG_SPOOL": str(self.t / "spool")})
        self.assertEqual(p.returncode, 4, p.stderr)
        self.remote(self.origin)
        p = self.opslog("drain-spool", env={"OPSLOG_SPOOL": str(self.t / "spool")})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.main_log().count('"executed"'), 1)

    def test_landed_push_is_not_doubled(self):
        # a push that timed out lands while the next run pushes its rebuilt copy of the same lines
        self.assertEqual(self.opslog(*self.NEW, env={"OPSLOG_NOPUSH": "1"}).returncode, 0)
        old, flag = self.head(self.C), self.t / "landed"
        sh("git", "fetch", "-q", str(self.C), "HEAD", cwd=self.A)      # A delivers it: C has not seen it land
        self.hooks(self.C, f"#!/bin/bash\n[ -e '{flag}' ] && exit 0\n: > '{flag}'\n"
                           f"git -C '{self.A}' push -q origin {old}:refs/heads/main\n")
        p = self.opslog("change", "event", f"chg-{TODAY}-001", "executed", "--actor", "infra-ops")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(flag.exists())
        self.assertNotIn("RENUMBERED", p.stderr)
        self.assertEqual(self.today(), ["001", "001"])
        self.assertEqual([json.loads(x)["event"] for x in self.main_log().splitlines()[-2:]], ["requested", "executed"])

    def test_equal_lines_survive_landed_check(self):
        seen = line("chg-2026-12-01-001")                       # also in the base: a legitimate repeat
        a = line("chg-2026-12-01-001", "executed", step="x")
        f = self.C / "ops/changes.jsonl"
        f.write_text(f.read_text() + seen + a + a)
        sh("git", "commit", "-qam", "queued", cwd=self.C)
        self.a_push(mutate=lambda r: (r / "ops/changes.jsonl").write_text(
            (r / "ops/changes.jsonl").read_text() + a))         # one copy landed
        p = self.opslog("flush")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((self.main_log().count(seen), self.main_log().count(a)), (2, 2))

    def test_offline_number_taken_is_renumbered_in_series(self):
        self.remote(self.t / "nowhere.git")
        self.assertEqual(self.opslog(*self.NEW).returncode, 0)
        self.a_push(mutate=lambda r: (r / "ops/changes.jsonl").write_text(
            (r / "ops/changes.jsonl").read_text() + line(f"chg-{TODAY}-800") + line(f"chg-{TODAY}-926")))
        self.remote(self.origin)
        p = self.opslog("flush")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f"RENUMBERED to chg-{TODAY}-801", p.stderr)
        self.assertEqual(self.today(), ["800", "926", "801"])
        self.assertEqual(self.opslog(*self.NEW).returncode, 0)
        self.assertEqual(self.today()[-1], "927")   # real 9xx numbers keep counting

    def test_series_edges(self):
        def seed(n):
            return lambda r: (r / "ops/changes.jsonl").write_text(
                (r / "ops/changes.jsonl").read_text() + line(f"chg-{TODAY}-{n}"))
        self.a_push(mutate=seed(799))
        self.assertEqual(self.opslog(*self.NEW).returncode, 0)
        self.assertEqual(self.today(), ["799", "900"])              # online steps over 800-899
        self.a_push(mutate=seed(899))
        self.assertEqual(self.opslog("flush").returncode, 0)
        self.remote(self.t / "nowhere.git")
        p = self.opslog(*self.NEW)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("used up", p.stderr)

    def test_ssh_limits(self):
        shim = self.t / "bin/ssh"
        shim.parent.mkdir()
        shim.write_text(f"#!/bin/bash\necho \"$*\" >> '{self.t}/ssh.args'\nexit 255\n")
        shim.chmod(0o755)
        self.remote("ssh://git@forge.invalid/x.git")
        sh("git", "config", "core.sshCommand", f"{shim} -i /nokey", cwd=self.C)
        p = self.opslog(*self.NEW)
        self.assertEqual(p.returncode, 0, p.stderr)
        args = (self.t / "ssh.args").read_text()
        self.assertIn("-i /nokey -o ConnectTimeout=10", args)


class DataDirBase(Base):
    """Code from one checkout, logs and cmdb from another repo."""

    def setUp(self):
        super().setUp()
        self.code_head = self.head(self.C)
        self.data_origin = self.t / "data.git"
        sh("git", "init", "-q", "--bare", "-b", "main", str(self.data_origin))
        seed = self.t / "dseed"
        sh("git", "init", "-q", "-b", "main", str(seed))
        (seed / "ops").mkdir()
        shutil.copy2(TEST_CMDB, seed / "ops/cmdb.yaml")
        (seed / "ops/changes.jsonl").write_text(line("chg-2026-12-02-001"))
        (seed / "ops/incidents.jsonl").write_text("")
        sh("git", "add", "-A", cwd=seed)
        sh("git", "commit", "-qm", "seed", cwd=seed)
        sh("git", "push", "-q", str(self.data_origin), "main", cwd=seed)
        self.D = self.t / "D"
        sh("git", "clone", "-q", str(self.data_origin), str(self.D))
        sh("git", "checkout", "-q", "--detach", "origin/main", cwd=self.D)
        sh("git", "config", "user.email", "t@t.invalid", cwd=self.D)
        self.hooks(self.D, None)
        self.dd = {"OPS_DATA_DIR": str(self.D / "ops")}

    def data_log(self):
        return sh("git", "show", "main:ops/changes.jsonl", cwd=self.data_origin).stdout


class TestDataDir(DataDirBase):
    def test_writes_only_the_data_repo(self):
        before = self.main_log()
        p = self.opslog("change", "new", "test.res", "low", "--actor", "infra-ops", "--summary", "x", env=self.dd)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f"chg-{TODAY}-001", self.data_log())
        self.assertEqual(self.main_log(), before)
        self.assertEqual(self.head(self.C), self.code_head)
        self.assertEqual(sh("git", "status", "--porcelain", "-uno", cwd=self.C).stdout, "")
        p = self.opslog("change", "show", "chg-2026-12-02-001", env=self.dd)     # reads follow too
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_spool_drains_to_the_data_repo(self):
        spool = self.t / "spool/ops/changes.jsonl"
        spool.parent.mkdir(parents=True)
        spool.write_text(line("chg-2026-12-02-001", "executed"))
        p = self.opslog("drain-spool", env={**self.dd, "OPSLOG_SPOOL": str(self.t / "spool")})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('"executed"', self.data_log())

    def test_wrong_data_dir_stops(self):
        for bad in (self.D, self.t / "missing/ops"):
            p = self.opslog("change", "list", env={"OPS_DATA_DIR": str(bad)})
            self.assertEqual(p.returncode, 2, p.stderr)
            self.assertIn("OPS_DATA_DIR", p.stderr)


class TestReadCopy(DataDirBase):
    """OPS_READ_COPY: plain files outside git for readers with a fixed path, while the logs live in the data repo."""

    def setUp(self):
        super().setUp()
        self.plain, self.second = self.t / "plain/ops", self.t / "second/ops"        # outside git
        self.plain.mkdir(parents=True)
        self.second.mkdir(parents=True)
        self.rc = {**self.dd, "OPS_READ_COPY": f"{self.second}:{self.plain}", "OPSLOG_SPOOL": str(self.t / "spool")}

    def new(self, env=None):
        return self.opslog("change", "new", "test.res", "low", "--actor", "infra-ops", "--summary", "x",
                           env=env or self.rc)

    def other_writer(self, text, drop=None):
        d = self.t / "other"
        sh("git", "clone", "-q", str(self.data_origin), str(d))
        with open(d / "ops/changes.jsonl", "a") as fh:
            fh.write(text)
        if drop:
            sh("git", "rm", "-q", drop, cwd=d)
        sh("git", "commit", "-qam", "other", cwd=d)
        sh("git", "push", "-q", "origin", "main", cwd=d)

    def test_write_refreshes_all_copies(self):
        p = self.new()
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        for d in (self.second, self.plain):
            self.assertEqual((d / "changes.jsonl").read_text(), self.data_log())
            self.assertEqual((d / "incidents.jsonl").read_text(), "")
            self.assertEqual((d / "cmdb.yaml").read_text(), TEST_CMDB.read_text())
            for n in NAMES:
                st = os.lstat(d / n)
                self.assertTrue(stat.S_ISREG(st.st_mode))
                self.assertEqual(stat.S_IMODE(st.st_mode), 0o444)
            self.assertEqual([n for n in os.listdir(d) if n.startswith(".opslog-copy-")], [])

    def test_stamp_only_after_a_fetching_drain(self):
        self.assertEqual(self.new().returncode, 0)
        self.assertFalse((self.plain / ".read-copy-ok").exists())              # a plain write fetched nothing
        p = self.opslog("drain-spool", env=self.rc)
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        self.assertTrue((self.plain / ".read-copy-ok").is_file())
        self.assertTrue((self.second / ".read-copy-ok").is_file())

    def test_no_stamp_when_the_remote_is_gone(self):
        os.replace(self.data_origin, self.t / "gone.git")
        self.assertNotEqual(self.opslog("drain-spool", env=self.rc).returncode, 0)
        self.assertFalse((self.plain / ".read-copy-ok").exists())

    def test_off_by_default(self):
        self.assertEqual(self.new(env=self.dd).returncode, 0)
        self.assertEqual(os.listdir(self.plain), [])

    def test_empty_drain_brings_lines_of_other_writers(self):
        self.other_writer(line("chg-2026-12-02-009"))
        p = self.opslog("drain-spool", env=self.rc)
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        self.assertIn("chg-2026-12-02-009", (self.plain / "changes.jsonl").read_text())
        m = os.stat(self.plain / "changes.jsonl").st_mtime_ns
        self.assertEqual(self.opslog("drain-spool", env=self.rc).returncode, 0)
        self.assertEqual(os.stat(self.plain / "changes.jsonl").st_mtime_ns, m)       # unchanged: not rewritten

    def test_offline_copy_holds_the_queued_line(self):
        os.replace(self.data_origin, self.t / "gone.git")
        p = self.new()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f"chg-{TODAY}-800", (self.plain / "changes.jsonl").read_text())
        p = self.opslog("drain-spool", env=self.rc)
        self.assertNotEqual(p.returncode, 0)                                         # says it is not fresh
        self.assertIn(f"chg-{TODAY}-800", (self.plain / "changes.jsonl").read_text())

    def refused(self, target):
        """Only the copy in target is refused: the line is recorded and the copy outside git is fresh."""
        before = {n: (target / n).read_text() for n in NAMES if (target / n).exists()}
        env = {**self.rc, "OPS_READ_COPY": f"{target}:{self.plain}"}
        p = self.new(env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("lies in the git checkout", p.stderr)
        self.assertEqual({n: (target / n).read_text() for n in NAMES if (target / n).exists()}, before)
        self.assertEqual((self.plain / "changes.jsonl").read_text(), self.data_log())
        self.assertEqual(self.opslog("drain-spool", env=env).returncode, 8)

    def test_code_checkout_is_refused_and_still_updates(self):
        R = self.clone("R")
        for n in NAMES:
            sh("git", "update-index", "--skip-worktree", f"ops/{n}", cwd=R)          # hidden from git status
        self.refused(R / "ops")
        self.a_push(new=True)                                                        # main gets another log line
        sh("git", "pull", "-q", "--ff-only", cwd=R)
        sh("git", "rm", "-q", *(f"ops/{n}" for n in NAMES), cwd=self.A)              # main drops the files
        sh("git", "commit", "-qm", "drop", cwd=self.A)
        sh("git", "push", "-q", "origin", "main", cwd=self.A)
        sh("git", "pull", "-q", "--ff-only", cwd=R)
        self.assertEqual(self.head(R), self.head(self.origin, "main"))

    def test_ignored_path_in_a_checkout_is_refused(self):
        R = self.clone("R")
        sh("git", "rm", "-q", "--cached", *(f"ops/{n}" for n in NAMES), cwd=R)
        (R / ".gitignore").write_text("".join(f"/ops/{n}\n" for n in NAMES))
        self.refused(R / "ops")

    def test_symlink_into_a_checkout_and_broken_worktree_are_refused(self):
        (self.t / "link").mkdir()
        os.symlink(self.clone("R") / "ops", self.t / "link/ops")
        self.refused(self.t / "link/ops")
        w = self.t / "worktree"
        (w / "ops").mkdir(parents=True)
        (w / ".git").write_text(f"gitdir: {self.t}/gone\n")
        self.refused(w / "ops")

    def test_old_temp_files_are_removed(self):
        old, busy = self.plain / ".opslog-copy-old", self.plain / ".opslog-copy-busy"
        old.write_text("x")
        busy.write_text("x")
        os.utime(old, (1, 1))
        self.assertEqual(self.new().stderr, "")
        self.assertFalse(old.exists())
        self.assertTrue(busy.exists())                                               # maybe another run's

    def test_temp_file_is_ignored_by_git(self):
        repo = self.t / "ign"
        sh("git", "init", "-q", str(repo))
        shutil.copy2(ROOT / ".gitignore", repo / ".gitignore")
        (repo / "ops").mkdir()
        (repo / "ops/.opslog-copy-abc").write_text("x")
        sh("git", "add", "-A", cwd=repo)
        self.assertEqual(sh("git", "ls-files", cwd=repo).stdout, ".gitignore\n")

    def test_git_trouble_keeps_the_exit_code(self):
        spec = importlib.util.spec_from_file_location("opslog_under_test", ROOT / "hack/ops/opslog.py")
        mod = importlib.util.module_from_spec(spec)
        with mock.patch.dict(os.environ, {**self.rc, "OPSLOG_WT": str(self.C)}):
            spec.loader.exec_module(mod)
        real = subprocess.run
        for exc in (subprocess.TimeoutExpired("git", 120), OSError("no git")):
            def fails(on):
                return lambda a, *r, **k: (_ for _ in ()).throw(exc) if on in a else real(a, *r, **k)
            for args, on, codes in ((["change", "new"], "show", {0: 0, 4: 4}),
                                    (["drain-spool"], "show", {0: 8, 4: 4}),
                                    (["drain-spool"], "status", {0: 8, 4: 4})):      # the refresh before the copy
                for rc, want in codes.items():
                    err = io.StringIO()
                    with self.subTest(exc=type(exc).__name__, args=args, on=on, rc=rc), \
                            mock.patch.object(mod, "run_command", return_value=rc), \
                            mock.patch.object(mod.subprocess, "run", fails(on)), \
                            mock.patch.object(sys, "argv", ["opslog", *args]), contextlib.redirect_stderr(err):
                        self.assertEqual(mod.main(), want)
                        self.assertIn("READ COPY NOT REFRESHED", err.getvalue())

    def test_symlink_is_replaced_not_followed(self):
        victim = self.t / "victim"
        victim.write_text("keep")
        os.symlink(victim, self.plain / "changes.jsonl")
        self.assertEqual(self.new().stderr, "")
        self.assertEqual(victim.read_text(), "keep")
        self.assertFalse((self.plain / "changes.jsonl").is_symlink())

    def test_missing_source_keeps_the_old_copy(self):
        self.assertEqual(self.new().returncode, 0)
        self.other_writer("", drop="ops/cmdb.yaml")
        p = self.opslog("change", "list", env=self.rc)
        self.assertIn("ops/cmdb.yaml is not in the data checkout", p.stderr)
        self.assertEqual((self.plain / "cmdb.yaml").read_text(), TEST_CMDB.read_text())

    def test_wrong_setup_copies_nothing(self):
        before = (self.D / "ops/changes.jsonl").read_text()
        for env in ({"OPS_READ_COPY": str(self.plain)},                              # no data checkout
                    {**self.dd, "OPS_READ_COPY": str(self.D / "ops")},               # onto itself
                    {**self.dd, "OPS_READ_COPY": str(self.plain.parent)}):           # not an ops/ directory
            p = self.opslog("change", "list", env=env)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("READ COPY NOT REFRESHED", p.stderr)
        self.assertEqual(os.listdir(self.plain), [])
        self.assertEqual((self.D / "ops/changes.jsonl").read_text(), before)
        self.assertTrue(os.access(self.D / "ops/changes.jsonl", os.W_OK))


if __name__ == "__main__":
    unittest.main()
