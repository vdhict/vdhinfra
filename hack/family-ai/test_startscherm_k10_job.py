"""Run the mounted K10 script against a local Open WebUI stand-in."""
import copy
import json
import os
import runpy
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "kubernetes/main/apps/family-ai/teamtest/startscherm-k10/run.py"
JOB = runpy.run_path(str(SCRIPT))
OUD, NIEUW = JOB["OUD"], JOB["NIEUW"]
FIRST, SECOND = IDS = ("hermes-agent-profiel-2", "hermes-agent-profiel-3")
API = "/api/v1/models/model"
LOGIN = {"email": "private-email", "password": "private-password"}


def model(mid, tiles=OUD):
    return {
        "id": mid, "name": "private-name", "base_model_id": "base", "is_active": mid == FIRST,
        "params": {"system": "private-system\n", "temperature": 0.3},
        "meta": {"actionIds": ["private-action"], "suggestion_prompts": copy.deepcopy(tiles)},
        "access_grants": [
            {"principal_type": "user", "principal_id": "private-user", "permission": "read", "extra": 1},
            {"principal_type": "group", "principal_id": "private-group", "permission": "write"},
        ],
    }


class WebUI(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body, status=200):
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_GET(self):
        if self.headers.get("Authorization") != "Bearer private-token":
            return self.reply({}, 401)
        mid = self.path.removeprefix(API + "?id=")
        self.server.reads.append(mid)
        self.reply(self.server.models.get(mid))

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        state = self.server
        if self.path == "/api/v1/auths/signin" and data == LOGIN:
            state.signins += 1
            if state.deny_login:
                return self.reply({"detail": "private-response"}, 401)
            return self.reply({"token": "private-token"})
        if self.headers.get("Authorization") != "Bearer private-token":
            return self.reply({}, 401)
        state.writes.append((self.path, copy.deepcopy(data)))
        mid = data["id"]
        if self.path == API + "/update":
            state.models[mid] = data
            state.on_update(data)
            if state.fail_after:
                return self.reply({"detail": "private-response"}, 500)
        elif self.path == API + "/access/update":
            if not state.ignore_restore:
                state.models[mid]["access_grants"] = data["access_grants"]
        else:
            return self.reply({}, 404)
        self.reply({})


class StartschermK10Manifests(unittest.TestCase):
    def test_job_run_matches_job_name(self):
        job = SCRIPT.with_name("job.yaml").read_text()
        egress, ingress = SCRIPT.with_name("networkpolicy.yaml").read_text().split("\n---\n")
        name = job.split("\nmetadata:\n  name: ", 1)[1].splitlines()[0]
        label = f"job-run: {name}"

        pod_labels = job.split("  template:\n    metadata:\n      labels:\n", 1)[1].split("\n    spec:", 1)[0]
        selector = egress.split("  endpointSelector:\n    matchLabels:\n", 1)[1].split("\n  egress:", 1)[0]
        sources = ingress.split("    - fromEndpoints:\n        - matchLabels:\n", 1)[1].split("\n      toPorts:", 1)[0]
        self.assertIn(f"        {label}", pod_labels.splitlines())
        self.assertIn(f"      {label}", selector.splitlines())
        self.assertIn(f"            {label}", sources.splitlines())


class StartschermK10(unittest.TestCase):
    def setUp(self):
        server = self.server = HTTPServer(("127.0.0.1", 0), WebUI)
        server.models = {mid: model(mid) for mid in IDS}
        server.writes, server.reads = [], []
        server.signins, server.deny_login = 0, False
        server.on_update = lambda data: None
        server.fail_after = server.ignore_restore = False
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def run_job(self, mode="zet", result="result", klass="pass"):
        env = dict(os.environ, MODUS=mode, OWUI_URL=f"http://127.0.0.1:{self.server.server_port}",
                   WEBUI_ADMIN_EMAIL=LOGIN["email"], WEBUI_ADMIN_PASSWORD=LOGIN["password"])
        proc = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT)], env=env,
                              capture_output=True, text=True, timeout=10)
        status = 0 if klass == "pass" else 1
        self.assertEqual(proc.stderr, "")
        self.assertEqual(proc.returncode, status, proc.stdout)
        self.assertNotIn("private-", proc.stdout)
        self.assertEqual([json.loads(line) for line in proc.stdout.splitlines()],
                         [{"probe_run": {"result": result, "class": klass}, "probe_exit": status}])

    def test_only_k10_added(self):
        self.assertEqual(len(OUD), 8)
        self.assertTrue(OUD[3]["content"].endswith("\n\n"))
        self.assertEqual(NIEUW, OUD + [{
            "content": "Zoek op hoe laat de zon morgen opkomt en ondergaat in Nederland en zeg waar je dat gevonden hebt.",
            "title": ["Hoe laat gaat de zon onder?", "Zoekt het nu op internet"],
        }])

    def test_set_rerun_and_back(self):
        before = copy.deepcopy(self.server.models)
        self.run_job()
        self.assertEqual(self.server.reads, [FIRST, SECOND, FIRST, SECOND])
        self.assertEqual(self.server.writes, [(API + "/update", model(mid, NIEUW)) for mid in IDS])
        self.server.writes.clear()
        self.run_job()
        self.assertEqual(self.server.writes, [])
        self.run_job("terug")
        self.assertEqual(self.server.models, before)

    def test_only_update_remaining_model(self):
        self.server.models[FIRST] = model(FIRST, NIEUW)
        self.run_job()
        self.assertEqual(self.server.writes, [(API + "/update", model(SECOND, NIEUW))])

    def test_no_retry_on_rejected_login(self):
        self.server.deny_login = True
        self.run_job(result="stopped", klass="request_failed")
        self.assertEqual(self.server.signins, 1)
        self.assertEqual(self.server.reads, [])
        self.assertEqual(self.server.writes, [])

    def test_unexpected_second_model(self):
        self.server.models[SECOND]["meta"]["suggestion_prompts"][3]["content"] = "private-tile"
        self.run_job(result="stopped", klass="unexpected_tiles")
        self.assertEqual(self.server.writes, [])

    def test_missing_second_model(self):
        del self.server.models[SECOND]
        self.run_job(result="stopped", klass="model_missing")
        self.assertEqual(self.server.writes, [])

    def test_lost_grants_even_after_http_error(self):
        for fail_after in (False, True):
            with self.subTest(fail_after=fail_after):
                self.server.writes.clear()
                self.server.fail_after = fail_after
                self.server.on_update = lambda data: data.update(access_grants=[])
                self.run_job(result="grants_restored", klass="models")
                self.assertEqual(self.server.writes, [
                    (API + "/update", model(FIRST, NIEUW)),
                    (API + "/access/update", {"id": FIRST, "access_grants": model(FIRST)["access_grants"]}),
                ])
                self.assertEqual(self.server.models[FIRST], model(FIRST, NIEUW))
                self.server.fail_after = False
                self.server.on_update = lambda data: None
                self.run_job("terug")
                self.assertEqual(self.server.models, {mid: model(mid) for mid in IDS})

    def test_restore_needs_readback(self):
        self.server.on_update = lambda data: data.update(access_grants=[])
        self.server.ignore_restore = True
        self.run_job(result="restore_failed", klass="models")
        self.assertEqual(self.server.reads, [FIRST, SECOND, FIRST, FIRST])
        self.assertEqual(len(self.server.writes), 2)

    def test_grant_order_is_irrelevant(self):
        self.server.on_update = lambda data: data["access_grants"].reverse()
        self.run_job()

    def test_error_after_write_stops_even_with_intact_grants(self):
        self.server.fail_after = True
        self.run_job(result="stopped", klass="update_failed")
        self.assertEqual(self.server.reads, [FIRST, SECOND, FIRST])
        self.assertEqual(len(self.server.writes), 1)

    def test_changed_fields_stop_before_second_write(self):
        def change(data):
            if field in ("meta", "suggestion_prompts"):
                data["meta"].pop("actionIds" if field == "meta" else field)
            else:
                data[field] = None

        self.server.on_update = change
        for field in ("name", "base_model_id", "is_active", "params", "meta", "suggestion_prompts"):
            with self.subTest(field=field):
                self.server.models[FIRST] = model(FIRST)
                self.server.writes.clear()
                self.run_job(result="stopped", klass="update_failed")
                self.assertEqual(len(self.server.writes), 1)


if __name__ == "__main__":
    unittest.main()
