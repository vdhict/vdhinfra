"""Run the one-off test2 Job against a local Open WebUI stand-in."""
import ast
import contextlib
import hashlib
import io
import json
import os
import runpy
import signal
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

DIR = Path(__file__).resolve().parents[2] / "kubernetes/main/apps/family-ai/teamtest/voortgang-testid2"
TEST = ("hermes-agent-profiel-test", "hermes-agent-profiel-test-kind")
FAM = "hermes-agent-profiel-1"
FID, OUD, BASIS = "gezin_voortgang_test2", "gezin_voortgang_test", "gezin_voortgang"
CREATE = "/api/v1/functions/create"
FUNC = "/api/v1/functions/id/" + FID
UPDATE = "/api/v1/models/model/update"


def model(mid, fid):
    return {"id": mid, "name": mid, "base_model_id": None, "params": {}, "is_active": True,
            "meta": {"filterIds": ["before", fid, "after"], "description": mid},
            "access_grants": [{"principal_id": "keep"}]}


class Stand:
    def __init__(self, fid=OUD):
        self.models = {mid: model(mid, fid) for mid in TEST}
        self.models[FAM] = model(FAM, BASIS)
        self.functions = {OUD: {"id": OUD}, BASIS: {"id": BASIS}}
        self.writes = []
        self.calls = []
        self.fault = None

    def handle(self, method, path, body):
        self.calls.append((method, path))
        if (method, path) == ("POST", "/api/v1/auths/signin"):
            return 200, {"token": "private-token"}
        if method == "GET":
            if path == "/api/v1/auths/signout":
                if self.fault == "signout":
                    self.fault = None
                    return 500, None
                return 200, None
            if path == "/api/v1/models/export":
                return 200, [self.models[m] for m in TEST if m in self.models]
            if path == "/api/v1/models/base":
                return 200, [self.models[FAM]]
            if path == "/api/v1/functions/":
                return 200, [{"id": i} for i in self.functions]
            if path == FUNC and FID in self.functions:
                return 200, self.functions[FID]
            return 404, None
        self.writes.append((path, body))
        if method != "POST":
            return 405, None
        if path == CREATE:
            self.functions[body["id"]] = dict(body, is_active=False, is_global=self.fault == "global")
        elif path == FUNC + "/toggle":
            self.functions[FID]["is_active"] ^= True
            if self.fault == "content":
                self.functions[FID]["content"] = "changed"
        elif path == UPDATE:
            mid = body["id"]
            if self.fault == "second" and mid == TEST[1]:
                return 500, None
            self.models[mid].update(body)
            if self.fault == "drift":
                self.models[FAM]["name"] = "changed"
            if self.fault == "term":
                self.fault = None
                signal.raise_signal(signal.SIGTERM)
        else:
            return 404, None
        return 200, None


class Test(unittest.TestCase):
    def run_job(self, stand, action="install", rc=0):
        def urlopen(req, timeout):
            body = json.loads(req.data) if req.data else None
            code, result = stand.handle(req.get_method(), req.selector, body)
            if code != 200:
                raise urllib.error.HTTPError(req.full_url, code, "API error", {}, None)
            return io.BytesIO(json.dumps(result).encode())

        env = dict(ACTION=action, WEBUI_ADMIN_EMAIL="a@b", WEBUI_ADMIN_PASSWORD="private-password")
        log = io.StringIO()
        previous = signal.getsignal(signal.SIGTERM)
        try:
            with patch.dict(os.environ, env), patch("urllib.request.urlopen", urlopen), \
                    contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                try:
                    runpy.run_path(str(DIR / "install.py"), run_name="__main__")
                    status = 0
                except SystemExit as exc:
                    status = exc.code if isinstance(exc.code, int) else 1
                    print(exc.code)
        finally:
            signal.signal(signal.SIGTERM, previous)
        output = log.getvalue()
        self.assertNotIn("private-password", output)
        self.assertNotIn("private-token", output)
        self.assertEqual(status, rc, output)
        self.assertEqual(stand.calls[-1], ("GET", "/api/v1/auths/signout"))
        for path, body in stand.writes:
            self.assertNotIn("access_grants", body or {})
            if path == UPDATE:
                self.assertIn(body["id"], TEST)

    def test_install(self):
        s = Stand()
        self.run_job(s)
        self.assertEqual([p for p, _ in s.writes], [CREATE, FUNC + "/toggle", UPDATE, UPDATE])
        self.assertNotIn("is_global", s.writes[0][1])
        self.assertTrue(s.functions[FID]["is_active"])
        self.assertEqual(s.functions[FID]["content"], (DIR / "voortgang.py").read_text())
        self.assertEqual(s.models, Stand(FID).models)

    def test_existing_function(self):
        s = Stand()
        s.functions[FID] = {"id": FID}
        self.run_job(s, rc=1)
        self.assertEqual(s.writes, [])

    def test_preflight(self):
        for mid, ids in [(TEST[1], []), (TEST[1], [OUD, OUD]), (TEST[0], [OUD, BASIS]),
                         (TEST[0], [OUD, FID]), (FAM, [FID]), (TEST[1], None)]:
            with self.subTest(mid=mid, ids=ids):
                s = Stand()
                if ids is None:
                    del s.models[mid]
                else:
                    s.models[mid]["meta"]["filterIds"] = ids
                self.run_job(s, rc=1)
                self.assertEqual(s.writes, [])

    def test_function_readback(self):
        for fault, paths in [("global", [CREATE]), ("content", [CREATE, FUNC + "/toggle"])]:
            with self.subTest(fault=fault):
                s = Stand()
                s.fault = fault
                self.run_job(s, rc=1)
                self.assertEqual([p for p, _ in s.writes], paths)

    def test_undo(self):
        for fault in ("second", "term", "drift", "signout"):
            with self.subTest(fault=fault):
                s = Stand()
                s.fault = fault
                self.run_job(s, rc=1)
                self.assertTrue(s.functions[FID]["is_active"])
                for mid in TEST:
                    self.assertEqual(s.models[mid], model(mid, OUD))
                self.assertEqual([p for p, _ in s.writes if p != UPDATE], [CREATE, FUNC + "/toggle"])
                self.assertEqual([b["id"] for p, b in s.writes if p == UPDATE][:2],
                                 [TEST[0], TEST[0] if fault == "term" else TEST[1]])

    def test_rollback(self):
        s = Stand(FID)
        self.run_job(s, "rollback")
        self.assertEqual([p for p, _ in s.writes], [UPDATE, UPDATE])
        self.assertEqual(s.models, Stand().models)
        self.assertFalse(any("/functions/" in p for _, p in s.calls))
        s.writes.clear()
        self.run_job(s, "rollback")
        self.assertEqual(s.writes, [])

    def test_rollback_refuses_ambiguous_state(self):
        s = Stand(FID)
        s.models[TEST[1]]["meta"]["filterIds"].append(OUD)
        self.run_job(s, "rollback", rc=1)
        self.assertEqual(s.writes, [])

    def test_filter(self):
        source = (DIR / "voortgang.py").read_bytes()
        self.assertEqual(hashlib.sha256(source).hexdigest(),
                         "88af96501b6717af887ff424212db57728b6c6b1840b2e4e731f13cf00132e8e")
        compile(source, "voortgang.py", "exec")
        tekst = next(n.value for n in ast.parse(source).body if isinstance(n, ast.Assign)
                     and isinstance(n.targets[0], ast.Name) and n.targets[0].id == "TEKST")
        self.assertEqual(set(ast.literal_eval(tekst)), set(TEST))

    def test_kustomization(self):
        text = (DIR / "kustomization.yaml").read_text()
        self.assertEqual([line.strip() for line in text.splitlines() if line.strip().startswith("- ./")],
                         ["- ./job.yaml", "- ./install.py", "- ./voortgang.py"])
        self.assertNotIn("networkpolicy", text.lower())
        self.assertFalse((DIR / "networkpolicy.yaml").exists())


if __name__ == "__main__":
    unittest.main()
