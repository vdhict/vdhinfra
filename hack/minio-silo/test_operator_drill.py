#!/usr/bin/env python3
"""Offline test of the operator drill (proof point 8): the real driver against a small fake of the Kubernetes API,
Postgres and S3. The good run must end in PASS, each planted fault in FAIL at the right step. It tests our script, not
CNPG, VolSync, MinIO or Silo.
"""
import contextlib
import io
import pathlib
import re
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "kubernetes/main/apps/minio-canary/operators/app"))
import driver  # noqa: E402

WAIT = driver.wait


class World:
    def __init__(self, fault, restore_dir, files_dir):
        self.fault, self.restore_dir, self.files_dir = fault, restore_dir, files_dir
        self.replicas, self.label = {driver.SILO: 1, driver.OLD: 1}, {driver.SILO: True, driver.OLD: False}
        self.rows, self.restored, self.failed, self.segment, self.archived = 0, 0, 0, 0, 0
        self.retention, self.tags = "7d", {}
        self.store = {driver.SILO: {}, driver.OLD: {}}

    def front(self):
        return next((n for n, on in self.label.items() if on and self.replicas[n]), None)

    def api(self, method, path, body=None):
        name = path.split("?")[0].rsplit("/", 1)[1]
        if "/pods?" in path:
            server = path.rsplit("%3D", 1)[1]
            pod = {"metadata": {}, "status": {"podIP": server, "conditions": [{"type": "Ready", "status": "True"}]}}
            return {"items": [pod] * self.replicas[server]}
        if "endpointslices" in path:
            return {"items": [{"endpoints": [{"addresses": [self.front()]}]}] if self.front() else []}
        if "/deployments/" in path:
            if "replicas" in body["spec"]:
                self.replicas[name] = body["spec"]["replicas"]
            else:
                self.label[name] = True
            return {}
        if method == "POST":
            made = body["metadata"]["name"]
            assert body["metadata"]["ownerReferences"][0]["uid"] == "u1"
            if body["kind"] == "ReplicationSource":
                self.tags[made] = body["spec"]["trigger"]["manual"]
            if made == "drill-pg-restore":
                self.restored = self.rows - (1000 if self.fault == "gap" else 0)
            if body["kind"] == "ReplicationDestination":
                for n, source in enumerate(sorted(self.files_dir.iterdir())):
                    data = b"x" if self.fault == "file" and n == 0 else source.read_bytes()
                    (self.restore_dir / source.name).write_bytes(data)
                self.tags[made] = "back"
            return {}
        if method == "PATCH":
            if name == "drill-pg":
                if self.fault != "retention":
                    self.retention = None
            else:
                self.tags[name] = body["spec"]["trigger"]["manual"]
            return {}
        if "/clusters/" in path:
            backup = {"barmanObjectStore": {"destinationPath": "s3://cnpg/drill", "data": {}}}
            if self.retention:
                backup["retentionPolicy"] = self.retention
            return {"metadata": {"uid": "u1"},
                    "spec": {"backup": backup, "imageName": "i", "storage": {}, "resources": {}},
                    "status": {"conditions": [{"type": "Ready", "status": "True"}]}}
        if "/backups/" in path:
            bad = self.fault == "backup" and name == "drill-b2"
            return {"status": {"phase": "failed" if bad else "completed"}}
        if "/replication" in path:
            if self.front() or self.fault == "no-control-volsync":
                return {"status": {"lastManualSync": self.tags[name], "latestMoverStatus": {"result": "Successful"}}}
            return {}
        raise AssertionError(path)

    def sql(self, query, host="drill-pg-rw"):
        working = self.front() or self.fault == "no-control-wal"
        if "insert" in query:
            self.rows = int(re.search(r",(\d+)\)", query).group(1))
        elif "pg_switch_wal" in query:
            self.segment += 1
            return f"{self.segment:024d}"
        elif "last_archived_wal" in query:
            if working:
                self.archived = self.segment
            return f"{self.archived:024d}"
        elif "failed_count" in query:
            self.failed += 0 if working else 1
            return str(self.failed)
        elif "pg_ls_dir" in query:
            return "0" if working else "2"
        elif "generate_series(1,6000)" in query:
            return "6000 abc"
        elif query == driver.ROWS:
            count = self.restored if host == "drill-pg-restore-rw" else self.rows
            return f"{count} abc"
        return "1"


class Store:
    def __init__(self, world, server):
        self.data = world.store[server]

    def make_bucket(self, bucket):
        self.data.setdefault(bucket, {"object": b"data"})
        return True

    def list(self, bucket):
        return list(self.data[bucket])

    def get(self, bucket, key):
        return self.data[bucket][key]

    def put(self, bucket, key, data):
        self.data[bucket][key] = data
        return 200


def drill(fault):
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        driver.FILES, driver.RESTORE = root / "files", root / "restore"
        driver.FILES.mkdir()
        driver.RESTORE.mkdir()
        driver.TERMINATION = str(root / "message")
        driver.HELD, driver.PAUSE = 0.05, 0.01
        driver.facts.clear()
        world = World(fault, driver.RESTORE, driver.FILES)
        driver.api, driver.sql = world.api, world.sql
        driver.client = lambda server: Store(world, server)
        driver.wait = lambda what, check, seconds=300: WAIT(what, check, 0.2)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = driver.main()
        return code, pathlib.Path(driver.TERMINATION).read_bytes()


class Drill(unittest.TestCase):
    def test_good_run_passes(self):
        code, message = drill("")
        self.assertEqual(code, 0, message)
        self.assertTrue(message.startswith(b"DRILL=PASS"), message)
        self.assertLessEqual(len(message), 600)

    def test_each_planted_fault_fails(self):
        for fault, where in (("no-control-wal", "2-silo-gone"), ("no-control-volsync", "2-silo-gone"),
                             ("retention", "3-retention"), ("backup", "4-old-in-front"), ("gap", "5-restore"),
                             ("file", "5-restore")):
            with self.subTest(fault):
                code, message = drill(fault)
                self.assertEqual(code, 1, message)
                self.assertTrue(message.startswith(f"DRILL=FAIL step={where}".encode()), message)
                self.assertLessEqual(len(message), 600)


if __name__ == "__main__":
    unittest.main(verbosity=2)
