"""tsk-2026-11-28-202: run the measurement Job script against a small stand-in for Open WebUI."""
import json
import os
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "kubernetes/main/apps/family-ai/teamtest/gebruiksgeval-meting/run.py"
ANTWOORD = "GEHEIMANTWOORD Zilvermeeuw 47 donderdag oranje 1.385 Brouwershof"


class Stand:
    def __init__(self, fail_chat=False):
        self.fail_chat, self.members, self.files, self.chats = fail_chat, [], set(), []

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
            self.members = [i for i in self.members if i not in json.loads(raw)["user_ids"]]
        if path == "/api/v1/files/":
            fid = f"f{len(self.chats)}"
            self.files.add(fid)
            return 200, {"id": fid}
        if method == "DELETE":
            self.files.discard(path.rsplit("/", 1)[1])
        if path == "/api/chat/completions":
            body = json.loads(raw)
            self.chats.append((body, list(self.members)))
            return (500, {}) if self.fail_chat else (200, None)
        return 200, {}


class Test(unittest.TestCase):
    def run_job(self, stand):
        class H(BaseHTTPRequestHandler):
            def do(h):
                n = int(h.headers.get("Content-Length") or 0)
                code, uit = stand.handle(h.command, h.path, h.rfile.read(n))
                if uit is None:
                    chunks = [{"choices": [{"delta": {"content": ANTWOORD}}]}, {"choices": [{"finish_reason": "stop"}]}]
                    data = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks).encode() + b"data: [DONE]\n\n"
                else:
                    data = json.dumps(uit).encode()
                h.send_response(code)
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
        return r, [json.loads(x[7:]) for x in r.stdout.splitlines() if x.startswith("METING ")]

    def test_counts_and_cleanup(self):
        s = Stand()
        r, m = self.run_job(s)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        totaal = {x["soort"]: (x["antwoorden"], x["gebruikt"], x["fouten"]) for x in m if x["deel"] == "bijlage_totaal"}
        self.assertEqual(totaal, {"word": (6, 6, 0), "pdf": (6, 0, 0)})
        self.assertEqual([x["finish_reason"] for x in m if x["deel"].startswith("kind_")], ["stop", "stop"])
        self.assertEqual(len(s.chats), 14)
        self.assertTrue(all(body["model"].startswith("hermes-agent-profiel-test") and "chat_id" not in body
                            for body, _ in s.chats))
        self.assertTrue(all(members == ["admin-id"] for body, members in s.chats if "files" in body))
        self.assertEqual((s.members, s.files), ([], set()))

    def test_chat_errors_still_clean_up(self):
        s = Stand(fail_chat=True)
        r, m = self.run_job(s)
        self.assertEqual({x["fout"] for x in m if "fout" in x}, {"http_500"})
        self.assertEqual((s.members, s.files), ([], set()))

    def test_existing_membership_is_kept(self):
        s = Stand()
        s.members = ["admin-id"]
        self.run_job(s)
        self.assertEqual(s.members, ["admin-id"])


if __name__ == "__main__":
    unittest.main()
