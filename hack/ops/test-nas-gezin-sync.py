#!/usr/bin/env python3
"""Offline tests of the nas-gezin-sync manifests and copy script (tsk-2026-09-26-005)."""
import contextlib
import importlib.util
import io
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

import yaml

SRC = pathlib.Path(__file__).resolve().parents[2] / "kubernetes/main/apps/family-ai/nas-gezin-sync/app/files/sync.py"
spec = importlib.util.spec_from_file_location("sync", SRC)
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


class Manifests(unittest.TestCase):
    def test_canary_never_mounts_the_real_family_share(self):
        app = SRC.parents[1]
        for f in ("cronjob.yaml", "pv.yaml", "kustomization.yaml"):
            code = "\n".join(x for x in (app / f).read_text().splitlines() if not x.lstrip().startswith("#"))
            for word in ("/volume1/gezin\n", "/nas/gezin", "nas-gezin-for-test", "../gezin"):
                self.assertNotIn(word, code + "\n", f)

    def build(self, *components):
        with tempfile.TemporaryDirectory() as t:
            d = pathlib.Path(t) / "x"
            shutil.copytree(SRC.parents[2], d, ignore=shutil.ignore_patterns("__pycache__"))
            if components:
                with open(d / "app/kustomization.yaml", "a") as k:
                    k.write("components:\n" + "".join(f"  - ../{c}\n" for c in components))
            return subprocess.check_output(["kustomize", "build", str(d / "app")], text=True)

    @unittest.skipUnless(shutil.which("kustomize"), "kustomize not installed")
    def test_family_share_component_switches_on(self):
        off, on = self.build(), self.build("gezin")
        self.assertEqual((off.count("kind: PersistentVolume\n"), on.count("kind: PersistentVolume\n")), (1, 2))
        self.assertEqual((off.count("/nas/gezin"), on.count("/nas/gezin")), (0, 2))  # argument and mount
        self.assertEqual(on.count("readOnly: true") - off.count("readOnly: true"), 3)  # PV, mount and volume

    def test_components_off_by_default(self):
        self.assertFalse(yaml.safe_load((SRC.parents[1] / "kustomization.yaml").read_text()).get("components"))
        parent = yaml.safe_load((SRC.parents[3] / "kustomization.yaml").read_text())
        self.assertNotIn("./nas-gezin-sync/install.yaml", parent["resources"])

    @unittest.skipUnless(shutil.which("kustomize"), "kustomize not installed")
    def test_profile_components(self):
        def resources(*components):
            return {(r["kind"], r["metadata"]["name"]): r for r in yaml.safe_load_all(self.build(*components))}

        off = resources()
        self.assertEqual(len(off), 5)  # test job, PV, PVC, script and network policy
        self.assertIs(off["CronJob", "nas-gezin-sync-test"]["spec"]["suspend"], True)

        combined = off.copy()
        for n in (1, 2, 3):
            profile = f"profiel-{n}"
            with self.subTest(profile=profile):
                on = resources(profile)
                self.assertEqual({key: on[key] for key in off}, off)
                self.assertEqual(len(on), len(off) + 5)
                combined.update(on)
                self.check_profile(n, on)
        self.assertEqual(resources("profiel-1", "profiel-2", "profiel-3"), combined)

    def check_profile(self, n, on):
        profile = f"profiel-{n}"
        canary = on["CronJob", "nas-gezin-sync-test"]["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        name = f"nas-gezin-sync-{profile}"
        job = on["CronJob", name]["spec"]
        self.assertIs(job["suspend"], True)
        template = job["jobTemplate"]["spec"]["template"]
        labels = template["metadata"]["labels"]
        self.assertEqual(labels["app.kubernetes.io/name"], "nas-gezin-sync")
        self.assertEqual(labels["app.kubernetes.io/instance"], name)
        pod = template["spec"]
        affinity, = pod["affinity"]["podAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
        self.assertEqual(affinity["topologyKey"], "kubernetes.io/hostname")
        self.assertEqual(affinity["labelSelector"]["matchLabels"],
                         {"app.kubernetes.io/name": "hermes", "app.kubernetes.io/instance": f"hermes-{profile}"})
        volumes = {v["name"]: v for v in pod["volumes"]}
        container, = pod["containers"]
        mounts = {m["name"]: m for m in container["volumeMounts"]}
        self.assertEqual(container["command"],
                         ["python3", "-I", "/script/sync.py", "/work", "/nas/home:school", "/nas/gezin:gezin"])
        self.assertEqual(mounts["workspace"], {"name": "workspace", "mountPath": "/work", "subPath": "workspace"})
        self.assertEqual(volumes["workspace"]["persistentVolumeClaim"], {"claimName": f"hermes-profiel-data-{n}"})
        self.assertEqual(set(volumes), {"workspace", "script", "tmp", "nas-home", "nas-gezin"})
        self.assertIn(("ConfigMap", volumes["script"]["configMap"]["name"]), on)
        for key in ("securityContext", "automountServiceAccountToken", "enableServiceLinks", "initContainers"):
            self.assertEqual(pod[key], canary[key])
        for key in ("image", "securityContext"):
            self.assertEqual(container[key], canary["containers"][0][key])
        for source, claim, path in (("home", f"nas-gezin-{profile}-nfs-ro", f"/volume1/gezin-{profile}"),
                                    ("gezin", f"nas-gezin-for-{profile}-nfs-ro", "/volume1/gezin")):
            volume = f"nas-{source}"
            self.assertEqual(mounts[volume], {"name": volume, "mountPath": f"/nas/{source}", "readOnly": True})
            self.assertEqual(volumes[volume]["persistentVolumeClaim"], {"claimName": claim, "readOnly": True})
            pv = on["PersistentVolume", claim]["spec"]
            self.assertEqual(on["PersistentVolumeClaim", claim]["metadata"]["namespace"], "family-ai")
            pvc = on["PersistentVolumeClaim", claim]["spec"]
            self.assertEqual(pv["nfs"], {"server": "${NFS_SERVER}", "path": path, "readOnly": True})
            self.assertEqual(pv["mountOptions"], on["PersistentVolume", "nas-gezin-test-nfs-ro"]["spec"]["mountOptions"])
            self.assertIn("ro", pv["mountOptions"])
            self.assertEqual(pv["claimRef"], {"name": claim, "namespace": "family-ai"})
            self.assertEqual(pvc["volumeName"], claim)
            for spec in (pv, pvc):
                self.assertEqual(spec["accessModes"], ["ReadOnlyMany"])
                self.assertEqual(spec["storageClassName"], "")


class T(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        b = pathlib.Path(self.t.name)
        self.data, self.share = b / "data", b / "share"
        self.ws = self.data / "workspace"
        self.ws.mkdir(parents=True)
        self.share.mkdir()
        (self.data / "config.yaml").write_text("own")
        self.old = {k: getattr(sync, k) for k in ("MAX_FILE", "MAX_TOTAL", "MAX_FILES", "MIN_FREE")}
        self.addCleanup(lambda: [setattr(sync, k, v) for k, v in self.old.items()])
        sync.MIN_FREE = 0

    def run_sync(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = sync.main([str(self.ws), f"{self.share}:gezin"])
        return rc, out.getvalue()

    def put(self, rel, text="x", mtime=1000):
        p = self.share / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        os.utime(p, (mtime, mtime))

    def test_copies_odd_names_and_keeps_newer(self):
        for n in ("a.txt", "d/e/-rf", "d/new\nline", "sp ace/é.txt"):
            self.put(n, n)
        self.assertEqual(self.run_sync()[0], 0)
        self.assertEqual((self.ws / "gezin/d/new\nline").read_text(), "d/new\nline")
        (self.ws / "gezin/a.txt").write_text("edited here")
        rc, out = self.run_sync()
        self.assertIn("copied=0", out)
        self.assertEqual((self.ws / "gezin/a.txt").read_text(), "edited here")
        self.put("a.txt", "v2", mtime=4_000_000_000)
        self.run_sync()
        self.assertEqual((self.ws / "gezin/a.txt").read_text(), "v2")

    def test_never_deletes(self):
        (self.ws / "gezin").mkdir()
        (self.ws / "gezin/own.txt").write_text("own")
        self.put("a.txt")
        self.run_sync()
        self.assertTrue((self.ws / "gezin/own.txt").exists())

    def test_target_symlink_is_refused(self):
        (self.ws / "gezin").symlink_to(self.data)
        self.put("config.yaml", "hostile")
        rc, out = self.run_sync()
        self.assertEqual(rc, 1)
        self.assertEqual((self.data / "config.yaml").read_text(), "own")

    def test_nested_and_file_symlinks_are_refused(self):
        (self.ws / "gezin").mkdir()
        (self.ws / "gezin/sub").symlink_to(self.data)
        (self.ws / "gezin/f").symlink_to(self.data / "config.yaml")
        (self.ws / "gezin" / sync.TMP).symlink_to(self.data / "config.yaml")
        self.put("sub/config.yaml", "hostile")
        self.put("f", "hostile", mtime=4_000_000_000)
        self.put("good", "good")
        rc, out = self.run_sync()
        self.assertEqual(rc, 1)
        self.assertIn("refused=2", out)
        self.assertEqual((self.data / "config.yaml").read_text(), "own")
        self.assertEqual((self.ws / "gezin/good").read_text(), "good")

    def test_share_symlink_and_pipe_are_ignored(self):
        (self.share / "l").symlink_to(self.data / "config.yaml")
        (self.share / "ld").symlink_to(self.data)
        os.mkfifo(self.share / "p")
        self.assertEqual(self.run_sync()[0], 0)
        self.assertEqual(os.listdir(self.ws / "gezin"), [])

    def test_limits(self):
        sync.MAX_FILE = 10
        self.put("big", "x" * 11)
        rc, out = self.run_sync()
        self.assertEqual((rc, "too_big=1" in out, "copied=0" in out), (0, True, True))
        for i in range(5):
            self.put(f"f{i}", "x" * 10)
        sync.MAX_TOTAL = 25
        for _ in range(2):  # the total counts what is already there, so a second run adds nothing either
            rc, out = self.run_sync()
            self.assertEqual((rc, "total limit" in out), (1, True))
            self.assertEqual(len(os.listdir(self.ws / "gezin")), 2)
        sync.MAX_TOTAL, sync.MAX_FILES = 10**9, 3
        self.assertEqual(self.run_sync()[0], 1)
        self.assertEqual(len(os.listdir(self.ws / "gezin")), 3)

    def test_directories_count_too(self):
        sync.MAX_FILES = 10
        for i in range(30):
            (self.share / f"d{i:02}").mkdir()
        for _ in range(2):
            rc, out = self.run_sync()
            self.assertEqual((rc, "total limit" in out), (1, True))
            self.assertEqual(len(os.listdir(self.ws / "gezin")), 10)

    def test_free_space_stays(self):
        sync.MIN_FREE = 1 << 60
        self.put("a")
        rc, out = self.run_sync()
        self.assertEqual((rc, "free space limit" in out), (1, True))

    def test_log_has_no_file_names_and_missing_share_fails(self):
        self.put("PRIVE-naam.txt")
        self.assertNotIn("PRIVE", self.run_sync()[1])
        self.share = self.share / "weg"
        rc, out = self.run_sync()
        self.assertEqual((rc, "errno 2" in out), (1, True))


if __name__ == "__main__":
    unittest.main()
