"""tsk-2026-11-28-203: run the start screen Job script against a small stand-in for Open WebUI."""
import copy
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

APP = Path(__file__).resolve().parents[2] / "kubernetes/main/apps/family-ai/teamtest/startscherm-profielen"
TEST, KIND = "hermes-agent-profiel-test", "hermes-agent-profiel-test-kind"
PROFIELEN = [f"hermes-agent-profiel-{n}" for n in (1, 4, 3, 2)]
DATA = json.loads((APP / "startsuggesties.json").read_text(encoding="utf-8"))
KAN = ",".join(json.loads((APP / "kunnen.json").read_text(encoding="utf-8"))["nu_aan"])
GEHEIM = "GEHEIMTEKST"


def model(mid):
    return {"id": mid, "name": GEHEIM, "base_model_id": "b", "is_active": True, "meta": {"actionIds": ["x"]},
            "params": {"system": GEHEIM + "\n\nDOCUMENTEN\nregel"}, "access_grants": [
                {"principal_type": "group", "principal_id": "group-id", "extra": GEHEIM, "permission": "read"}]}


class Stand:
    def __init__(self, fail_update=None, drop_grants=False, fail_restore=False, fail_after=False):
        self.fail_update, self.drop_grants, self.writes = fail_update, drop_grants, []
        self.fail_restore, self.fail_after = fail_restore, fail_after
        self.models = {i: model(i) for i in [*PROFIELEN, TEST, KIND]}
        for mid in (TEST, KIND):
            self.models[mid]["meta"]["suggestion_prompts"] = [{"content": GEHEIM}]
            self.models[mid]["params"]["system"] += "\nWAT JE KUNT\nGEHEIM\nEINDE WAT JE KUNT"

    def handle(self, method, path, raw):
        if path == "/api/v1/auths/signin":
            return 200, {"token": "GEHEIMTOKEN"}
        if path.startswith("/api/v1/models/model?"):
            return 200, self.models.get(parse_qs(urlsplit(path).query)["id"][0])
        if path == "/api/v1/models/export":
            return 200, list(self.models.values())
        if path == "/api/v1/models/base":
            return 200, []
        if path == "/api/v1/models/model/update":
            form = json.loads(raw)
            if self.fail_update == form["id"]:
                return 400, {"detail": GEHEIM}
            self.writes.append(form["id"])
            if self.drop_grants:
                form["access_grants"] = []
            self.models[form["id"]] = form
            if self.fail_after and len(self.writes) == 1:
                return 500, {"detail": GEHEIM}
            return 200, form
        if path == "/api/v1/models/model/access/update":
            if self.fail_restore:
                return 403, {"detail": GEHEIM}
            body = json.loads(raw)
            self.models[body["id"]]["access_grants"] = body["access_grants"]
            return 200, {}
        return 404, {}


def run(stand, modus="zet", bad_path=False):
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

    server = ThreadingHTTPServer(("localhost", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory() as tmp:   # the layout of the mounted ConfigMap
        for name, dest in (("run.py", "run.py"), ("owui_startscherm.py", "bin/owui_startscherm.py"),
                           ("kunnen.json", "content/kunnen.json"), ("startsuggesties.json", "content/startsuggesties.json")):
            (Path(tmp) / dest).parent.mkdir(exist_ok=True)
            shutil.copy(APP / name, Path(tmp) / dest)
        log = Path(tmp) / "termination"
        env = dict(os.environ, TERMINATION_LOG=tmp if bad_path else str(log), OWUI_URL=f"http://localhost:{server.server_port}", MODUS=modus, KAN=KAN,
                   WEBUI_ADMIN_EMAIL="admin", WEBUI_ADMIN_PASSWORD="GEHEIMWACHTWOORD")
        r = subprocess.run([sys.executable, "-I", "-B", str(Path(tmp) / "run.py")], env=env, capture_output=True,
                           text=True, timeout=60)
        stand.log = log.read_text() if log.exists() else None
    server.shutdown()
    server.server_close()
    lines = [json.loads(x) for x in r.stdout.splitlines()]
    seen = {(x["probe_run"]["result"], x["probe_run"]["class"]): x["probe_exit"] for x in lines}
    return r, seen


class StartschermJob(unittest.TestCase):
    def check_run(self, stand, modus="zet", code=1, saved=False, bad_path=False):
        r, seen = run(stand, modus, bad_path)
        self.assertNotIn("GEHEIM", r.stdout + r.stderr)
        self.assertEqual(r.stderr, "")
        self.assertEqual(r.returncode, code, r.stdout)
        for result, klass in seen:
            self.assertRegex(klass, r"^[A-Za-z][A-Za-z0-9_]{0,39}$")
        if not saved:
            self.assertIsNone(stand.log)
        return seen

    def test_set_then_back(self):
        stand = Stand()
        before = copy.deepcopy(stand.models)
        seen = self.check_run(stand, code=0)
        self.assertEqual(stand.writes, PROFIELEN)
        texts = {v["id"]: v["tekst"] for z in ("volwassen", "kind") for v in DATA[z]}
        excluded = {"V2", "V11", "V12", "K7"}
        for mid, count in zip(PROFIELEN, (10, 10, 9, 9)):
            klass = "profiel_" + mid[-1]
            self.assertEqual(seen["dry_tiles", klass], count)
            self.assertEqual(seen["after_tiles", klass], count)
            tiles = stand.models[mid]["meta"]["suggestion_prompts"]
            self.assertEqual(len(tiles), count)
            contents = {t["content"] for t in tiles}
            for tile_id in excluded:
                self.assertNotIn(texts[tile_id], contents)
            if mid in PROFIELEN[2:]:
                self.assertIn(texts["K2"], contents)
                self.assertIn(texts["K10"], contents)
            else:
                self.assertIn(texts["V13"], contents)
            self.assertIn("WAT JE KUNT\nVraagt de gebruiker", stand.models[mid]["params"]["system"])
        for mid in (TEST, KIND):
            self.assertEqual(stand.models[mid], before[mid])
        self.assertEqual(seen["after_outside", "carriers"], 2)
        stand.writes.clear()
        self.check_run(stand, "terug", code=0)
        self.assertEqual(stand.writes, PROFIELEN)
        self.assertEqual(stand.models, before)

    def test_refused_update_prints_only_the_code(self):
        stand = Stand(fail_update=PROFIELEN[0])
        seen = self.check_run(stand)
        self.assertEqual(seen["stopped", "api_400"], 1)
        self.assertEqual(seen["grants_restored", "models"], 0)
        self.assertEqual(stand.writes, [])

    def test_second_refused(self):
        stand = Stand(fail_update=PROFIELEN[1])
        self.check_run(stand)
        self.assertEqual(stand.writes, PROFIELEN[:1])

    def test_dropped_grants_even_when_update_raises(self):
        mid = PROFIELEN[0]
        for fail_after in (False, True):
            stand = Stand(drop_grants=True, fail_after=fail_after)
            seen = self.check_run(stand)
            self.assertEqual(seen["grants_restored", "models"], 1)
            self.assertEqual(stand.writes, [mid, mid])
            self.assertEqual(stand.models[mid], model(mid))
            if fail_after:
                self.assertEqual(seen["stopped", "api_500"], 1)

    def test_restore_failure_saves_only_grants(self):
        stand = Stand(drop_grants=True, fail_restore=True)
        seen = self.check_run(stand, saved=True)
        self.assertEqual(seen["restore_failed", "profiel_1"], 1)
        self.assertEqual(seen["grants_saved", "profiel_1"], 1)
        self.assertEqual(json.loads(stand.log), {PROFIELEN[0]: [["group", "group-id", "read"]]})
        self.assertEqual(stand.writes, PROFIELEN[:1] * 2)

    def test_restore_and_log_failure_after_update_error(self):
        stand = Stand(drop_grants=True, fail_restore=True, fail_after=True)
        seen = self.check_run(stand, bad_path=True)
        self.assertEqual(seen["restore_failed", "profiel_1"], 1)
        self.assertEqual(seen["grants_save_failed", "profiel_1"], 1)
        self.assertEqual(seen["stopped", "api_500"], 1)
        self.assertEqual(stand.writes, PROFIELEN[:1] * 2)

    def test_readback_failure_stops_rollout(self):
        class Changed(Stand):
            def handle(self, method, path, raw):
                code, body = super().handle(method, path, raw)
                if path == "/api/v1/models/model/update" and body["id"] == PROFIELEN[1]:
                    body["meta"].pop(field)
                return code, body

        for field, check in (("suggestion_prompts", ("verify", "errors")),
                             ("actionIds", ("untouched_fields", "differences"))):
            stand = Changed()
            seen = self.check_run(stand)
            self.assertEqual(seen[check], 1)
            self.assertEqual(stand.writes, PROFIELEN[:2])

    def test_foreign_tiles_stop_before_any_write(self):
        stand = Stand()
        stand.models[PROFIELEN[-1]]["meta"]["suggestion_prompts"] = [{"content": GEHEIM}]
        seen = self.check_run(stand)
        self.assertEqual(seen["stopped", "foreign_tiles"], 1)
        self.assertEqual(stand.writes, [])

    def test_missing_last_model(self):
        stand = Stand()
        del stand.models[PROFIELEN[-1]]
        seen = self.check_run(stand)
        self.assertEqual(seen["stopped", "model_missing"], 1)
        self.assertEqual(stand.writes, [])


if __name__ == "__main__":
    unittest.main()
