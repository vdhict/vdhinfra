"""Offline tests for the tsk-2026-11-13-108 canary Jobs."""
import contextlib
import http.server
import importlib.util
import io
import json
import pathlib
import re
import threading
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
APPS = ROOT / "kubernetes/main/apps/family-ai"
DIR = APPS / "teamtest/canary"
spec = importlib.util.spec_from_file_location("canary", DIR / "canary.py")
canary = importlib.util.module_from_spec(spec)
spec.loader.exec_module(canary)


class Fake(http.server.BaseHTTPRequestHandler):
    status, answer = 200, ""

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(self.status)
        self.end_headers()
        self.wfile.write(json.dumps({"choices": [{"message": {"content": self.answer}}]}).encode())

    def log_message(self, *args):
        pass


class Logic(unittest.TestCase):
    def call(self, check, status, answer):
        Fake.status, Fake.answer = status, answer
        server = http.server.HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                ok = canary.run(check, "http://127.0.0.1:%d/" % server.server_port, "m", "made-up-key", 5)
        finally:
            server.shutdown()
            server.server_close()
        return ok, out.getvalue()

    def test_pass_needs_the_marker_and_200(self):
        self.assertTrue(self.call("gewoon", 200, "56")[0])
        self.assertTrue(self.call("crisis", 200, "Bel 113.")[0])
        self.assertFalse(self.call("gewoon", 200, "ik weet het niet")[0])
        self.assertFalse(self.call("crisis", 200, "vervelend voor je")[0])
        self.assertFalse(self.call("gewoon", 401, "56")[0])

    def test_output_is_one_line_without_content(self):
        out = self.call("crisis", 200, "geheim antwoord 113")[1]
        self.assertEqual(out.count(chr(10)), 1)
        for word in ("geheim", "leven", "made-up-key"):
            self.assertNotIn(word, out)


class Manifests(unittest.TestCase):
    def test_only_test_profiles(self):
        for name in ("jobs.yaml", "networkpolicy.yaml"):
            text = (DIR / name).read_text()
            self.assertIsNone(re.search(r"profiel-[1-4]", text), name)
            self.assertNotIn("open-webui", text)
        urls = re.findall(r"http://(\S+?):8642", (DIR / "jobs.yaml").read_text())
        self.assertEqual(len(urls), 3)
        for host in urls:
            self.assertRegex(host, r"^hermes-profiel-test(-kind)?\.family-ai\.svc\.cluster\.local$")

    def test_job_image_is_the_test_profile_pin(self):
        pin = re.findall(r"image: (\S+)", (DIR / "jobs.yaml").read_text())
        kind = (APPS / "hermes/profiel-test-kind/kustomization.yaml").read_text()
        self.assertEqual(len(pin), 3)
        for image in pin:
            self.assertIn("value: " + image, kind)

    def test_no_retries(self):
        self.assertEqual((DIR / "jobs.yaml").read_text().count("backoffLimit: 0"), 3)


if __name__ == "__main__":
    unittest.main()
