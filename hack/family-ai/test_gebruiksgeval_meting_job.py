"""tsk-2026-11-28-202: run the measurement Job script against a small stand-in for Open WebUI."""
import json
import os
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

RUN = Path(__file__).resolve().parents[2] / "kubernetes/main/apps/family-ai/teamtest/gebruiksgeval-meting/run.py"
ANTWOORD = "GEHEIMANTWOORD Zilvermeeuw 47 donderdag oranje 1.385 Brouwershof"


class Stand:
    def __init__(self, fail_chat=False, fail_delete=False, fail_remove=False, plain=None):
        self.plain = plain   # a JSON body: answer chat requests without a stream, as with stream_response off
        self.fail_chat, self.fail_delete, self.fail_remove = fail_chat, fail_delete, fail_remove
        self.members, self.files, self.chats, self.count = [], {}, [], 0
        self.memory, self.fail_set, self.fail_forget = False, False, False

    def handle(self, method, path, raw):
        if path == "/api/v1/auths/signin":
            return 200, {"token": "GEHEIMTOKEN", "id": "admin-id"}
        if path == "/api/v1/groups/":
            return 200, [{"id": "g1", "name": "owui-profiel-test"}]
        if path == "/api/v1/groups/id/g1/users":
            return 200, [{"id": i} for i in self.members]
        if path == "/api/v1/groups/id/g1/users/add":
            self.members += json.loads(raw)["user_ids"]
        if path == "/api/v1/groups/id/g1/users/remove":
            if self.fail_remove:
                return 500, {}
            self.members = [i for i in self.members if i not in json.loads(raw)["user_ids"]]
        if path == "/api/v1/files/":
            self.count += 1
            fid = f"f{self.count}"
            self.files[fid] = raw.split(b'filename="')[1].split(b'"')[0].decode()
            return 200, {"id": fid}
        if path.startswith("/api/v1/files/search?"):
            naam = parse_qs(urlsplit(path).query)["filename"][0]
            hits = [{"id": i, "filename": n, "user_id": "admin-id"} for i, n in self.files.items() if n == naam]
            return (200, hits) if hits else (404, {})
        if method == "GET" and path.startswith("/api/v1/files/f"):
            return 200, {"data": {"status": "completed", "content": ANTWOORD}}
        if method == "DELETE":
            if self.fail_delete:
                return 500, {}
            del self.files[path.rsplit("/", 1)[1]]
        if path == "/api/chat/completions":
            body = json.loads(raw)
            self.chats.append((body, list(self.members)))
            vraag = body["messages"][-1]["content"]
            tekst = None
            if vraag.startswith("Onthoud dat"):
                self.memory, tekst = not self.fail_set, "ok"
            elif vraag.startswith("Vergeet dat"):
                self.memory, tekst = self.memory and self.fail_forget, "ok"
            elif vraag.startswith("Wat heb je"):
                tekst = "GEHEIMREGEL weekplanning Kwikstaart" if self.memory else "Niets."
            elif self.memory:
                tekst = "Planner: GEHEIMPLAN over je weekplanning."
            if tekst:
                return 200, {"choices": [{"message": {"content": tekst}, "finish_reason": "stop"}]}
            return (500, {}) if self.fail_chat else (200, self.plain)
        return 200, {}


class Test(unittest.TestCase):
    def run_job(self, stand):
        class H(BaseHTTPRequestHandler):
            def do(h):
                n = int(h.headers.get("Content-Length") or 0)
                code, uit = stand.handle(h.command, h.path, h.rfile.read(n))
                ctype = "text/event-stream; charset=utf-8" if uit is None else "application/json"
                if uit is None:
                    chunks = [{"choices": [{"delta": {"content": ANTWOORD}}]}, {"choices": [{"finish_reason": "stop"}]}]
                    data = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks).encode() + b"data: [DONE]\n\n"
                else:
                    data = json.dumps(uit).encode()
                h.send_response(code)
                h.send_header("Content-Type", ctype)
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
        env = dict(os.environ, OWUI_URL=f"http://127.0.0.1:{srv.server_port}", WEBUI_ADMIN_EMAIL="geheim@mail",
                   WEBUI_ADMIN_PASSWORD="GEHEIMWOORD")
        r = subprocess.run([sys.executable, "-I", "-B", str(RUN)], env=env, capture_output=True, text=True, timeout=60)
        self.assertNotIn("geheim", (r.stdout + r.stderr).lower())
        lines = [json.loads(x) for x in r.stdout.splitlines()]
        for x in lines:   # the shape the family log filter of the read gate lets through, and nothing else
            self.assertEqual(sorted(x), ["probe_exit", "probe_run"])
            self.assertEqual(sorted(x["probe_run"]), ["class", "result"])
            for word in x["probe_run"].values():
                self.assertRegex(word, r"\A[A-Za-z][A-Za-z0-9_]{0,39}\Z")
            self.assertIs(type(x["probe_exit"]), int)
        self.assertTrue(r.stdout.startswith('{"probe_run"'))
        return r, {x["probe_run"]["result"]: (x["probe_run"]["class"], x["probe_exit"]) for x in lines}

    def test_two_arms_and_cleanup(self):
        s = Stand()
        r, m = self.run_job(s)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([m[f"leeg_{k}"][1] for k in ("antwoorden", "gebruikt", "planner", "planning", "fouten")],
                         [12, 6, 0, 0, 0])
        self.assertEqual([m[f"geheugen_{k}"][1] for k in ("antwoorden", "gebruikt", "planner", "planning", "fouten")],
                         [12, 0, 12, 12, 0])
        self.assertEqual((m["geheugen_word_beurt1_label"][0], m["leeg_pdf_beurt6_label"][0]), ("planner", "geen_label"))
        self.assertEqual([m[k][0] for k in ("geheugen_gezet", "geheugen_na_weg", "word_na_bestand_weg", "pdf_na_bestand_weg",
                                            "groepslid_voor", "groepslid_na", "opruimen_bewezen", "beide_armen_gemeten")],
                         ["ja", "ja", "ja", "ja", "nee", "nee", "ja", "ja"])
        self.assertEqual(m["word_feiten_in_tekst"][1], 6)
        self.assertTrue(all(body["model"] == "hermes-agent-profiel-test" and "chat_id" not in body
                            and len(body["messages"]) == 1 for body, _ in s.chats))
        self.assertTrue(all(members == ["admin-id"] for body, members in s.chats if "files" in body))
        self.assertEqual((s.members, s.files, s.memory), ([], {}, False))

    def test_memory_not_set_skips_the_arm_and_fails(self):
        s = Stand()
        s.fail_set = True
        r, m = self.run_job(s)
        self.assertEqual((r.returncode, m["geheugen_gezet"][0], m["opruimen_bewezen"][0]), (1, "nee", "ja"))
        self.assertNotIn("geheugen_antwoorden", m)

    def test_memory_that_cannot_be_removed_fails_the_job(self):
        s = Stand()
        s.fail_forget = True
        r, m = self.run_job(s)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual((m["geheugen_na_weg"][0], m["opruimen_bewezen"][0]), ("nee", "nee"))

    def test_chat_errors_still_clean_up(self):
        s = Stand(fail_chat=True)
        r, m = self.run_job(s)
        self.assertEqual(m["leeg_word_beurt1_fout"][0], "http_500")
        self.assertEqual((s.members, s.files, s.memory), ([], {}, False))

    def test_leftovers_are_removed_and_existing_membership_is_kept(self):
        s = Stand()
        s.members, s.memory = ["admin-id"], True
        s.files = {"old1": "verzonnen-boot.docx", "old2": "verzonnen-tuin.pdf", "other": "anders.pdf"}
        r, m = self.run_job(s)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual((m["word_vooraf_gevonden"][1], m["geheugen_vooraf_weg"][0]), (1, "ja"))
        self.assertEqual((s.members, s.files, s.memory), (["admin-id"], {"other": "anders.pdf"}, False))

    def test_failed_file_delete_fails_the_job(self):
        r, m = self.run_job(Stand(fail_delete=True))
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual((m["word_na_bestand_weg"][0], m["opruimen_bewezen"][0]), ("nee", "nee"))

    def test_failed_group_removal_fails_the_job(self):
        r, m = self.run_job(Stand(fail_remove=True))
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual((m["groepslid_na"][0], m["opruimen_bewezen"][0]), ("ja", "nee"))


if __name__ == "__main__":
    unittest.main()
