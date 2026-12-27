"""tsk-2026-11-28-203: run the start screen Job script against a small stand-in for Open WebUI."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

APP = Path(__file__).resolve().parents[2] / "kubernetes/main/apps/family-ai/teamtest/startscherm-test"
TEST, KIND = "hermes-agent-profiel-test", "hermes-agent-profiel-test-kind"
KAN = ",".join(json.loads((APP / "kunnen.json").read_text(encoding="utf-8"))["nu_aan"])
GEHEIM = "GEHEIMTEKST"


def model(mid):
    return {"id": mid, "name": GEHEIM, "base_model_id": "b", "is_active": True, "meta": {"actionIds": ["x"]},
            "params": {"system": GEHEIM + "\n\nDOCUMENTEN\nregel"}, "access_grants": [
                {"principal_type": "group", "principal_id": GEHEIM, "permission": "read"}]}


class Stand:
    def __init__(self, fail_update=False, drop_grants=False):
        self.fail_update, self.drop_grants, self.writes = fail_update, drop_grants, []
        self.models = {i: model(i) for i in (TEST, KIND, "hermes-agent-profiel-1")}

    def handle(self, method, path, raw):
        if path == "/api/v1/auths/signin":
            return 200, {"token": "GEHEIMTOKEN"}
        if path.startswith("/api/v1/models/model?"):
            return 200, self.models[parse_qs(urlsplit(path).query)["id"][0]]
        if path == "/api/v1/models/export":
            return 200, list(self.models.values())
        if path == "/api/v1/models/base":
            return 200, []
        if path == "/api/v1/models/model/update":
            if self.fail_update:
                return 400, {"detail": GEHEIM}
            form = json.loads(raw)
            self.writes.append(form["id"])
            if self.drop_grants:
                form["access_grants"] = []
            self.models[form["id"]] = form
            return 200, form
        if path == "/api/v1/models/model/access/update":
            body = json.loads(raw)
            self.models[body["id"]]["access_grants"] = body["access_grants"]
            return 200, {}
        return 404, {}


def run(stand, modus="zet"):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            code, body = stand.handle(self.command, self.path, raw)
            self.send_response(code)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        do_POST = do_GET

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory() as tmp:   # the layout of the mounted ConfigMap
        for name, dest in (("run.py", "run.py"), ("owui_startscherm.py", "bin/owui_startscherm.py"),
                           ("kunnen.json", "content/kunnen.json"), ("startsuggesties.json", "content/startsuggesties.json")):
            (Path(tmp) / dest).parent.mkdir(exist_ok=True)
            shutil.copy(APP / name, Path(tmp) / dest)
        env = dict(os.environ, OWUI_URL=f"http://127.0.0.1:{server.server_port}", MODUS=modus, KAN=KAN,
                   WEBUI_ADMIN_EMAIL="a@test.invalid", WEBUI_ADMIN_PASSWORD="GEHEIMWACHTWOORD")
        r = subprocess.run([sys.executable, "-I", "-B", str(Path(tmp) / "run.py")], env=env, capture_output=True,
                           text=True, timeout=60)
    server.shutdown()
    server.server_close()
    lines = [json.loads(x) for x in r.stdout.splitlines()]
    seen = {(x["probe_run"]["result"], x["probe_run"]["class"]): x["probe_exit"] for x in lines}
    return r, seen


class StartschermJob(unittest.TestCase):
    def clean(self, r):
        self.assertNotIn("GEHEIM", r.stdout + r.stderr)
        self.assertEqual(r.stderr, "")

    def test_set_then_back_on_the_test_models_only(self):
        stand = Stand()
        r, seen = run(stand)
        self.clean(r)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(seen[("after_tiles", "volwassen")], 12)
        self.assertEqual(seen[("after_tiles", "kind")], 10)
        self.assertEqual(seen[("verify", "errors")], 0)
        self.assertEqual(seen[("result", "pass")], 0)
        self.assertEqual(sorted(stand.writes), [TEST, KIND])
        r, seen = run(stand, "terug")
        self.clean(r)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(seen[("after_tiles", "volwassen")], 0)
        self.assertEqual(seen[("after_block", "kind")], 0)
        self.assertEqual(stand.models[TEST]["params"]["system"], model(TEST)["params"]["system"])

    def test_refused_update_prints_only_the_code(self):
        r, seen = run(Stand(fail_update=True))
        self.clean(r)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(seen[("stopped", "api_400")], 1)

    def test_dropped_grants_are_restored_and_fail(self):
        stand = Stand(drop_grants=True)
        r, seen = run(stand)
        self.clean(r)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(seen[("grants_restored", "models")], 2)
        self.assertEqual(stand.models[TEST]["access_grants"], model(TEST)["access_grants"])

    def test_foreign_tiles_stop_before_any_write(self):
        stand = Stand()
        stand.models[KIND]["meta"]["suggestion_prompts"] = [{"content": GEHEIM}]
        r, seen = run(stand)
        self.clean(r)
        self.assertEqual(seen[("stopped", "foreign_tiles")], 1)
        self.assertEqual(stand.writes, [])


if __name__ == "__main__":
    unittest.main()
