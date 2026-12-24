"""tsk-2026-12-23-502: user message text must not reach any Hermes log file (base logscrub, profiles 1 to 4).

The record tests use Hermes' own format strings and run anywhere. The gateway test starts the pinned throwaway
Hermes (synthetic home, fake local model, synthetic sentence) and reads every log file; it is skipped where
~/Code/pka-wires/_toolchains/hermes-agent-v0.22.5 is missing (CI).
Run: python3 -m unittest hack/family-ai/test_logscrub.py
"""
import http.server
import json
import logging
import os
import secrets
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRUB = Path(os.environ.get("LOGSCRUB_FILE", ROOT / "kubernetes/main/apps/family-ai/hermes/base/logscrub_sitecustomize.py"))
PIN = Path.home() / "Code/pka-wires/_toolchains/hermes-agent-v0.22.5"
SENTENCE = "paarse giraf telt kwartjes zq7"


class Records(unittest.TestCase):
    def render(self, fmt, *args):
        before = logging.getLogRecordFactory()
        try:
            exec(compile(SCRUB.read_text(), str(SCRUB), "exec"), {"__name__": "scrub"})
            return logging.getLogRecordFactory()("x", logging.INFO, "f", 1, fmt, args, None).getMessage()
        finally:
            logging.setLogRecordFactory(before)

    def test_inbound_message(self):
        for quoted in (SENTENCE, "it's " + SENTENCE, 'zeg "hoi" ' + SENTENCE):
            out = self.render("inbound message: platform=%s user=%s chat=%s msg=%r reply_to_id=%s reply_to_text=%r",
                              "webhook", "u", "c", quoted, None, SENTENCE)
            self.assertNotIn("giraf", out)
            self.assertIn("inbound message: platform=webhook", out)

    def test_conversation_turn(self):
        self.assertNotIn("giraf", self.render("conversation turn: history=%d msg=%r", 3, SENTENCE))

    def test_webhook_reply(self):
        out = self.render("[webhook] Response for %s: %s", "webhook:p:1", "Je zei: " + SENTENCE)
        self.assertEqual(out, "[webhook] Response for webhook:p:1: [redacted]")

    def test_image_and_vision_prompts(self):
        for fmt, args, keep in (
                ("User prompt: %s", (SENTENCE,), "User prompt: "),
                ("Generating image with %s (%s) \u2014 prompt: %s", ("m", "id", SENTENCE), "Generating image with m (id)"),
                ("Editing image with %s (%s) \u2014 %d source image(s), prompt: %s", ("m", "id", 2, "x\n" + SENTENCE),
                 "2 source image(s)")):
            out = self.render(fmt, *args)
            self.assertNotIn("giraf", out)
            self.assertIn(keep, out)
        self.assertEqual(self.render("system prompt: %d tokens", 5), "system prompt: 5 tokens")


def _port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Model(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, kind, body):
        self.send_response(200)
        self.send_header("content-type", kind)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send("application/json", b'{"data":[{"id":"m"}]}')

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        text = {"role": "assistant", "content": "Je zei: " + SENTENCE}
        base = {"id": "x", "model": "m"}
        if not body.get("stream"):
            self._send("application/json", json.dumps(dict(base, object="chat.completion", choices=[
                {"index": 0, "message": text, "finish_reason": "stop"}])).encode())
            return
        chunks = "".join("data: " + json.dumps(dict(base, object="chat.completion.chunk", choices=[
            {"index": 0, "delta": d, "finish_reason": f}])) + "\n\n" for d, f in ((text, None), ({}, "stop")))
        self._send("text/event-stream", (chunks + "data: [DONE]\n\n").encode())


@unittest.skipUnless((PIN / ".venv/bin/python").exists(), "pinned Hermes checkout with .venv required")
class Gateway(unittest.TestCase):
    def test_no_log_file_holds_the_sentence(self):
        with tempfile.TemporaryDirectory() as t:
            h = Path(t)
            (h / "py").mkdir()
            (h / "py/sitecustomize.py").write_bytes(SCRUB.read_bytes())
            mp, ap, wp = _port(), _port(), _port()
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", mp), _Model)
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            (h / "config.yaml").write_text(
                "model: {provider: family-studio, default: m, context_length: 65536}\n"
                f'providers: {{family-studio: {{base_url: "http://127.0.0.1:{mp}/v1", default_model: m, '
                "key_env: MODEL_API_KEY, api_mode: chat_completions}}\n"
                "platform_toolsets: {api_server: [], webhook: []}\n"
                f"platforms: {{webhook: {{enabled: true, extra: {{host: 127.0.0.1, port: {wp}, "
                'routes: {p: {secret: INSECURE_NO_AUTH, prompt: "{text}", deliver: log}}}}}\n')
            key = "k-" + secrets.token_hex(16)
            env = {"PATH": "/usr/bin:/bin", "HOME": t, "HERMES_HOME": t, "API_SERVER_ENABLED": "true",
                   "API_SERVER_HOST": "127.0.0.1", "API_SERVER_PORT": str(ap), "API_SERVER_KEY": key,
                   "MODEL_API_KEY": "local", "PYTHONPATH": f"{h / 'py'}:{PIN}", "PYTHONDONTWRITEBYTECODE": "1"}
            with open(h / "stdout.log", "wb") as out:
                gw = subprocess.Popen([str(PIN / ".venv/bin/python"), "-m", "hermes_cli.main", "gateway", "run"],
                                      cwd=t, env=env, stdout=out, stderr=subprocess.STDOUT)
                try:
                    for _ in range(90):
                        try:
                            socket.create_connection(("127.0.0.1", ap), 1).close()
                            break
                        except OSError:
                            time.sleep(1)
                    time.sleep(2)

                    def post(url, data, headers={}):
                        req = urllib.request.Request(url, json.dumps(data).encode(),
                                                     {"content-type": "application/json", **headers})
                        with urllib.request.urlopen(req, timeout=60) as r:
                            return r.status
                    self.assertEqual(post(f"http://127.0.0.1:{ap}/v1/chat/completions", {
                        "model": "hermes-agent", "messages": [{"role": "user", "content": SENTENCE}]},
                        {"authorization": "Bearer " + key}), 200)
                    self.assertEqual(post(f"http://127.0.0.1:{wp}/webhooks/p", {"text": SENTENCE}), 202)
                    time.sleep(8)
                finally:
                    gw.terminate()
                    gw.wait(30)
            files = [f for f in (h / "stdout.log", *(h / "logs").rglob("*")) if f.is_file()]
            text = {f.name: f.read_text(errors="replace") for f in files}
            self.assertIn("inbound message: platform=webhook", text["agent.log"])  # the turn really was logged
            self.assertEqual({n: v.count("giraf") for n, v in text.items() if "giraf" in v}, {})


if __name__ == "__main__":
    unittest.main()
