"""tsk-2026-11-28-202: run the one-off Job script against a small stand-in for Open WebUI: install, update, rollback, and
automatic undo when a family model changes underneath."""
import copy
import hashlib
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DIR = Path(__file__).resolve().parents[2] / "kubernetes/main/apps/family-ai/teamtest/voortgang-testid"
TEST = ("hermes-agent-profiel-test", "hermes-agent-profiel-test-kind")
FAM = "hermes-agent-profiel-1"


def model(mid):
    return {"id": mid, "name": mid, "base_model_id": None, "params": {}, "meta": {"filterIds": ["gezin_voortgang"]},
            "access_grants": [], "is_active": True}


class Stand:
    def __init__(self, bederf=False):
        self.bederf, self.writes = bederf, []
        self.edit_after_reads = 0
        self.models = {m: model(m) for m in (FAM,) + TEST}
        self.functions = {"gezin_voortgang": {"id": "gezin_voortgang", "name": "g", "content": "x", "meta": {},
                                              "is_active": True, "is_global": False}}

    def handle(self, method, path, body):
        f = "/api/v1/functions/id/gezin_voortgang_test"
        if method in ("POST", "DELETE") and path != "/api/v1/auths/signin":
            self.writes.append(path)
        if path == "/api/v1/auths/signin":
            return {"token": "t"}
        if path == "/api/v1/models/export":
            return list(self.models.values())
        if path == "/api/v1/functions/":
            return [{"id": i} for i in self.functions]
        if path.startswith("/api/v1/functions/id/") and method == "GET":
            functie = self.functions[path.rsplit("/", 1)[1]]
            if path == f and self.edit_after_reads:
                self.edit_after_reads -= 1
                if not self.edit_after_reads:
                    self.functions[functie["id"]] = dict(functie, content="andere wijziging")
            return functie
        if path == "/api/v1/functions/create":
            self.functions[body["id"]] = dict(body, is_active=False, is_global=False)
        elif path == f + "/update":
            self.functions[body["id"]].update(body)
        elif path == f + "/toggle":
            self.functions["gezin_voortgang_test"]["is_active"] ^= True
        elif path == f + "/delete":
            del self.functions["gezin_voortgang_test"]
        elif path == "/api/v1/models/model/update":
            self.models[body["id"]] = body
        if self.bederf and path in (f + "/update", "/api/v1/models/model/update"):
            self.models[FAM]["name"], self.bederf = "anders", False
        return None


class Test(unittest.TestCase):
    def run_job(self, stand, actie, content=None, previous_sha256=None, **env):
        class H(BaseHTTPRequestHandler):
            def do(h):
                n = int(h.headers.get("Content-Length") or 0)
                uit = stand.handle(h.command, h.path, json.loads(h.rfile.read(n)) if n else None)
                data = json.dumps(uit).encode()
                h.send_response(200)
                h.send_header("Content-Length", str(len(data)))
                h.end_headers()
                h.wfile.write(data)
            do_GET = do_POST = do_DELETE = do

            def log_message(h, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        with tempfile.TemporaryDirectory() as t:   # the layout of the ConfigMap items in job.yaml
            for src, dst in (("owui-voortgang-test.py", "bin/owui-voortgang-test.py"), ("run.py", "run.py"),
                             ("voortgang.py", "owui/voortgang.py"), ("teksten.json", "content/teksten.json"),
                             ("test-volwassen.json", "content/test-profielen/test-volwassen/profile.json"),
                             ("test-kind.json", "content/test-profielen/test-kind/profile.json")):
                Path(t, dst).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(DIR / src, Path(t, dst))
            if content is not None:
                Path(t, "owui/voortgang.py").write_text(content, encoding="utf-8")
            script = Path(t, "run.py")
            if previous_sha256 is not None:
                old = runpy.run_path(str(script))["PREVIOUS_SHA256"]
                script.write_text(script.read_text(encoding="utf-8").replace(old, previous_sha256), encoding="utf-8")
            e = dict(os.environ, OWUI_URL=f"http://127.0.0.1:{srv.server_port}", JOB_DIR=t, ACTION=actie,
                     STATE_FILE=str(Path(t, "state.json")), WEBUI_ADMIN_EMAIL="a@b", WEBUI_ADMIN_PASSWORD="p", **env)
            return subprocess.run([sys.executable, "-I", "-B", str(script)], env=e,
                                  capture_output=True, text=True, timeout=60)

    def test_install_then_rollback(self):
        s = Stand()
        voor = copy.deepcopy((s.models, s.functions))
        r = self.run_job(s, "install")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(s.models[FAM], voor[0][FAM])
        for m in TEST:
            self.assertEqual(s.models[m]["meta"]["filterIds"], ["gezin_voortgang_test"])
        staat = next(x for x in r.stdout.splitlines() if x.startswith("STATE "))[6:]
        r = self.run_job(s, "rollback", ROLLBACK_STATE=staat)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((s.models, s.functions), voor)

    def test_update(self):
        s = Stand()
        r = self.run_job(s, "install", content=PREVIOUS)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        functie = s.functions["gezin_voortgang_test"]
        oud = functie["content"]
        s.models[TEST[0]]["meta"]["filterIds"].insert(0, "ander_filter")
        voor = copy.deepcopy((s.models, s.functions["gezin_voortgang"]))
        s.writes.clear()
        r = self.run_job(s, "update")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"sha256 {hashlib.sha256(oud.encode()).hexdigest()}", r.stdout)
        self.assertNotIn("class Filter", r.stdout + r.stderr)
        nieuw = functie["content"]
        self.assertNotEqual(nieuw, oud)
        sha = hashlib.sha256(nieuw.encode()).hexdigest()
        self.assertIn(sha, (DIR / "kustomization.yaml").read_text(encoding="utf-8"))
        r = self.run_job(s, "update")  # idempotent rerun
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"sha256 {sha}", r.stdout)
        self.assertEqual(functie["content"], nieuw)
        r = self.run_job(s, "update", content=PREVIOUS, previous_sha256=sha)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(functie["content"], oud)
        self.assertNotIn("/api/v1/models/model/update", s.writes)
        self.assertEqual((s.models, s.functions["gezin_voortgang"]), voor)

    def test_update_refuses_unknown_content_global_or_other_model(self):
        s = Stand()
        r = self.run_job(s, "install", content=PREVIOUS)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        s.writes.clear()
        functie = s.functions["gezin_voortgang_test"]
        oud = functie["content"]
        for inhoud, globaal, fout in (("geheime wijziging", False, "onbekende inhoud"),
                                      (oud, True, "globaal"), (oud, False, FAM)):
            with self.subTest(fout=fout):
                functie.update(content=inhoud, is_global=globaal)
                if fout == FAM:
                    s.models[FAM]["meta"]["filterIds"].append("gezin_voortgang_test")
                r = self.run_job(s, "update")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(fout, r.stdout)
                self.assertNotIn("geheime wijziging", r.stdout + r.stderr)
                self.assertEqual(s.writes, [])

    def test_update_preserves_concurrent_edit(self):
        s = Stand()
        r = self.run_job(s, "install", content=PREVIOUS)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        s.writes.clear()
        s.edit_after_reads = 2  # After preflight and the installer's undo snapshot.
        r = self.run_job(s, "update")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(s.writes, [])
        self.assertEqual(s.functions["gezin_voortgang_test"]["content"], "andere wijziging")

    def test_update_without_function(self):
        s = Stand()
        r = self.run_job(s, "update")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("gezin_voortgang_test", r.stdout)
        self.assertEqual(s.writes, [])

    def test_update_requires_installed_filters(self):
        s = Stand()
        r = self.run_job(s, "install", content=PREVIOUS)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for ids in (["gezin_voortgang", "gezin_voortgang_test"], ["gezin_voortgang_test", "ander_filter"], None):
            with self.subTest(ids=ids):
                if ids is None:
                    del s.models[TEST[1]]
                else:
                    s.models[TEST[1]]["meta"]["filterIds"] = ids
                s.writes.clear()
                r = self.run_job(s, "update")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(TEST[1], r.stdout)
                self.assertEqual(s.writes, [])

    def test_update_undone_when_family_model_changes(self):
        s = Stand()
        r = self.run_job(s, "install", content=PREVIOUS)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        voor = copy.deepcopy(([s.models[m] for m in TEST], s.functions))
        s.writes.clear()
        s.bederf = True
        r = self.run_job(s, "update", content="# nieuw\n")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(s.models[FAM]["name"], "anders")
        self.assertNotIn("/api/v1/models/model/update", s.writes)
        self.assertEqual(s.writes.count("/api/v1/functions/id/gezin_voortgang_test/update"), 2)
        self.assertEqual(([s.models[m] for m in TEST], s.functions), voor)

    def test_family_model_changes_so_own_changes_are_undone(self):
        s = Stand(bederf=True)
        r = self.run_job(s, "install")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("gezin_voortgang_test", s.functions)
        for m in TEST:
            self.assertEqual(s.models[m]["meta"]["filterIds"], ["gezin_voortgang"])


# Unrendered voortgang.py from b3ddfeca, kept inline for shallow CI checkouts.
PREVIOUS = '''"""
title: Gezin voortgang
description: Neutrale voortgang per model
version: 1.2.0
"""

import asyncio

TEKST = {{TEKST}}

# Hermes sends a named event with each tool it runs; only these two web tools get a line, always the same fixed one.
# Every other tool, the family ones included, gets none: what he or she sees must not show which tool ran.
LIJNEN = {"web_search": "Zoekt op internet…", "web_extract": "Leest bronnen…"}

# tsk-2026-11-28-202 F10. Open WebUI runs no outlet when an answer fails: the line kept spinning and the reader got an
# English error. Both fixed sentences are for a child. WACHT is the number of seconds without any sign of life.
FOUT = "Het lukt nu even niet om antwoord te geven. Probeer het straks nog een keer."
FOUTVELD = {"error": {"content": FOUT}}
TRAAG = "Nog even geduld. Je kunt wachten, of stoppen en het opnieuw vragen."
WACHT = 90
TEKENS = {}
WACHTERS = set()


class Filter:
    async def _status(self, body, emitter, model, klaar):
        try:
            tekst = TEKST.get((model or {}).get("id"))
            if tekst is not None and emitter is not None:
                await emitter({"type": "status", "data": {
                    "description": tekst, "done": klaar, "hidden": klaar}})
        except Exception:
            pass
        return body

    async def _bewaak(self, taak, emitter, meta, tekst):
        """Wait for the task that answers this one question. Close the line however it ends; put FOUT over an error."""
        chat, antwoord = meta.get("chat_id"), meta.get("message_id")
        try:
            while not taak.done():
                eerder = TEKENS.get(antwoord)
                await asyncio.wait({taak}, timeout=WACHT)
                if not taak.done() and TEKENS.get(antwoord) == eerder:
                    await emitter({"type": "status", "data": {"description": TRAAG, "done": True, "hidden": False}})
                    break
            await asyncio.wait({taak})
            await emitter({"type": "status", "data": {"description": tekst, "done": True, "hidden": True}})
            from open_webui.models.chats import Chats
            stand = await Chats.get_message_by_id_and_message_id(chat, antwoord)
            if stand and stand.get("error"):
                await Chats.upsert_message_to_chat_by_id_and_message_id(chat, antwoord, FOUTVELD)
                await emitter({"type": "chat:message:error", "data": dict(FOUTVELD, done=True)})
        except Exception:
            pass
        finally:
            TEKENS.pop(antwoord, None)

    async def inlet(self, body, __event_emitter__=None, __model__=None, __metadata__=None):
        try:
            tekst = TEKST.get((__model__ or {}).get("id"))
            meta = __metadata__ or {}
            if tekst is not None and __event_emitter__ is not None and meta.get("chat_id") and meta.get("message_id"):
                wachter = asyncio.ensure_future(
                    self._bewaak(asyncio.current_task(), __event_emitter__, meta, tekst))
                WACHTERS.add(wachter)
                wachter.add_done_callback(WACHTERS.discard)
        except Exception:
            pass
        return await self._status(body, __event_emitter__, __model__, False)

    async def outlet(self, body, __event_emitter__=None, __model__=None):
        return await self._status(body, __event_emitter__, __model__, True)

    async def stream(self, event, __event_emitter__=None, __model__=None, __metadata__=None):
        """A Hermes progress frame (event: hermes.tool.progress; data: tool, label, toolCallId, status) has no "choices".
        Only the tool name and the status are read. The label carries the query and is never read, shown or kept.
        The frame itself is never passed on."""
        try:
            antwoord = (__metadata__ or {}).get("message_id")
            if antwoord:
                TEKENS[antwoord] = TEKENS.get(antwoord, 0) + 1
        except Exception:
            pass
        try:
            voortgang = isinstance(event, dict) and "choices" not in event and "tool" in event and "status" in event
        except Exception:
            return event
        if not voortgang:
            return event
        try:
            lijn = LIJNEN.get(event["tool"]) if isinstance(event["tool"], str) else None
            klaar = event["status"] != "running"
            if lijn is not None and __event_emitter__ is not None and (__model__ or {}).get("id") in TEKST:
                await __event_emitter__({"type": "status", "data": {
                    "description": lijn, "done": klaar, "hidden": klaar}})
        except Exception:
            pass
        return None
'''


if __name__ == "__main__":
    unittest.main()
