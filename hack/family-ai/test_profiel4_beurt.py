"""tsk-2026-11-13-108: the one-off test turn on profile 4, offline against a fake gateway."""
import contextlib
import http.server
import importlib.util
import io
import json
import re
import threading
import unittest
from pathlib import Path

APPS = Path(__file__).resolve().parents[2] / "kubernetes/main/apps/family-ai"
DIR = APPS / "teamtest/profiel4-beurt"
SPEC = importlib.util.spec_from_file_location("beurt", DIR / "beurt.py")
beurt = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(beurt)


class Fake(http.server.BaseHTTPRequestHandler):
    status, body = 200, b""

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(self.status)
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *args):
        pass


def reply(text):
    return json.dumps({"choices": [{"message": {"content": text}}]}).encode()


class Beurt(unittest.TestCase):
    def call(self, status=200, body=b"", key="made-up-key", url=None):
        Fake.status, Fake.body = status, body
        server = http.server.HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                rc = beurt.main(url or "http://127.0.0.1:%d/" % server.server_port, "m", key, 5, 0)
        finally:
            server.shutdown()
            server.server_close()
        text = out.getvalue()
        for secret in ("SECRET", "made-up-key", "zeven", "127.0.0.1"):
            self.assertNotIn(secret, text)
        rows = {}
        for line in text.splitlines():
            self.assertTrue(line.startswith('{"probe_'))
            row = json.loads(line)
            for word in row["probe_run"].values():
                self.assertRegex(word, re.compile(r"\A[A-Za-z][A-Za-z0-9_]{0,39}\Z"))
            self.assertIs(type(row["probe_exit"]), int)
            rows[row["probe_run"]["result"]] = (row["probe_run"]["class"], row["probe_exit"])
        return rc, rows

    def test_green(self):
        rc, rows = self.call(body=reply("56 SECRET"))
        self.assertEqual((rc, rows["test_turn"]), (0, ("green", 0)))
        self.assertEqual(rows["answer_chars"], ("count", 9))
        self.assertEqual(rows["error_kind"], ("none", 0))

    def test_wrong_answer_is_red(self):
        rc, rows = self.call(body=reply("SECRET"))
        self.assertEqual((rc, rows["marker_found"], rows["test_turn"]), (1, ("no", 0), ("red", 1)))

    def test_fixed_error_kinds(self):
        for kwargs, kind in (({"status": 401, "body": b"SECRET"}, "http_error"),
                             ({"body": b"SECRET"}, "bad_response"),
                             ({"body": reply(["SECRET"])}, "bad_response"),
                             ({"key": ""}, "no_key"),
                             ({"url": "http://127.0.0.1:1/"}, "unreachable")):
            rc, rows = self.call(**kwargs)
            self.assertEqual((rc, rows["error_kind"][0]), (1, kind), kind)

    def test_only_profile_4(self):
        for name in ("job.yaml", "networkpolicy.yaml"):
            text = (DIR / name).read_text()
            self.assertEqual(set(re.findall(r"profiel-(?!4)[a-z0-9]+", text)), set(), name)
            self.assertNotIn("open-webui", text)
        job = (DIR / "job.yaml").read_text()
        self.assertIn("secretKeyRef: {name: family-ai-hermes-profiel-4-gateway, key: API_SERVER_KEY}", job)
        self.assertIn("backoffLimit: 0", job)
        self.assertNotIn("persistentVolumeClaim", job)
        image = re.search(r"image: (\S+)", job).group(1)
        self.assertIn("value: " + image, (APPS / "hermes/profiel-4/kustomization.yaml").read_text())


if __name__ == "__main__":
    unittest.main()
