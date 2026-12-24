#!/usr/bin/env python3
"""Tests for forge-deploy-key-push.py (chg-2026-11-13-002 L3/L4, Argus C2: ff accepted; non-ff, delete, tag and a
protected pattern refused locally; one change-log line per push).

Local bare repos only: never the forge, never a real key (the key file is a dummy and the fingerprint is stubbed).
Run: python3 -I hack/ops/forge-push/tests/test_forge_push.py
"""
from __future__ import annotations

import base64
import bz2
import contextlib
import gzip
import hashlib
import importlib.util
import io
import json
import lzma
import os
import pathlib
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
import zlib
from types import SimpleNamespace
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = pathlib.Path(os.environ.get("FORGE_PUSH_PATH", HERE.parent / "forge-deploy-key-push.py"))  # old build: red check
REPO_ROOT = HERE.parents[3]
spec = importlib.util.spec_from_file_location("fpush", SCRIPT)
fp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fp)

G = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "init.defaultBranch=main",
     "-c", "commit.gpgsign=false"]
FP = "SHA256:testfingerprintnotarealkey"
RULES_T1 = [  # cluster-wires as measured 2026-11-27: P1 rules created 19-11, T1 "**" created 27-11 (newest)
    {"name": "main", "can_push": True, "enable_whitelist": True, "whitelist_deploy_keys": True, "created": 1795089983, "id": 13},
    {"name": "runner/**", "can_push": True, "enable_whitelist": True, "whitelist_deploy_keys": False, "created": 1795089983, "id": 14},
    {"name": "**", "can_push": True, "enable_whitelist": True, "whitelist_deploy_keys": False, "created": 1795779384, "id": 44},
]
FAKE_FILTER = '''
import os
class FenceError(RuntimeError):
    pass
def load_terms(path):
    if not path or not os.path.isfile(path):
        raise FenceError("no terms")
    return {"x"}
def hits(text, terms):
    return "ZORBACLIENT" in text
'''


def sh(*a, cwd=None):
    return subprocess.run(list(a), cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


DEPLOY_KEYS = [  # the flux-ro read key on another repo, and our write key 99 (deploy_key 7) on the target
    {"deploy_key_id": 5, "public_key_id": 6, "repo_id": 1, "repo": "vdhict/cluster-wires", "mode": 1},
    {"deploy_key_id": 7, "public_key_id": 99, "repo_id": 2, "repo": "vdhict/target", "mode": 2},
]


class LocalForge(fp.Forge):
    rules_value = RULES_T1
    keys_value = DEPLOY_KEYS

    def deploy_keys(self):
        return self.keys_value

    def url(self, repo):
        return str(self.reg["_local"][repo])

    def env(self):
        return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

    def rules(self, repo):
        return self.rules_value

    def readback(self, repo, branch, method):
        out = sh("git", "ls-remote", self.url(repo), "refs/heads/" + branch).split()
        return out[0] if out else None


class PushBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.t = pathlib.Path(self.tmp.name)
        self.remote = t / "remote.git"
        sh("git", "init", "-q", "--bare", "-b", "main", str(self.remote))
        self.work = t / "work"
        sh(*G, "init", "-q", "-b", "main", str(self.work))
        self.a = self.commit("a")
        sh(*G, "push", "-q", str(self.remote), "main", cwd=self.work)
        self.b = self.commit("b")                                  # ff of a
        sh(*G, "checkout", "-q", "-b", "side", self.a, cwd=self.work)
        self.c = self.commit("c")                                  # diverges from b
        sh(*G, "checkout", "-q", "main", cwd=self.work)
        self.key = t / "forge-test-push"
        self.key.write_text("dummy, not a key\n")
        os.chmod(self.key, 0o600)
        self.reg_path = t / "deploy-keys.json"
        self.reg = {"forge_ssh_host": "forge.invalid", "forge_ssh_port": 22, "control_repo": "VDHICT/control",
                    "keys": [{"repo": "VDHICT/target", "key_file": str(self.key), "status": "active",
                              "public_key_id": 99, "deploy_key_id": 7, "fingerprint": FP,
                              "allow_branches": ["main"], "readback": "push-key"}],
                    "_local": {"VDHICT/target": str(self.remote)}}
        self.reg_path.write_text(json.dumps(self.reg))
        (t / "ops").mkdir()
        shutil.copy(REPO_ROOT / "ops" / "ops", t / "ops" / "ops")
        shutil.copy(REPO_ROOT / "ops" / "privacy_redact.py", t / "ops" / "privacy_redact.py")
        self.changes = t / "ops" / "changes.jsonl"
        (t / "bin").mkdir()
        (t / "bin" / "client_filter.py").write_text(FAKE_FILTER)
        (t / "terms").write_text("fake term file\n")
        # ops/ops lints every event for client/family terms since wq-201 and fails closed without its lists
        # (CI red from 2026-11-30, the pin guard step was skipped behind it). Give the copied CLI synthetic lists.
        (t / "hack" / "git-hooks").mkdir(parents=True)
        (t / "hack" / "git-hooks" / "owner-allow.txt").write_text("zqxownertoken\n")
        (t / "family.txt").write_text("zqxfamilysynthetic\n")
        self.env = mock.patch.dict(os.environ, {"OPS_LINT_TEST": "1", "OPS_LINT_CLIENT_TERMS": str(t / "terms"),
                                                "OPS_LINT_FAMILY_LIST": str(t / "family.txt"),
                                                "OPS_LINT_FILTER_DIR": str(t / "bin")})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.orig = (fp.key_fingerprint, fp.agent_fingerprints, fp.control_probe, fp.scan_gitleaks,
                     getattr(fp, "scan_gitleaks_added", None))
        self.sleep = mock.patch.object(fp.time, "sleep", lambda s: None)
        self.sleep.start()
        fp.key_fingerprint = lambda p: FP
        fp.agent_fingerprints = lambda: ""
        fp.control_probe = lambda forge, reg, gitdir, sha, kid: "refused (key %s)" % kid
        fp.scan_gitleaks = lambda gitdir, opts, n: True
        LocalForge.rules_value = RULES_T1
        LocalForge.keys_value = DEPLOY_KEYS
        fp.scan_gitleaks_added = lambda *a: True

    def tearDown(self):
        self.sleep.stop()
        (fp.key_fingerprint, fp.agent_fingerprints, fp.control_probe, fp.scan_gitleaks,
         fp.scan_gitleaks_added) = self.orig
        self.tmp.cleanup()

    def commit(self, name, body=""):
        (self.work / name).write_text(name + body + "\n")
        sh(*G, "add", name, cwd=self.work)
        sh(*G, "commit", "-q", "-m", "add " + name, cwd=self.work)
        return sh("git", "rev-parse", "HEAD", cwd=self.work)

    def push(self, ref, *extra, chg="chg-2026-11-13-002"):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fp.main([chg, "VDHICT/target", str(self.work), ref, "--key", str(self.key),
                          "--ops-cli", str(self.t / "ops" / "ops"), "--client-filter-bin", str(self.t / "bin"),
                          "--client-terms", str(self.t / "terms"), *extra],
                         forge_factory=LocalForge, registry_path=self.reg_path)
        self.out = buf.getvalue()
        return rc

    def lines(self):
        if not self.changes.exists():
            return []
        return [json.loads(x) for x in self.changes.read_text().splitlines() if x.strip()]

    def remote_main(self):
        return sh("git", "ls-remote", str(self.remote), "refs/heads/main").split()[0]

    def push_default_terms(self, home):
        buf = io.StringIO()
        env = {k: v for k, v in os.environ.items() if k not in ("PKA_CHASE_TERMS_SCAN", "PKA_CHASE_CLIENT_TERMS")}
        env["HOME"] = str(home)
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(buf):
            rc = fp.main(["chg-2026-11-13-002", "VDHICT/target", str(self.work), "main=" + self.b, "--key",
                          str(self.key), "--ops-cli", str(self.t / "ops" / "ops"), "--client-filter-bin",
                          str(self.t / "bin")], forge_factory=LocalForge, registry_path=self.reg_path)
        self.out = buf.getvalue()
        return rc


class PushTests(PushBase):
    # C2: ff accepted, read back, one line
    def test_ff_push_accepted_with_readback_and_one_line(self):
        self.assertEqual(self.push("main=" + self.b), 0, self.out)
        self.assertEqual(self.remote_main(), self.b)
        ls = self.lines()
        self.assertEqual(len(ls), 1)
        p = ls[0]["payload"]
        self.assertEqual((ls[0]["chg"], ls[0]["event"]), ("chg-2026-11-13-002", "executed"))
        self.assertEqual((p["result"], p["readback"], p["old"], p["new"], p["key_fp"], p["public_key_id"]),
                         ("PUSHED", "MATCH", self.a, self.b, FP, 99))
        self.assertEqual((p["checks"]["client_terms"], p["checks"]["gitleaks"]), ("clean", "clean"))
        self.assertNotIn("readback_sql", p)
        self.assertIn("K1a+K1b clean", p["checks"]["inventory"])

    def test_dry_run_does_not_read_back(self):
        self.assertEqual(self.push("main=" + self.b, "--dry-run"), 0, self.out)
        self.assertNotIn("readback", self.lines()[0]["payload"])

    def test_readback_other_commit_is_mismatch(self):
        with mock.patch.object(LocalForge, "readback", lambda *a: self.a), mock.patch.object(fp.time, "sleep"):
            self.assertEqual(self.push("main=" + self.b), 1, self.out)
        self.assertEqual(self.lines()[0]["payload"]["result"], "PUSHED-READBACK-MISMATCH")

    # K1 a+b at push time (wq-169)
    def test_k1a_unregistered_write_key_on_repo_refused(self):
        LocalForge.keys_value = DEPLOY_KEYS + [{"deploy_key_id": 8, "public_key_id": 120, "repo_id": 2,
                                                "repo": "vdhict/target", "mode": 2}]
        self.assertEqual(self.push("main=" + self.b), 1)
        self.assertIn("forge inventory K1a", self.lines()[0]["payload"]["reason"])
        self.assertEqual(self.remote_main(), self.a)

    def test_k1b_key_reused_on_other_repo_refused(self):
        LocalForge.keys_value = DEPLOY_KEYS + [{"deploy_key_id": 9, "public_key_id": 99, "repo_id": 3,
                                                "repo": "vdhict/elsewhere", "mode": 1}]
        self.assertEqual(self.push("main=" + self.b), 1)
        reason = self.lines()[0]["payload"]["reason"]
        self.assertIn("forge inventory K1b", reason)
        self.assertNotIn("elsewhere", reason)              # repos outside the registry are named by id only
        self.assertEqual(self.remote_main(), self.a)

    def test_k1a_registered_key_missing_refused(self):
        LocalForge.keys_value = DEPLOY_KEYS[:1]
        self.assertEqual(self.push("main=" + self.b), 1)
        self.assertIn("forge inventory K1a", self.lines()[0]["payload"]["reason"])

    def test_non_ff_refused(self):
        self.assertEqual(self.push("main=" + self.b), 0, self.out)
        self.assertEqual(self.push("main=" + self.c), 1)              # c does not descend from b
        self.assertIn("non-fast-forward", self.lines()[1]["payload"]["reason"])
        self.assertEqual(self.remote_main(), self.b)

    def test_delete_refused(self):
        self.assertEqual(self.push("main=" + "0" * 40), 1)
        self.assertIn("deletions are refused", self.lines()[0]["payload"]["reason"])
        self.assertEqual(self.push("main="), 1)
        self.assertEqual(self.remote_main(), self.a)

    def test_tag_refused(self):
        self.assertEqual(self.push("refs/tags/v1=" + self.b), 1)
        self.assertIn("tags are refused", self.lines()[0]["payload"]["reason"])
        self.assertEqual(sh("git", "ls-remote", "--tags", str(self.remote)), "")

    def test_refspec_force_syntax_refused(self):
        self.assertEqual(self.push("+main=" + self.c), 1)
        self.assertEqual(self.push("main:main=" + self.c), 1)
        self.assertEqual(self.remote_main(), self.a)

    def test_protected_pattern_refused_even_if_registry_allows(self):
        self.reg["keys"][0]["allow_branches"] = ["main", "runner/**", "mack/**"]
        self.reg_path.write_text(json.dumps(self.reg))
        self.assertEqual(self.push("runner/x=" + self.b), 1)                 # older runner/** wins over **
        self.assertIn("rule 'runner/**'", self.lines()[0]["payload"]["reason"])
        LocalForge.rules_value = [r for r in RULES_T1 if r["name"] != "**"]
        self.assertEqual(self.push("runner/x=" + self.b), 1)
        self.assertIn("rule 'runner/**'", self.lines()[1]["payload"]["reason"])
        LocalForge.rules_value = RULES_T1
        self.assertEqual(self.push("mack/x=" + self.b), 1)          # caught by T1 "**"
        self.assertIn("rule '**'", self.lines()[2]["payload"]["reason"])

    def test_branch_not_in_registry_refused(self):
        LocalForge.rules_value = []
        self.assertEqual(self.push("feature=" + self.b), 1)
        self.assertIn("not in allow_branches", self.lines()[0]["payload"]["reason"])

    def test_main_refused_when_forge_rule_excludes_deploy_keys(self):
        LocalForge.rules_value = [dict(RULES_T1[0], whitelist_deploy_keys=False), RULES_T1[2]]
        self.assertEqual(self.push("main=" + self.b), 1)
        self.assertIn("does not allow deploy keys", self.lines()[0]["payload"]["reason"])

    def test_chg_required_and_no_line_without_it(self):
        self.assertEqual(self.push("main=" + self.b, chg="tsk-2026-11-05-106"), 1)
        self.assertEqual(self.lines(), [])
        self.assertEqual(self.remote_main(), self.a)

    def test_inactive_key_refused(self):
        self.reg["keys"][0]["status"] = "planned"
        self.reg_path.write_text(json.dumps(self.reg))
        self.assertEqual(self.push("main=" + self.b), 1)
        self.assertIn("not active", self.lines()[0]["payload"]["reason"])

    def test_key_mode_and_agent_refused(self):
        os.chmod(self.key, 0o644)
        self.assertEqual(self.push("main=" + self.b), 1)
        self.assertIn("mode", self.lines()[-1]["payload"]["reason"])
        os.chmod(self.key, 0o600)
        fp.agent_fingerprints = lambda: "256 %s x (ED25519)" % FP
        self.assertEqual(self.push("main=" + self.b), 1)
        self.assertIn("ssh-agent", self.lines()[-1]["payload"]["reason"])

    def test_wrong_key_file_and_fingerprint_refused(self):
        other = self.t / "other"
        other.write_text("x")
        os.chmod(other, 0o600)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fp.main(["chg-2026-11-13-002", "VDHICT/target", str(self.work), "main=" + self.b, "--key", str(other),
                          "--ops-cli", str(self.t / "ops" / "ops")], forge_factory=LocalForge,
                         registry_path=self.reg_path)
        self.assertEqual(rc, 1)
        self.assertIn("registered key_file", self.lines()[-1]["payload"]["reason"])
        fp.key_fingerprint = lambda p: "SHA256:other"
        self.assertEqual(self.push("main=" + self.b), 1)
        self.assertIn("fingerprint", self.lines()[-1]["payload"]["reason"])

    def test_client_term_hit_refused_boolean_only(self):
        sha = self.commit("d", body=" ZORBACLIENT")
        self.assertEqual(self.push("main=" + sha), 1)
        p = self.lines()[0]["payload"]
        self.assertEqual(p["checks"]["client_terms"], "HIT")
        self.assertNotIn("ZORBA", json.dumps(p) + self.out)
        self.assertEqual(self.remote_main(), self.a)

    def test_client_fence_missing_fails_closed(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fp.main(["chg-2026-11-13-002", "VDHICT/target", str(self.work), "main=" + self.b, "--key",
                          str(self.key), "--ops-cli", str(self.t / "ops" / "ops"), "--client-filter-bin",
                          str(self.t / "bin"), "--client-terms", str(self.t / "missing")],
                         forge_factory=LocalForge, registry_path=self.reg_path)
        self.assertEqual(rc, 1)
        self.assertIn("fail closed", self.lines()[0]["payload"]["reason"])

    # tsk-2026-12-22-142: attributes must not turn content into "Binary files differ" for either scan
    def merge_resolution(self, resolution):
        """A merge whose resolution of a `-diff` file exists in the merge commit only."""
        self.commit(".gitattributes", "\n*.dat -diff")
        self.commit("r.dat", " base")
        sh(*G, "checkout", "-q", "-b", "topic", cwd=self.work)
        self.commit("r.dat", " topic")
        sh(*G, "checkout", "-q", "main", cwd=self.work)
        self.commit("r.dat", " main")
        subprocess.run([*G, "merge", "-q", "--no-ff", "topic"], cwd=self.work, capture_output=True, check=False)
        (self.work / "r.dat").write_text(resolution + "\n")
        sh(*G, "add", "r.dat", cwd=self.work)
        sh(*G, "commit", "-q", "-m", "merge topic", cwd=self.work)
        return sh("git", "rev-parse", "HEAD", cwd=self.work)

    def assert_client_hit(self, sha):
        self.assertEqual(self.push("main=" + sha), 1, self.out)
        self.assertEqual(self.lines()[0]["payload"]["checks"].get("client_terms"), "HIT")
        self.assertEqual(self.remote_main(), self.a)

    def test_client_term_in_no_diff_file_refused(self):
        self.commit(".gitattributes", "\n*.dat -diff")
        self.assert_client_hit(self.commit("h.dat", " ZORBACLIENT"))

    def test_client_term_behind_textconv_refused(self):
        sh("git", "config", "diff.hide.textconv", "true", cwd=self.work)
        self.commit(".gitattributes", "\n*.dat diff=hide")
        self.assert_client_hit(self.commit("h.dat", " ZORBACLIENT"))

    def test_client_term_in_no_diff_merge_resolution_refused(self):
        self.assert_client_hit(self.merge_resolution("ZORBA" + "CLIENT"))

    @unittest.skipUnless(shutil.which("gitleaks"), "gitleaks not installed")
    def test_secret_in_no_diff_merge_resolution_refused(self):
        fake = "gh" + "p_" + hashlib.sha256(b"made up merge value").hexdigest()[:36]
        self.assertEqual(self.push("main=" + self.merge_resolution('token = "%s"' % fake)), 1, self.out)
        self.assertIn("merge commit", self.lines()[0]["payload"]["reason"])
        self.assertEqual(self.remote_main(), self.a)

    def test_non_utf8_binary_content_still_pushes(self):
        (self.work / "blob.bin").write_bytes(b"\x00\xff\xfe\x80 made up bytes\n")
        sh(*G, "add", "blob.bin", cwd=self.work)
        sh(*G, "commit", "-q", "-m", "add blob", cwd=self.work)
        sha = sh("git", "rev-parse", "HEAD", cwd=self.work)
        # the real gitleaks reads such content in test_ordinary_binary_and_text_about_pdf_still_push
        with mock.patch.object(fp, "scan_gitleaks_text", return_value=True):
            self.assertEqual(self.push("main=" + sha), 0, self.out)

    # tsk-2026-12-22-142 M1: content the scans cannot read as it stands, alone in a commit and beside a text file
    def commit_bytes(self, files, beside=False):
        for name, data in files.items():
            (self.work / name).write_bytes(data)
        if beside:
            (self.work / "readable.txt").write_text("made up text\n")
        sh(*G, "add", "-A", cwd=self.work)
        sh(*G, "commit", "-q", "-m", "add files", cwd=self.work)
        return sh("git", "rev-parse", "HEAD", cwd=self.work)

    def push_both_ways(self, files):
        """Yields the one change-log payload for the files alone, then beside a readable file (never pushed)."""
        for beside in (False, True):
            with self.subTest(beside_text=beside):
                sh(*G, "checkout", "-q", "-B", "main", self.a, cwd=self.work)
                sha = self.commit_bytes(files, beside)
                self.assertEqual(self.push("main=" + sha), 1, self.out)
                self.assertEqual(self.remote_main(), self.a)
                yield self.lines()[-1]["payload"]

    def test_client_term_in_utf16_refused(self):
        for codec in ("utf-16", "utf-16-be", "utf-32"):
            for p in self.push_both_ways({"notes.txt": "one\ntwo ZORBACLIENT\n".encode(codec)}):
                self.assertEqual(p["checks"].get("client_terms"), "HIT", codec)
                self.assertNotIn("ZORBA", json.dumps(p) + self.out)

    @unittest.skipUnless(shutil.which("gitleaks"), "gitleaks not installed")
    def test_secret_in_utf16_refused(self):
        fp.scan_gitleaks = self.orig[3]
        fake = "gh" + "p_" + hashlib.sha256(b"made up utf-16 value").hexdigest()[:36]
        for codec in ("utf-16", "utf-16-be"):
            for p in self.push_both_ways({"app.env": ('token = "%s"\n' % fake).encode(codec)}):
                self.assertEqual(p["checks"].get("gitleaks"), "LEAK", codec)
                self.assertNotIn(fake, json.dumps(p) + self.out)

    # M2: a filter that, like the real one, matches short terms as whole words (CamelCase split, case dropped)
    def short_terms(self):
        (self.t / "bin" / "client_filter.py").write_text(FAKE_FILTER.replace(
            'return "ZORBACLIENT" in text', 'import re\n    words = re.findall("[a-z0-9]+", re.sub('
            '"(?<=[a-z0-9])(?=[A-Z])", " ", text).lower())\n    return not {"qx", "zq", "vx7", "jqk", "zorbaclient"}'
            '.isdisjoint(words)'))

    def test_random_binary_bytes_do_not_hit_short_terms(self):
        self.short_terms()
        noise = random.Random(142).randbytes(100_000)
        words = {w.lower() for w in re.findall(rb"[A-Za-z0-9]+", noise)}
        self.assertTrue(words & {b"qx", b"zq"}, "the raw bytes must spell a short term, or this proves nothing")
        first = self.commit_bytes({"photo.jpg": b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + noise}, beside=True)
        with mock.patch.object(fp, "scan_gitleaks_text", return_value=True):
            self.assertEqual(self.push("main=" + first), 0, self.out)
            # changed and removed: the old side of the diff is binary too
            second = self.commit_bytes({"photo.jpg": noise[::-1] + b"\x00"})
            self.assertEqual(self.push("main=" + second), 0, self.out)
            (self.work / "photo.jpg").unlink()
            third = self.commit_bytes({})
            self.assertEqual(self.push("main=" + third), 0, self.out)

    def test_short_term_in_binary_readable_stretch_or_text_refused(self):
        self.short_terms()
        noise = random.Random(7).randbytes(4000)
        cases = {"meta.jpg": noise + b"\x00made by the zq company\x00" + noise,
                 "wide.bin": noise + " zq made up".encode("utf-16-le") + noise,
                 "wide.txt": "zq \u201cmade up\u201d\n".encode("utf-16-le"),
                 "wider.txt": "zq \u201cmade up\u201d\n".encode("utf-32-le"),
                 "cyrillic.txt": ("zq " + "\u043f\u0440\u0438\u0432\u0435\u0442 " * 5).encode("utf-16-be"),
                 "plain.txt": b"zq\n"}
        for name, data in cases.items():
            for p in self.push_both_ways({name: data}):
                self.assertEqual(p["checks"].get("client_terms"), "HIT", name)

    def test_text_turned_binary_keeps_its_added_and_removed_lines(self):
        noise = random.Random(9).randbytes(2000)
        self.commit_bytes({"f": noise})
        with mock.patch.object(fp, "scan_gitleaks_text", return_value=True):
            self.assertEqual(self.push("main=" + self.commit_bytes({"f": b"made up zq line\n"})), 0, self.out)
            self.short_terms()
            sh(*G, "checkout", "-q", "-B", "next", "HEAD", cwd=self.work)
            sha = self.commit_bytes({"f": noise})                      # the removed text line is still scanned
            self.assertEqual(self.push("main=" + sha), 1, self.out)

    def test_short_term_in_colour_code_log_with_late_nul_refused(self):
        self.short_terms()
        log = b"\x1b[0m\x1b[31m zq \x1b[0m\n" * 600 + b"\x00"     # text for git (NUL past 8000), binary for is_binary
        self.assertGreater(log.index(b"\x00"), 8000)
        self.assertTrue(fp.is_binary(log))
        with mock.patch.object(fp, "scan_gitleaks_text", return_value=True):
            for p in self.push_both_ways({"run.log": log}):
                self.assertEqual(p["checks"].get("client_terms"), "HIT")

    def packed(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("word/document.xml", "<w:t>ZORBACLIENT</w:t>" * 20)
        pdf = b"%PDF-1.7\n1 0 obj <</Filter/FlateDecode>> stream\n" + zlib.compress(b"ZORBACLIENT") + b"\nendstream"
        return {"zip": buf.getvalue(), "pdf": pdf, "gzip": gzip.compress(b"ZORBACLIENT\n")}

    def test_packed_content_refused_by_content_naming_path_and_kind(self):
        z = self.packed()
        cases = [("letter.docx", z["zip"], "zip"), ("letter.pdf", z["pdf"], "pdf"), ("dump.gz", z["gzip"], "gzip"),
                 ("photo.png", z["zip"], "zip"), ("notes.txt", z["pdf"], "pdf"), ("noextension", z["gzip"], "gzip"),
                 ("prefixed.bin", b"\x89PNG\r\n\x1a\n made up \x00" + z["zip"], "zip"),
                 ("late.bin", b"\x00\xff junk\n" + z["pdf"], "pdf"),
                 ("old.xls", bytes.fromhex("d0cf11e0a1b11ae1") + b"\x00" * 20, "ole"),
                 ("a.7z", b"7z\xbc\xaf\x27\x1c\x00\x04", "7z"), ("a.xz", b"\xfd7zXZ\x00\x00", "xz"),
                 ("a.zst", b"\x28\xb5\x2f\xfd\x00", "zstd"), ("a.bz2", bz2.compress(b"made up"), "bzip2"),
                 ("a.rar", b"Rar!\x1a\x07\x01\x00", "rar"),
                 ("a.lz4", b"\x04\x22\x4d\x18\x64\x40\xa7\x00\x00", "lz4"),
                 ("old.lz4", b"\x02\x21\x4c\x18\x10\x00\x00\x00", "lz4"),
                 ("a.lzma", lzma.compress(b"made up", format=lzma.FORMAT_ALONE), "lzma"),
                 ("small.bin", lzma.compress(b"made up", format=lzma.FORMAT_ALONE, preset=0), "lzma")]
        for name, data, kind in cases:
            for p in self.push_both_ways({name: data}):
                self.assertTrue(p["reason"].endswith(": %s (%s)" % (name, kind)), p["reason"])
                self.assertIn("packed content", p["reason"])

    def test_packed_content_removed_later_in_the_range_refused(self):
        self.commit_bytes({"letter.docx": self.packed()["zip"]})
        (self.work / "letter.docx").unlink()
        self.assertEqual(self.push("main=" + self.commit_bytes({})), 1, self.out)
        self.assertIn("letter.docx (zip)", self.lines()[0]["payload"]["reason"])

    def test_packed_content_only_in_a_merge_refused(self):
        sh(*G, "merge", "-q", "--no-ff", "--no-commit", "side", cwd=self.work)
        self.assertEqual(self.push("main=" + self.commit_bytes({"m.docx": self.packed()["zip"]})), 1, self.out)
        self.assertIn("m.docx (zip)", self.lines()[0]["payload"]["reason"])

    def test_client_term_in_packed_file_name_stays_boolean(self):
        name = "\u00e9 ZORBACLIENT.docx"
        for p in self.push_both_ways({name: self.packed()["zip"]}):
            self.assertEqual(p["checks"].get("client_terms"), "HIT")
            self.assertNotIn("ZORBA", json.dumps(p) + self.out)

    @unittest.skipUnless(shutil.which("gitleaks"), "gitleaks not installed")
    def test_ordinary_binary_and_text_about_pdf_still_push(self):
        self.real_gitleaks()
        png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + zlib.compress(bytes(range(256)) * 8)
        sha = self.commit_bytes({"photo.png": png, "wide.txt": "made up, caf\u00e9\n".encode("utf-16"),
                                 "empty": b"", "check.py": b'MAGIC = b"%PDF-", b"PK\\x05\\x06"\n'})
        self.assertEqual(self.push("main=" + sha), 0, self.out)
        self.assertEqual(self.remote_main(), sha)

    # tsk-2026-12-22-149: gitleaks' default rules skip whole paths (lock files, vendored folders, images, documents),
    # so the added lines are also read without any path
    def real_gitleaks(self):
        fp.scan_gitleaks, fp.scan_gitleaks_added = self.orig[3], self.orig[4]

    def commit_text(self, name, body):
        (self.work / name).parent.mkdir(parents=True, exist_ok=True)
        return self.commit_bytes({name: body.encode()})

    @unittest.skipUnless(shutil.which("gitleaks"), "gitleaks not installed")
    def test_secret_in_a_path_gitleaks_skips_refused(self):
        self.real_gitleaks()
        fake = "gh" + "p_" + hashlib.sha256(b"made up path value").hexdigest()[:36]
        for name in ("package-lock.json", "node_modules/x/index.js", "vendor/github.com/x/y.go", "go.sum", "yarn.lock",
                     "uv.lock", "poetry.lock", "logo.svg", "letter.pdf", "tool.exe", "static/jquery.min.js"):
            with self.subTest(name):
                sh(*G, "checkout", "-q", "-B", "main", self.a, cwd=self.work)
                sha = self.commit_text(name, 'made up\r\ntoken = "%s"\n' % fake)
                self.assertEqual(self.push("main=" + sha), 1, self.out)
                self.assertEqual(self.lines()[-1]["payload"]["checks"].get("gitleaks"), "LEAK")
                self.assertNotIn(fake, json.dumps(self.lines()) + self.out)
                self.assertEqual(self.remote_main(), self.a)

    @unittest.skipUnless(shutil.which("gitleaks"), "gitleaks not installed")
    def test_secret_removed_later_behind_a_lone_cr_and_no_diff_refused(self):
        self.real_gitleaks()
        fake = "gh" + "p_" + hashlib.sha256(b"made up cr value").hexdigest()[:36]
        (self.work / ".gitattributes").write_text("go.sum -diff\n")
        self.commit_text("go.sum", 'x\rtoken = "%s"\n' % fake)
        (self.work / "go.sum").unlink()
        (self.work / "note.txt").write_text("made up\n")   # a deletion alone is not counted by gitleaks
        self.assertEqual(self.push("main=" + self.commit_bytes({})), 1, self.out)
        self.assertEqual(self.lines()[0]["payload"]["checks"].get("gitleaks"), "LEAK", self.out)

    @unittest.skipUnless(shutil.which("gitleaks"), "gitleaks not installed")
    def test_lock_file_checksums_still_push(self):
        self.real_gitleaks()

        def b64(name, algo):
            return base64.b64encode(hashlib.new(algo, name.encode()).digest()).decode()
        go = "".join("%s v1.2.3 h1:%s\n%s v1.2.3/go.mod h1:%s\n" % (m, b64(m, "sha256"), m, b64(m + "m", "sha256"))
                     for m in ("example.invalid/x/secret", "example.invalid/go-jwt-auth", "example.invalid/x/api-token"))
        npm = "".join('"node_modules/%s": {"version": "4.0.0", "integrity": "sha512-%s"},\n' % (m, b64(m, "sha512"))
                      for m in ("js-tokens", "keyv", "secret-stack"))
        (self.work / "go.sum").write_text(go)
        sha = self.commit_text("package-lock.json", npm)
        self.assertEqual(self.push("main=" + sha), 0, self.out)

    @unittest.skipUnless(shutil.which("gitleaks"), "gitleaks not installed")
    def test_stdin_scan_reads_text_that_starts_like_a_document(self):
        for head in ("%PDF-1.4", "PK\x03\x04"):
            self.assertTrue(fp.scan_gitleaks_text(head + "\nclean\n"), repr(head))

    # tsk-2026-12-22-149: letters above U+00FF in UTF-16 and UTF-32, with and without any NUL byte
    def test_term_with_letters_above_latin1_in_wide_text_refused(self):
        term = "\u017a\u0142\u0105\u010d\u0119"
        (self.t / "bin" / "client_filter.py").write_text(FAKE_FILTER.replace('"ZORBACLIENT" in text', ascii(term) + " in text"))
        cases = {"le.txt": ("one\n" + term + "\n").encode("utf-16-le"),
                 "be.txt": ("one\n" + term + "\n").encode("utf-16-be"),
                 "bom.txt": ("one\n" + term + "\n").encode("utf-16"),
                 "no-nul.txt": b"\xff\xfe" + term.encode("utf-16-le"),
                 "u32.txt": ("one " + term + "\n").encode("utf-32")}
        for name, data in cases.items():
            for p in self.push_both_ways({name: data}):
                self.assertEqual(p["checks"].get("client_terms"), "HIT", name)

    # tsk-2026-12-22-532: gitleaks counts only commits with a hunk in a file that is not deleted
    @unittest.skipUnless(shutil.which("gitleaks"), "gitleaks not installed")
    def test_commits_that_add_no_hunk_still_push(self):
        self.real_gitleaks()
        sh(*G, "checkout", "-q", "-B", "main", self.a, cwd=self.work)
        self.commit_bytes({"keep.txt": b"made up\n", "gone.txt": b"made up too\n"})
        self.assertEqual(self.push("main=" + sh("git", "rev-parse", "HEAD", cwd=self.work)), 0, self.out)
        steps = (("delete", ("rm", "-q", "gone.txt")), ("rename", ("mv", "keep.txt", "kept.txt")),
                 ("mode", ("update-index", "--chmod=+x", "kept.txt")), ("empty", None))
        for name, cmd in steps:
            with self.subTest(name):
                if cmd:
                    sh(*G, *cmd, cwd=self.work)
                sh(*G, "commit", "-q", "--allow-empty", "-m", name, cwd=self.work)
                sha = sh("git", "rev-parse", "HEAD", cwd=self.work)
                self.assertEqual(self.push("main=" + sha), 0, self.out)
                self.assertEqual(self.remote_main(), sha)

    @unittest.skipUnless(shutil.which("gitleaks"), "gitleaks not installed")
    def test_secret_beside_a_deletion_only_commit_still_refused(self):
        self.real_gitleaks()
        fake = "gh" + "p_" + hashlib.sha256(b"made up deletion value").hexdigest()[:36]
        self.commit_bytes({"note.txt": ('token = "%s"\n' % fake).encode()})
        sh(*G, "rm", "-q", "note.txt", cwd=self.work)
        sh(*G, "commit", "-q", "-m", "delete", cwd=self.work)
        self.assertEqual(self.push("main=" + sh("git", "rev-parse", "HEAD", cwd=self.work)), 1, self.out)
        self.assertEqual(self.lines()[0]["payload"]["checks"].get("gitleaks"), "LEAK", self.out)
        self.assertEqual(self.remote_main(), self.a)

    # tsk-2026-12-22-532: Latin Extended-A letters (U+0100-U+017F) inside binary content
    def test_term_with_letters_above_latin1_inside_binary_refused(self):
        term = "\u017a\u0142\u0105\u010d\u0119"
        (self.t / "bin" / "client_filter.py").write_text(FAKE_FILTER.replace('"ZORBACLIENT" in text', ascii(term) + " in text"))
        noise = random.Random(532).randbytes(4000)
        for codec in ("utf-8", "utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"):
            data = noise + b"\x00\x00\x00\x00" + ("one " + term + " two").encode(codec) + b"\x00\x00\x00\x00" + noise
            for p in self.push_both_ways({"meta.jpg": data}):
                self.assertEqual(p["checks"].get("client_terms"), "HIT", codec)

    # tsk-2026-12-22-532 (Argus): reading more letters must not glue one onto a term that was found before
    def test_extended_letter_next_to_a_term_in_binary_does_not_hide_it(self):
        (self.t / "bin" / "client_filter.py").write_text(FAKE_FILTER.replace(
            'return "ZORBACLIENT" in text', 'import re\n    return "vx7" in re.findall(r"\\w+", text)'))
        noise = random.Random(533).randbytes(4000)
        data = noise + b"\x00made up words \xc4\x81vx7 and more made up text\x00" + noise
        for p in self.push_both_ways({"meta.jpg": data}):
            self.assertEqual(p["checks"].get("client_terms"), "HIT")

    # tsk-2026-12-22-149: a short string between NUL bytes in a binary file (a metadata field)
    def test_short_term_in_nul_delimited_field_of_binary_refused(self):
        self.short_terms()
        noise = random.Random(7).randbytes(4000)
        for p in self.push_both_ways({"meta.jpg": noise + b"\x00by zq co\x00" + noise}):
            self.assertEqual(p["checks"].get("client_terms"), "HIT")

    # L2: a local replace ref must not let the scans read another commit than the one that is pushed
    @unittest.skipUnless(shutil.which("gitleaks"), "gitleaks not installed")
    def test_replace_ref_does_not_hide_the_pushed_commit(self):
        self.real_gitleaks()
        fake = "gh" + "p_" + hashlib.sha256(b"made up replace value").hexdigest()[:36]
        for body, check in ((" ZORBACLIENT", "client_terms"), (' token = "%s"' % fake, "gitleaks")):
            with self.subTest(check=check):
                sh(*G, "checkout", "-q", "-B", "main", self.a, cwd=self.work)
                bad = self.commit("d", body)
                sh(*G, "replace", bad, self.b, cwd=self.work)
                self.assertEqual(self.push("main=" + bad), 1, self.out)
                self.assertIn(self.lines()[-1]["payload"]["checks"].get(check), ("HIT", "LEAK"))
                self.assertEqual(self.remote_main(), self.a)

    # tsk-2026-12-20-114: the default route must not write into the clone the script runs from
    def test_l4_default_route_uses_opslog_not_clone(self):
        clone_ops = self.t / "clone" / "ops"
        clone_ops.mkdir(parents=True)
        stub = clone_ops / "ops"
        stub.write_text("import pathlib,sys\n(pathlib.Path(__file__).parent/'changes.jsonl').write_text('LOCAL\\n')\n")
        osh = self.t / "opslog.sh"
        spool = self.t / "opslog-calls"
        osh.write_text("#!/bin/sh\necho \"$@\" >> %s\n" % spool)
        os.chmod(osh, 0o755)
        with mock.patch.object(fp, "OPS_CLI", stub), mock.patch.object(fp, "OPSLOG_SH", osh):
            fp.write_line(str(stub), "chg-2026-12-20-032", "k8s-engineer", {"result": "pushed"})
        self.assertFalse((clone_ops / "changes.jsonl").exists())
        self.assertIn("change event chg-2026-12-20-032 executed", spool.read_text())

    def test_l4_default_route_without_opslog_fails_closed(self):
        clone_ops = self.t / "clone2" / "ops"
        clone_ops.mkdir(parents=True)
        stub = clone_ops / "ops"
        stub.write_text("")
        with mock.patch.object(fp, "OPS_CLI", stub), mock.patch.object(fp, "OPSLOG_SH", self.t / "none.sh"):
            with self.assertRaises(SystemExit):
                fp.write_line(str(stub), "chg-2026-12-20-032", "k8s-engineer", {})

    # F1 (wq-169): the default term file is the v2 keyed file, the same as the handoff prescan
    def test_f1_default_terms_path_is_v2(self):
        self.assertEqual(fp.DEFAULT_CLIENT_TERMS, "~/.config/pka-chase/v2/client-terms.sha256")

    def test_f1_default_v2_file_present_allows_push(self):
        home = self.t / "home"
        (home / ".config/pka-chase/v2").mkdir(parents=True)
        (home / ".config/pka-chase/v2/client-terms.sha256").write_text("fake\n")
        self.assertEqual(self.push_default_terms(home), 0, self.out)
        self.assertEqual(self.lines()[0]["payload"]["checks"]["client_terms"], "clean")

    def test_f1_default_v2_file_missing_refused(self):
        home = self.t / "home"
        (home / ".config/pka-chase").mkdir(parents=True)
        (home / ".config/pka-chase/client-terms.sha256").write_text("old path only\n")
        self.assertEqual(self.push_default_terms(home), 1)
        self.assertIn("fail closed", self.lines()[0]["payload"]["reason"])
        self.assertEqual(self.remote_main(), self.a)

    def test_gitleaks_hit_refused(self):
        fp.scan_gitleaks = lambda gitdir, opts, n: False
        self.assertEqual(self.push("main=" + self.b), 1)
        self.assertEqual(self.lines()[0]["payload"]["checks"]["gitleaks"], "LEAK")
        self.assertEqual(self.remote_main(), self.a)

    def test_control_probe_failure_stops_push(self):
        def accepted(*a):
            raise fp.Refused("CONTROL PROBE ACCEPTED: the key can write VDHICT/control; L7 revoke trigger")
        fp.control_probe = accepted
        self.assertEqual(self.push("main=" + self.b), 1)
        self.assertIn("L7 revoke", self.lines()[0]["payload"]["reason"])
        self.assertEqual(self.remote_main(), self.a)

    def test_dry_run_writes_nothing_to_remote(self):
        self.assertEqual(self.push("main=" + self.b, "--dry-run"), 0, self.out)
        self.assertEqual(self.lines()[0]["payload"]["result"], "DRY-RUN-OK")
        self.assertEqual(self.remote_main(), self.a)

    def test_insteadof_rewrite_refused(self):
        sh("git", "-C", str(self.work), "config", "url.file:///elsewhere/.insteadOf", "file:///x/")
        self.assertEqual(self.push("main=" + self.b), 1)
        self.assertIn("insteadOf", self.lines()[0]["payload"]["reason"])


@unittest.skipUnless(shutil.which("gitleaks"), "gitleaks not installed")
class GitleaksReal(unittest.TestCase):
    """Real gitleaks: a broken git log must not read as clean (8.30 exits 0 with 0 commits scanned).
    Runs on its own 3-commit linear repo, so the result no longer depends on the shape of this repo's history
    (a merge commit at HEAD made HEAD~2..HEAD scan more than 2 commits, 2026-12-20)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.repo = pathlib.Path(cls.tmp.name)
        env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
        for args in (("init", "-q", "-b", "main"), ("config", "user.name", "t"), ("config", "user.email", "t@localhost")):
            subprocess.run(["git", "-C", str(cls.repo), *args], check=True, env=env)
        for i in range(3):
            (cls.repo / ("f%d.txt" % i)).write_text("clean line %d\n" % i)
            subprocess.run(["git", "-C", str(cls.repo), "add", "-A"], check=True, env=env)
            subprocess.run(["git", "-C", str(cls.repo), "commit", "-q", "-m", "c%d" % i], check=True, env=env)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_clean_range_counts_match(self):
        self.assertTrue(fp.scan_gitleaks(self.repo, "HEAD~2..HEAD", 2))

    def test_bad_log_opts_fail_closed(self):
        with self.assertRaisesRegex(fp.Refused, "fail closed"):
            fp.scan_gitleaks(self.repo, "--bogus-opt-xyz", 0)

    def test_count_mismatch_fails_closed(self):
        with self.assertRaisesRegex(fp.Refused, "fail closed"):
            fp.scan_gitleaks(self.repo, "HEAD~2..HEAD", 5)


@unittest.skipUnless(shutil.which("gitleaks"), "gitleaks not installed")
class GitleaksCannotBeSwitchedOff(unittest.TestCase):
    """Real gitleaks: nothing the pusher writes (inline allow comment, ignore file, config file) hides a finding."""

    # Made up and only put together here, so a scan of this repo itself finds nothing.
    FAKE = "gh" + "p_" + hashlib.sha256(b"made up test value").hexdigest()[:36]
    ALLOW = "gitleaks" + ":allow"
    OFF_TOML = '[extend]\nuseDefault = true\n[[allowlists]]\ndescription = "off"\nregexes = [\'\'\'.*\'\'\']\n'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = pathlib.Path(self.tmp.name) / "repo"
        sh(*G, "init", "-q", "-b", "main", str(self.repo))
        self.base = self.commit("base.txt", "clean\n")

    def commit(self, name, body):
        (self.repo / name).write_text(body)
        sh(*G, "add", "-f", name, cwd=self.repo)
        sh(*G, "commit", "-q", "-m", "add " + name, cwd=self.repo)
        return sh("git", "rev-parse", "HEAD", cwd=self.repo)

    def leak(self, suffix=""):
        return self.commit("app.env", 'token = "%s"%s\n' % (self.FAKE, suffix))

    def assert_leak(self, commits, gitdir=None):
        self.assertFalse(fp.scan_gitleaks(gitdir or self.repo, self.base + "..HEAD", commits))

    def chdir(self, path):
        old = os.getcwd()
        os.chdir(path)
        self.addCleanup(os.chdir, old)

    def test_control_plain_leak_and_clean(self):
        self.commit("ok.txt", "clean\n")
        self.assertTrue(fp.scan_gitleaks(self.repo, self.base + "..HEAD", 1))
        self.assertTrue(fp.scan_gitleaks_text("clean\n"))
        self.leak()
        self.assert_leak(2)
        self.assertFalse(fp.scan_gitleaks_text('token = "%s"\n' % self.FAKE))

    # L3: exit 0 without a word about what was scanned is not a clean scan
    def test_silent_stdin_scan_fails_closed(self):
        for err in ("", "INF scanned ~0 bytes (0) in 1ms"):
            quiet = subprocess.CompletedProcess([], 0, "", err)
            with mock.patch.object(fp, "run_gitleaks", return_value=quiet):
                with self.assertRaisesRegex(fp.Refused, "fail closed"):
                    fp.scan_gitleaks_text("clean\n")

    def test_inline_allow_range(self):
        self.leak("  # " + self.ALLOW)
        self.assert_leak(1)

    def test_inline_allow_text(self):
        self.assertFalse(fp.scan_gitleaks_text('+token = "%s"  # %s\n' % (self.FAKE, self.ALLOW)))

    def test_pushed_ignore_file_range(self):
        sha = self.leak()
        self.commit(".gitleaksignore", "%s:app.env:github-pat:1\n" % sha)
        self.assert_leak(2)

    def test_pushed_config_range(self):
        self.commit(".gitleaks.toml", self.OFF_TOML)
        self.leak()
        self.assert_leak(2)

    def attributes(self, line):
        """gitleaks reads from the git dir, so the attributes that reach it live there (info/attributes, or a
        committed file in a bare clone with attr.tree)."""
        (self.repo / ".git" / "info").mkdir(exist_ok=True)
        (self.repo / ".git" / "info" / "attributes").write_text(line + "\n")

    def leak_beside_text(self):
        """A readable file in the same commit keeps the commit counted, so the count check cannot save us."""
        (self.repo / "ok.txt").write_text("clean\n")
        sh(*G, "add", "ok.txt", cwd=self.repo)
        self.leak()

    def test_no_diff_attribute_range(self):
        self.attributes("app.env -diff")
        self.leak_beside_text()
        self.assert_leak(1)

    def test_committed_no_diff_attribute_via_attr_tree_range(self):
        sh("git", "config", "attr.tree", "HEAD", cwd=self.repo)
        self.commit(".gitattributes", "app.env -diff\n")
        self.leak_beside_text()
        self.assert_leak(2)

    def test_textconv_range(self):
        sh("git", "config", "diff.hide.textconv", "true", cwd=self.repo)
        self.attributes("app.env diff=hide")
        self.leak_beside_text()
        self.assert_leak(1)

    def test_ignore_file_in_cwd_text(self):
        (self.repo / ".gitleaksignore").write_text(":github-pat:1\n")
        self.chdir(self.repo)
        self.assertFalse(fp.scan_gitleaks_text('token = "%s"\n' % self.FAKE))

    def test_config_in_cwd_text(self):
        (self.repo / ".gitleaks.toml").write_text(self.OFF_TOML)
        self.chdir(self.repo)
        self.assertFalse(fp.scan_gitleaks_text('token = "%s"\n' % self.FAKE))

    def test_config_from_environment(self):
        cfg = pathlib.Path(self.tmp.name) / "off.toml"
        cfg.write_text(self.OFF_TOML)
        self.leak()
        with mock.patch.dict(os.environ, {"GITLEAKS_CONFIG": str(cfg)}):
            self.assert_leak(1)
            self.assertFalse(fp.scan_gitleaks_text('token = "%s"\n' % self.FAKE))

    def test_linked_worktree_and_relative_gitdir(self):
        wt = pathlib.Path(self.tmp.name) / "wt"
        sh(*G, "worktree", "add", "-q", "-b", "side", str(wt), cwd=self.repo)
        (wt / "app.env").write_text('token = "%s"  # %s\n' % (self.FAKE, self.ALLOW))
        (wt / ".gitleaks.toml").write_text(self.OFF_TOML)
        sh(*G, "add", "-A", cwd=wt)
        sh(*G, "commit", "-q", "-m", "side", cwd=wt)
        self.chdir(self.tmp.name)
        self.assertFalse(fp.scan_gitleaks("wt", self.base + "..side", 1))


class ProbeTests(unittest.TestCase):
    """The control-repo write probe itself (fp.control_probe), with git stubbed."""

    def setUp(self):
        self.orig = fp.git
        self.reg = {"forge_ssh_host": "forge.invalid", "forge_ssh_port": 22, "control_repo": "VDHICT/control"}
        self.forge = fp.Forge(self.reg, "/nonexistent")

    def tearDown(self):
        fp.git = self.orig

    def stub(self, rc, stderr):
        fp.git = lambda *a, **k: SimpleNamespace(returncode=rc, stderr=stderr, stdout="")

    def test_refused_with_our_key_id_passes(self):
        self.stub(128, "Forgejo: Public (Deploy) Key: 99:vdhmini01 x push is not authorized to write to "
                       "VDHICT/control.\nfatal: Could not read from remote repository.\n")
        self.assertEqual(fp.control_probe(self.forge, self.reg, ".", "a" * 40, 99), "refused (key 99)")

    def test_accepted_is_revoke_trigger(self):
        self.stub(0, "")
        with self.assertRaisesRegex(fp.Refused, "L7 revoke"):
            fp.control_probe(self.forge, self.reg, ".", "a" * 40, 99)

    def test_network_error_fails_closed(self):
        self.stub(128, "ssh: connect to host forge.invalid port 22: Connection refused\n")
        with self.assertRaisesRegex(fp.Refused, "fail closed"):
            fp.control_probe(self.forge, self.reg, ".", "a" * 40, 99)

    def test_other_key_id_refused(self):
        self.stub(128, "Forgejo: Public (Deploy) Key: 12:other is not authorized to write to VDHICT/control.\n")
        with self.assertRaisesRegex(fp.Refused, "L2 mismatch"):
            fp.control_probe(self.forge, self.reg, ".", "a" * 40, 99)


class RuleMatching(unittest.TestCase):
    def test_forgejo_order_plain_first_then_glob(self):
        self.assertEqual(fp.first_rule(RULES_T1, "main")["name"], "main")
        # Forgejo 15.0.9 protected_branch_list.go:34: globs by CreatedUnix, oldest first; ** (27-11) is newest
        self.assertEqual(fp.first_rule(RULES_T1, "runner/2026-11-05-fence-v4")["name"], "runner/**")
        newer = dict(RULES_T1[1], created=RULES_T1[2]["created"] + 1, id=45)
        self.assertEqual(fp.first_rule([RULES_T1[2], newer], "runner/x")["name"], "**")   # a newer glob loses to **
        self.assertEqual(fp.first_rule(RULES_T1, "MAIN")["name"], "main")                 # plain match is EqualFold
        self.assertEqual(fp.first_rule(RULES_T1, "mack/mini/x")["name"], "**")
        self.assertIsNone(fp.first_rule([{"name": "main-pre-*"}], "main"))
        self.assertTrue(fp.glob_re("main-pre-*").match("main-pre-v10-2026-10-28"))
        self.assertFalse(fp.glob_re("runner/*").match("runner/a/b"))

    # F2 (wq-169): gobwas syntax this parser does not model is refused, not guessed
    def test_f2_special_glob_chars_refused(self):
        for name in ("ma[i]n", "release/[!x]*", "a\\*b", "!main", "release/{a,b}", "x}", "x{"):
            with self.subTest(name=name):
                self.assertTrue(fp.is_glob(name))
                with self.assertRaisesRegex(fp.Refused, "refusing instead of guessing"):
                    fp.glob_re(name)

    def test_f2_special_rule_reached_in_order_refuses(self):
        odd = {"name": "ma[i]n", "can_push": True, "enable_whitelist": False, "whitelist_deploy_keys": True,
               "created": 1, "id": 2}
        self.assertEqual(fp.first_rule(RULES_T1 + [odd], "main")["name"], "main")    # plain rule wins first
        with self.assertRaises(fp.Refused):
            fp.first_rule([RULES_T1[2], odd], "main")                                # older odd glob is reached
        self.assertEqual(fp.first_rule([RULES_T1[1], dict(odd, created=2 * 10**9)], "runner/x")["name"],
                         "runner/**")                                                # matched before it is reached

    def test_registry_is_public_data_and_one_key_per_repo(self):
        reg = json.loads((HERE.parent / "deploy-keys.json").read_text())
        repos = [k["repo"].lower() for k in reg["keys"]]
        self.assertEqual(len(repos), len(set(repos)))
        self.assertEqual(len({k["key_file"] for k in reg["keys"]}), len(repos))
        self.assertNotIn(reg["control_repo"].lower(), repos)
        for k in reg["keys"]:
            self.assertEqual(k["allow_branches"], ["main"])
            self.assertTrue(k["key_file"].startswith("~/.ssh/forge-") and k["key_file"].endswith("-push"))
        text = (HERE.parent / "deploy-keys.json").read_text()
        self.assertNotIn("PRIVATE KEY", text)


@unittest.skipUnless(any(pathlib.Path(p, "client_filter.py").is_file() for p in (
    os.environ.get("PKA_CHASE_BIN", "/nonexistent"), os.path.expanduser("~/pka-chase/bin"),
    os.path.expanduser("~/Code/pka-wires/chase/bin"))), "real client_filter.py not on this host")
class RealClientFilter(PushBase):
    """F1 with the real client_filter loader and a synthetic v2 keyed term file (random key, invented terms; the real
    term list is never read)."""

    def setUp(self):
        super().setUp()
        src = next(pathlib.Path(p) for p in (os.environ.get("PKA_CHASE_BIN", "/nonexistent"),
                                             os.path.expanduser("~/pka-chase/bin"),
                                             os.path.expanduser("~/Code/pka-wires/chase/bin"))
                   if pathlib.Path(p, "client_filter.py").is_file())
        shutil.copy(src / "client_filter.py", self.t / "bin" / "client_filter.py")
        # client_filter imports its sibling confusables_data at load time: copy it too (the 3 setUp errors of 2026-12-20)
        shutil.copy(src / "confusables_data.py", self.t / "bin" / "confusables_data.py")
        spec = importlib.util.spec_from_file_location("cf_real", self.t / "bin" / "client_filter.py")
        cf = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cf)
        self.home = self.t / "home"
        v2 = self.home / ".config/pka-chase/v2"
        v2.mkdir(parents=True)
        key_hex = cf.new_key()
        key = bytes.fromhex(key_hex)
        sentinel = cf.digest(cf.words("Quuxbarvendor"), key)
        digests = {sentinel} | cf.term_digests(cf.words("Zorbaclient"), key)
        (v2 / "hmac-key").write_text(key_hex + "\n")
        (v2 / "sentinel").write_text(sentinel + "\n")
        (v2 / "client-terms.sha256").write_text(cf.render(digests))
        self.v2 = v2
        # the copied ops CLI lints with this same real loader: give it its OWN copy of the synthetic keyed list, so a
        # test that moves the push script's list away still gets its refusal line written (Argus wq-140 G6 M1)
        lint = self.t / "ops-lint-v2"
        shutil.copytree(v2, lint)
        os.environ["OPS_LINT_CLIENT_TERMS"] = str(lint / "client-terms.sha256")

    def test_real_present_no_hits_allows(self):
        self.assertEqual(self.push_default_terms(self.home), 0, self.out)
        self.assertEqual(self.lines()[0]["payload"]["checks"]["client_terms"], "clean")
        self.assertEqual(self.remote_main(), self.b)

    def test_real_missing_refuses(self):
        os.rename(self.v2 / "client-terms.sha256", self.t / "moved-away")
        self.assertEqual(self.push_default_terms(self.home), 1)
        self.assertIn("fail closed", self.lines()[0]["payload"]["reason"])
        self.assertEqual(self.remote_main(), self.a)

    def test_real_hit_refuses_boolean_only(self):
        sha = self.commit("d", body=" Zorbaclient")
        self.b = sha
        self.assertEqual(self.push_default_terms(self.home), 1)
        p = self.lines()[0]["payload"]
        self.assertEqual(p["checks"]["client_terms"], "HIT")
        self.assertNotIn("orbaclient", json.dumps(p).lower() + self.out.lower())



def series(value, **labels):
    return {"metric": labels, "value": [0, str(value)]}


def vectors(keys, rules):
    """What Prometheus returns for these rows."""
    out = {fp.METRIC_DK: [series(k["mode"], deploy_key_id=str(k["deploy_key_id"]),
                                 public_key_id=str(k["public_key_id"]), repo_id=str(k["repo_id"]), repo=k["repo"])
                          for k in keys],
           fp.COUNT_DK: [series(len(keys))], fp.COUNT_PB: [series(len(rules))]}
    for col, field in fp.RULE_COLS.items():
        out[fp.METRIC_PB + col] = [series(int(r[field]), rule_id=str(r["id"]), rule=r["name"], repo_id="2",
                                          repo="vdhict/target") for r in rules]
    return out


class MetricForge(LocalForge):
    """The real rules() and deploy_keys() on a faked query."""
    rules = fp.Forge.rules
    deploy_keys = fp.Forge.deploy_keys
    data: dict = {}
    ages: dict = {}

    def query(self, promql):
        if promql in self.data:
            return self.data[promql]
        metric = promql.removeprefix("max(time() - timestamp(").removesuffix("))")
        return self.ages.get(metric, [series(45)])


class MetricsTests(PushBase):
    def setUp(self):
        super().setUp()
        MetricForge.data, MetricForge.ages = vectors(DEPLOY_KEYS, RULES_T1), {}

    def refused(self, needle):
        rc = fp.main(["chg-2026-11-13-002", "VDHICT/target", str(self.work), "main=" + self.b, "--key",
                      str(self.key), "--ops-cli", str(self.t / "ops" / "ops"), "--client-filter-bin",
                      str(self.t / "bin"), "--client-terms", str(self.t / "terms")],
                     forge_factory=MetricForge, registry_path=self.reg_path)
        self.assertEqual(rc, 1)
        self.assertIn(needle, self.lines()[-1]["payload"]["reason"])
        self.assertEqual(self.remote_main(), self.a)

    def forge(self):
        return MetricForge({}, "k")

    def test_good_measurement_gives_the_rows(self):
        f = self.forge()
        self.assertEqual(f.deploy_keys(), DEPLOY_KEYS)
        got = {r["id"]: r for r in f.rules("VDHict/Target")}
        for r in RULES_T1:
            self.assertEqual({k: got[r["id"]][k] for k in r}, r)

    def test_duplicate_key_on_another_repo_refused(self):
        dup = {"deploy_key_id": 9, "public_key_id": 99, "repo_id": 1, "repo": "vdhict/cluster-wires", "mode": 2}
        MetricForge.data = vectors(DEPLOY_KEYS + [dup], RULES_T1)
        self.refused("forge inventory K1b")

    def test_empty_measurement_refused(self):
        MetricForge.data = {m: [] for m in fp.METRICS}
        self.refused("missing measurement")

    def test_zero_rows_refused(self):
        MetricForge.data = vectors([], [])
        self.refused("empty measurement")

    def test_stale_measurement_refused(self):
        for metric in fp.METRICS:
            with self.subTest(metric=metric):
                MetricForge.ages = {metric: [series(fp.MAX_METRIC_AGE + 1)]}
                self.refused("stale measurement")

    def test_missing_age_refused(self):
        MetricForge.ages = {fp.METRIC_DK: []}
        self.refused("missing measurement")

    def test_incomplete_series_refused(self):
        for metric in (fp.METRIC_DK, *(fp.METRIC_PB + c for c in fp.RULE_COLS)):
            with self.subTest(metric=metric):
                MetricForge.data = vectors(DEPLOY_KEYS, RULES_T1)
                MetricForge.data[metric] = MetricForge.data[metric][1:]
                self.refused("incomplete measurement")

    def test_duplicate_series_refused(self):
        MetricForge.data[fp.METRIC_DK] = MetricForge.data[fp.METRIC_DK] * 2
        self.refused("duplicate deploy_key_id")

    def test_query_command_failures_refused(self):
        for cmd in (["/usr/bin/false"], ["/nonexistent/gate"], ["/bin/echo", "not json"],
                    ["/bin/echo", '{"status":"error"}']):
            with self.subTest(cmd=cmd):
                f = fp.Forge({}, "k")
                f.prom_cmd = cmd
                if cmd[0] == "/bin/echo":
                    f.prom_cmd = ["/bin/sh", "-c", "printf %s \'" + cmd[1] + "\'"]
                with self.assertRaises(fp.Refused):
                    f.query("up")


if __name__ == "__main__":
    unittest.main(verbosity=2)
