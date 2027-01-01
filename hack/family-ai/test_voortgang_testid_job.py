"""Exercise install, reuse, rollback and automatic undo against a fake Open WebUI that preserves omitted grants."""
import copy
import io
import json
import os
import runpy
import shutil
import signal
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

DIR = Path(__file__).resolve().parents[2] / "kubernetes/main/apps/family-ai/teamtest/voortgang-testid"
TEST = ("hermes-agent-profiel-test", "hermes-agent-profiel-test-kind")
FAM = "hermes-agent-profiel-1"
BASIS, OLD, NEW = "gezin_voortgang", "gezin_voortgang_test", "gezin_voortgang_test2"
CREATE = "/api/v1/functions/create"
TOGGLE = f"/api/v1/functions/id/{NEW}/toggle"
UPDATE = "/api/v1/models/model/update"


def model(mid):
    return {"id": mid, "name": mid, "base_model_id": None, "params": {"seed": 3},
            "meta": {"tags": [], "filterIds": ["a", OLD if mid in TEST else BASIS, "b"]},
            "access_grants": [{"principal_type": "group", "principal_id": g, "permission": "read"} for g in ("1", "2")],
            "is_active": True}


class Test(unittest.TestCase):
    def setUp(self):
        self.writes, self.fault = [], None
        self.models = {m: model(m) for m in (FAM,) + TEST}
        self.functions = {i: {"id": i, "content": i, "is_active": True, "is_global": False} for i in (OLD, BASIS)}
        self.before = copy.deepcopy(self.models)
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))

    def handle(self, method, path, body):
        mid = body.get("id")
        if method != "GET" and path != "/api/v1/auths/signin":
            self.writes.append((method, path, mid))
        if path == "/api/v1/auths/signin":
            return {"token": "t"}
        if path == "/api/v1/models/export":
            # Row ids, grant order and timestamps are not part of a model update.
            return [dict(m, updated_at=len(self.writes),
                         access_grants=[dict(g, id=i) for i, g in enumerate(reversed(m["access_grants"]))])
                    for m in self.models.values()]
        if path == "/api/v1/models/base":
            return [self.models[FAM]]
        if path == "/api/v1/functions/":
            return [{"id": i} for i in self.functions]
        if path.startswith("/api/v1/functions/id/") and method == "GET":
            return self.functions[path.rsplit("/", 1)[1]]
        if path == CREATE:
            if self.fault == "race":
                self.functions[NEW] = dict(self.functions[OLD], id=NEW, content="anders")
                self.models[TEST[0]]["meta"]["filterIds"][1] = NEW
            if mid in self.functions:
                raise self.enterContext(urllib.error.HTTPError(path, 400, "bestaat al", {}, None))
            self.functions[mid] = dict(body, is_active=False, is_global=body.get("is_global", False))
            if self.fault == "content":
                self.functions[mid]["content"] = "anders"
        elif path == TOGGLE:
            if self.fault != "stuck":
                self.functions[NEW]["is_active"] ^= True
        elif path == UPDATE:
            self.assertNotIn("access_grants", body)
            if self.fault == "concurrent" and mid == TEST[0] and NEW in body["meta"]["filterIds"]:
                self.models[mid]["access_grants"][0]["permission"] = "write"
            if self.fault == "fresh" and mid == TEST[0]:
                self.models[TEST[1]]["params"]["seed"] = 4
            if (self.fault in ("second", "grant") and mid == TEST[1]) or (
                self.fault == "undo" and OLD in body["meta"]["filterIds"]
            ):
                raise self.enterContext(urllib.error.HTTPError(path, 500, "mislukt", {}, None))
            self.models[mid] = dict(body, access_grants=self.models[mid]["access_grants"])
            if self.fault in ("family", "undo"):
                self.models[FAM]["name"] = "anders"
            if self.fault == "term":
                self.fault = None
                signal.raise_signal(signal.SIGTERM)
            if self.fault == "grant" and NEW in body["meta"]["filterIds"]:
                self.models[TEST[1]]["access_grants"][0]["permission"] = "write"
        return None

    def urlopen(self, req, timeout):
        result = self.handle(req.method, req.selector, json.loads(req.data) if req.data else {})
        return io.BytesIO(json.dumps(result).encode())

    def job(self, action="install", rc=0):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as t:   # the layout of the ConfigMap items in job.yaml
            for src, dst in (("owui-voortgang-test.py", "bin/owui-voortgang-test.py"), ("run.py", "run.py"),
                             ("voortgang.py", "owui/voortgang.py"), ("teksten.json", "content/teksten.json"),
                             ("test-volwassen.json", "content/test-profielen/test-volwassen/profile.json"),
                             ("test-kind.json", "content/test-profielen/test-kind/profile.json")):
                Path(t, dst).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(DIR / src, Path(t, dst))
            env = dict(JOB_DIR=t, ACTION=action, WEBUI_ADMIN_EMAIL="a@b", WEBUI_ADMIN_PASSWORD="p")
            with patch.dict(os.environ, env), patch("urllib.request.urlopen", self.urlopen), redirect_stdout(out):
                with self.assertRaises(SystemExit) as exc:
                    runpy.run_path(str(Path(t, "run.py")), run_name="__main__")
        self.assertNotIn("STATE ", out.getvalue())
        self.assertEqual(exc.exception.code, rc, out.getvalue())
        for method, path, mid in self.writes:
            self.assertEqual(method, "POST")
            self.assertIn((path, mid), [(CREATE, NEW), (TOGGLE, None), (UPDATE, TEST[0]), (UPDATE, TEST[1])])
        return out.getvalue()

    def test_install_then_rollback(self):
        functions = copy.deepcopy(self.functions)
        self.job()
        new = self.functions[NEW]
        self.assertTrue(new["is_active"])
        self.assertFalse(new["is_global"])
        self.assertIn("version: 1.3.0", new["content"])
        self.assertNotIn("{{TEKST}}", new["content"])
        self.assertEqual(self.functions, {**functions, NEW: new})
        expected = copy.deepcopy(self.before)
        for mid in TEST:
            expected[mid]["meta"]["filterIds"][1] = NEW
        self.assertEqual(self.models, expected)
        self.assertEqual([p for _, p, _ in self.writes], [CREATE, TOGGLE, UPDATE, UPDATE])
        functions = copy.deepcopy(self.functions)
        functions[NEW]["is_active"] = False
        self.writes.clear()
        self.job("rollback")
        self.assertEqual([p for _, p, _ in self.writes], [UPDATE, UPDATE, TOGGLE])
        self.assertEqual((self.models, self.functions), (self.before, functions))
        self.writes.clear()
        self.job("rollback")
        self.assertFalse(self.writes)

    def test_rollback_global(self):
        self.job()
        self.functions[NEW]["is_global"] = True
        self.assertIn("globaal", self.job("rollback", 1))
        self.assertEqual(self.models, self.before)
        self.assertFalse(self.functions[NEW]["is_active"])
        self.writes.clear()
        self.assertIn("globaal", self.job("rollback", 1))
        self.assertFalse(self.writes)

    def test_rollback_verifies_inactive(self):
        self.job("rollback")  # Absent test2 needs no toggle.
        self.assertFalse(self.writes)
        self.job()
        self.fault = "stuck"
        self.assertIn("inactief", self.job("rollback", 1))
        self.assertEqual(self.models, self.before)

    def test_reinstall(self):
        self.job()
        for active in (False, True):
            self.job("rollback")
            self.functions[NEW]["is_active"] = active
            self.writes.clear()
            self.job()
            self.assertEqual([p for _, p, _ in self.writes], ([] if active else [TOGGLE]) + [UPDATE, UPDATE])
            self.assertTrue(self.functions[NEW]["is_active"])

    def test_refuse_global_or_changed_copy(self):
        self.job()
        self.job("rollback")
        self.writes.clear()
        self.functions[NEW]["is_global"] = True
        self.job(rc=1)
        self.functions[NEW]["is_global"] = False
        self.functions[NEW]["content"] += " "
        self.job(rc=1)
        self.assertFalse(self.writes)

    def test_undo_reinstall(self):
        self.job()
        self.job("rollback")
        self.fault = "second"
        for active in (False, True):
            self.functions[NEW]["is_active"] = active
            self.writes.clear()
            self.assertIn("volledig teruggedraaid", self.job(rc=1))
            self.assertEqual(self.functions[NEW]["is_active"], active)
            self.assertEqual([p for _, p, _ in self.writes].count(TOGGLE), 0 if active else 2)
            self.assertEqual(self.models, self.before)

    def test_fresh_model(self):
        self.fault = "fresh"
        self.job()
        self.assertEqual(self.models[TEST[1]]["params"]["seed"], 4)

    def test_undo(self):
        for fault, error in (("second", "500"), ("term", "SIGTERM"), ("family", FAM)):
            with self.subTest(fault=fault):
                self.fault = fault
                output = self.job(rc=1)
                self.assertIn(error, output)
                self.assertIn("volledig teruggedraaid", output)
                self.assertFalse(self.functions.pop(NEW)["is_active"])
                if fault == "family":
                    self.before[FAM]["name"] = "anders"
                self.assertEqual(self.models, self.before)

    def test_concurrent_grant_survives_install_and_undo(self):
        self.fault = "concurrent"
        self.assertIn("meer veranderd dan de filters", self.job(rc=1))
        self.assertEqual(self.models[TEST[0]]["access_grants"][0]["permission"], "write")
        self.assertEqual(self.models[TEST[0]]["meta"], self.before[TEST[0]]["meta"])
        self.assertFalse(self.functions[NEW]["is_active"])

    def test_undo_detects_changed_grant(self):
        self.fault = "grant"
        output = self.job(rc=1)
        self.assertIn("500", output)
        self.assertIn("NIET volledig", output)
        for mid in TEST:
            self.assertEqual(self.models[mid]["meta"], self.before[mid]["meta"])
        self.assertNotEqual(self.models[TEST[1]]["access_grants"], self.before[TEST[1]]["access_grants"])

    def test_partial_rollback(self):
        self.fault = "undo"
        self.assertIn("NIET volledig", self.job(rc=1))
        self.models[TEST[1]] = self.before[TEST[1]]
        self.fault = None
        self.writes.clear()
        self.job("rollback")
        self.assertEqual(self.writes, [("POST", UPDATE, TEST[0])])

    def test_create_conflict_or_wrong_content(self):
        for fault, error in (("content", "andere inhoud"), ("race", "400")):
            self.fault = fault
            self.assertIn(error, self.job(rc=1))
            self.assertEqual(self.writes, [("POST", CREATE, NEW)])
            self.assertEqual(self.functions.pop(NEW)["content"], "anders")
            self.writes.clear()

    def test_refuse_without_writes(self):
        self.functions[NEW] = dict(self.functions[OLD], id=NEW)
        self.job(rc=1)
        del self.functions[NEW]
        self.models[TEST[0]]["meta"]["filterIds"] = [NEW]
        self.job(rc=1)
        self.models = copy.deepcopy(self.before)
        self.functions[BASIS]["is_global"] = True
        self.job(rc=1)
        self.functions[BASIS]["is_global"] = False
        for action in ("install", "rollback"):
            self.functions[OLD]["is_global"] = True
            self.job(action, 1)
            old = self.functions.pop(OLD)
            self.job(action, 1)
            self.functions[OLD] = dict(old, is_global=False)
            for fid in (OLD, NEW):
                self.models[FAM]["meta"]["filterIds"] = [fid]
                self.job(action, 1)
            self.models = copy.deepcopy(self.before)
            for filters in ([], [OLD, OLD], [OLD, NEW], [OLD, BASIS], [NEW, NEW]):
                self.models[TEST[1]]["meta"]["filterIds"] = filters
                self.job(action, 1)
            del self.models[TEST[1]]
            self.job(action, 1)
            self.models = copy.deepcopy(self.before)
        self.assertFalse(self.writes)


if __name__ == "__main__":
    unittest.main()
