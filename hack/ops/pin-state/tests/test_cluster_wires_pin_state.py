#!/usr/bin/env python3
"""Tests for cluster-wires-pin-state.py (chg-2026-12-15-015). Stdlib only; runs with /usr/bin/python3 3.9."""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import stat
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[3]
spec = importlib.util.spec_from_file_location("pinstate", HERE.parent / "cluster-wires-pin-state.py")
ps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ps)

SHA = "682f2866dcf7515a76fce30df17f038e5049b0f2"
REV = f"atlas/x@sha1:{SHA}"


def fake_kubectl(d: str, gr_rev: str, ks_rev: str, url: str) -> str:
    gr = {"items": [
        {"metadata": {"namespace": "flux-system", "name": "cluster-wires"},
         "spec": {"url": url, "ref": {"branch": "atlas/x", "commit": SHA}},
         "status": {"artifact": {"revision": gr_rev, "lastUpdateTime": "2026-12-07T18:03:05Z"}}},
        {"metadata": {"namespace": "flux-system", "name": "ex"},
         "spec": {"url": "ssh://git@h:22/VDHICT/cluster-wires-exchange.git"}}]}
    ks = {"items": [
        {"metadata": {"namespace": "mypka", "name": "mypka-wires"},
         "spec": {"sourceRef": {"kind": "GitRepository", "name": "cluster-wires", "namespace": "flux-system"}},
         "status": {"lastAppliedRevision": ks_rev, "conditions": [{"type": "Ready", "status": "True"}]}}]}
    for n, obj in (("gr.json", gr), ("ks.json", ks)):
        pathlib.Path(d, n).write_text(json.dumps(obj))
    k = pathlib.Path(d, "kubectl")
    k.write_text(f'#!/bin/sh\ncase "$2" in git*) cat "{d}/gr.json";; *) cat "{d}/ks.json";; esac\n')
    k.chmod(0o755)
    return str(k)


class Parsing(unittest.TestCase):
    def test_repo_match_is_exact(self):
        self.assertTrue(ps.is_cluster_wires("ssh://git@forgejo-ssh:22/VDHICT/cluster-wires.git"))
        self.assertTrue(ps.is_cluster_wires("git@forge-read:VDHICT/Cluster-Wires.git"))
        self.assertFalse(ps.is_cluster_wires("ssh://git@forgejo-ssh:22/VDHICT/cluster-wires-exchange.git"))

    def test_split_rev(self):
        self.assertEqual(ps.split_rev(REV), ("atlas/x", SHA))
        self.assertEqual(ps.split_rev(f"refs/heads/main@sha1:{SHA}"), ("main", SHA))
        with self.assertRaises(ValueError):
            ps.split_rev("main@sha256:abc")


class Live(unittest.TestCase):
    def test_applied_at_only_when_artifact_is_the_applied_revision(self):
        with tempfile.TemporaryDirectory() as d:
            url = "ssh://git@forgejo-ssh:22/VDHICT/cluster-wires.git"
            lv = ps.live(fake_kubectl(d, REV, REV, url))
            self.assertEqual((lv["sha"], lv["branch"], lv["applied_at"]), (SHA, "atlas/x", "2026-12-07T18:03:05Z"))
            self.assertTrue(lv["kustomizations_ready"])
            newer = "atlas/y@sha1:" + "1" * 40
            self.assertIsNone(ps.live(fake_kubectl(d, newer, REV, url))["applied_at"])


class Accepted(unittest.TestCase):
    def test_accepted_from_this_checkout_head(self):
        ac = ps.accepted(str(REPO_ROOT), "HEAD")
        self.assertRegex(ac["accepted_sha"], r"^[0-9a-f]{40}$")
        self.assertRegex(ac["accepted_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertRegex(ac["accepted_commit"], r"^[0-9a-f]{40}$")


class EndToEnd(unittest.TestCase):
    def test_atomic_0644_valid_json_and_error_keeps_old_file(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "state", "cluster-wires-pin.json")
            k = fake_kubectl(d, REV, REV, "ssh://git@h:22/VDHICT/cluster-wires.git")
            script = str(HERE.parent / "cluster-wires-pin-state.py")
            args = ["/usr/bin/python3", "-I", script, "--kubectl", k, "--vdhinfra", str(REPO_ROOT), "--ref", "HEAD",
                    "--out", out]
            self.assertEqual(subprocess.run(args, capture_output=True).returncode, 0)
            data = json.loads(pathlib.Path(out).read_text())
            self.assertEqual(stat.S_IMODE(os.stat(out).st_mode), 0o644)
            for key in ("sha", "branch", "applied_at", "accepted_sha", "accepted_at", "in_sync", "checked_at"):
                self.assertIn(key, data)
            before = pathlib.Path(out).read_text()
            bad = fake_kubectl(d, REV, "garbage", "ssh://git@h:22/VDHICT/cluster-wires.git")
            r = subprocess.run(args[:4] + [bad] + args[5:], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertIn("file not written", r.stderr)
            self.assertEqual(pathlib.Path(out).read_text(), before)
            self.assertEqual(sorted(os.listdir(os.path.dirname(out))), ["cluster-wires-pin.json"])


class Inc20261218002(unittest.TestCase):
    """LNP ssh route, explicit context, stderr in the error line, alert after consecutive failures."""

    def test_kubectl_cmd_ssh_and_context(self):
        self.assertEqual(ps.kubectl_cmd("/k"), ["/k"])
        self.assertEqual(ps.kubectl_cmd("/k", context="admin@vdhinfra"), ["/k", "--context", "admin@vdhinfra"])
        c = ps.kubectl_cmd("/k k", "mini-host", "admin@vdhinfra")
        self.assertEqual(c[:6], ["/usr/bin/ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "mini-host"])
        self.assertEqual(c[6], "'/k k' --context admin@vdhinfra")

    def _setup(self, d, kubectl_body):
        k = pathlib.Path(d, "kubectl")
        k.write_text("#!/bin/sh\n" + kubectl_body)
        k.chmod(0o755)
        al = pathlib.Path(d, "pka-alert")
        al.write_text(f'#!/bin/sh\nprintf "%s|" "$@" >> "{d}/alerts"; echo >> "{d}/alerts"\n')
        al.chmod(0o755)
        script = str(HERE.parent / "cluster-wires-pin-state.py")
        return ["/usr/bin/python3", "-I", script, "--kubectl", str(k), "--vdhinfra", str(REPO_ROOT), "--ref", "HEAD",
                "--out", os.path.join(d, "out", "pin.json"), "--alert-after", "2",
                "--fail-state", os.path.join(d, "st", "failures.json"), "--pka-alert", str(al)]

    def test_stderr_logged_and_alert_after_two_failures_then_ok(self):
        with tempfile.TemporaryDirectory() as d:
            args = self._setup(d, 'echo "dial tcp 1.2.3.4:6443: connect: no route to host" >&2; exit 1\n')
            r = subprocess.run(args, capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertIn("no route to host", r.stderr)
            self.assertFalse(os.path.exists(os.path.join(d, "alerts")))  # one failure: no alert yet
            subprocess.run(args, capture_output=True, text=True)
            alerts = pathlib.Path(d, "alerts").read_text().splitlines()
            self.assertEqual(len(alerts), 1)
            self.assertTrue(alerts[0].startswith("cluster-wires-pin|cluster-wires pin state failing (2 runs)|"))
            self.assertIn("no route to host", alerts[0])
            st = json.loads(pathlib.Path(d, "st", "failures.json").read_text())
            self.assertEqual(st["consecutive"], 2)
            fake_kubectl(d, REV, REV, "ssh://git@h:22/VDHICT/cluster-wires.git")  # now a working kubectl
            r = subprocess.run(args, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(pathlib.Path(d, "alerts").read_text().splitlines()[-1], "--ok|cluster-wires-pin|")
            self.assertEqual(json.loads(pathlib.Path(d, "st", "failures.json").read_text())["consecutive"], 0)
            self.assertEqual(os.listdir(os.path.join(d, "st")), ["failures.json"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
