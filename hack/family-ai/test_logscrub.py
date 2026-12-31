"""tsk-2026-12-23-502: user message text must not reach any Hermes log file (base logscrub, profiles 1 to 4).

The record tests use Hermes' own format strings and run anywhere. The gateway test starts the pinned throwaway
Hermes (synthetic home, fake local model, synthetic sentence) and reads every log file; it is skipped where
~/Code/pka-wires/_toolchains/hermes-agent-v0.22.5 is missing (CI).
Run: python3 -m unittest hack/family-ai/test_logscrub.py
"""
import asyncio
import http.server
import json
import logging
import os
import secrets
import socket
import subprocess
import sys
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
    scrub = SCRUB

    def setUp(self):
        self.addCleanup(logging.setLogRecordFactory, logging.getLogRecordFactory())
        exec(compile(self.scrub.read_text(), str(self.scrub), "exec"), {"__name__": "scrub"})
        self.factory = logging.getLogRecordFactory()

    def render(self, fmt, *args, name="x", exc_info=None, stack_info=None):
        record = self.factory(name, logging.INFO, "f", 1, fmt, args, exc_info, sinfo=stack_info)
        return logging.Formatter().format(record)

    def test_factory_failure(self):
        self.assertEqual(self.render("%d", SENTENCE), "[redacted]")
        record = self.factory("worker", logging.WARNING, "worker.py", 42, "%d", (SENTENCE,),
                              (ValueError, ValueError(SENTENCE), None), sinfo=SENTENCE)
        self.assertEqual((record.name, record.levelno, record.pathname, record.lineno),
                         ("worker", logging.WARNING, "worker.py", 42))
        self.assertEqual(logging.Formatter().format(record), "[redacted]")
        self.assertEqual((record.args, record.exc_info, record.exc_text, record.stack_info), ((), None, None, None))
        record = self.factory(name="worker", level=[], pathname=None, lineno=7)
        self.assertEqual((record.name, record.levelno, record.pathname, record.lineno),
                         ("worker", logging.ERROR, "", 7))
        self.assertEqual(record.getMessage(), "[redacted]")

    def test_exception_sets(self):
        for container in (set, frozenset):
            with self.subTest(container=container):
                out = self.render("%r", container([RuntimeError(SENTENCE)]))
                self.assertEqual(out, repr(container(["RuntimeError"])))

    def test_asyncio_repr(self):
        head = "Future exception was never retrieved\nfuture: <Future finished exception=ValueError("
        self.assertEqual(self.render(head + "'x')>\n\"%s\")>", SENTENCE), head + "[redacted])")

    def test_asyncio_handler(self):
        async def fail():
            raise RuntimeError(SENTENCE)

        loop = asyncio.new_event_loop()
        self.addCleanup(loop.close)
        task = loop.create_task(fail())
        loop.run_until_complete(asyncio.wait([task]))
        with self.assertLogs("asyncio", level="ERROR") as logs:
            loop.default_exception_handler({"message": "Task exception was never retrieved",
                                            "future": task, "exception": task.exception()})
        out = logs.output[0]
        self.assertNotIn(SENTENCE, out)
        self.assertIn("exception=RuntimeError([redacted])", out)
        self.assertIn("[RuntimeError]", out)
        self.assertIn("in fail", out)

    def test_exception_arguments(self):
        error = RuntimeError(SENTENCE)
        error.status_code = 429
        self.assertEqual(self.render("worker %s", error), "worker RuntimeError HTTP 429")
        self.assertEqual(self.render("%(err)s", {"err": error}), "RuntimeError HTTP 429")
        self.assertEqual(self.render("%r", [({"err": error},)]), "[({'err': 'RuntimeError HTTP 429'},)]")
        self.assertEqual(self.render(error), "RuntimeError HTTP 429")

    def test_response_status(self):
        error = ValueError(SENTENCE)
        error.response = type("Response", (), {"status_code": 503})()
        self.assertEqual(self.render("%s", error), "ValueError HTTP 503")
        error.status_code = SENTENCE
        self.assertNotIn(SENTENCE, self.render("%r", error))

    def test_os_error(self):
        out = self.render("%s", OSError(2, SENTENCE, "/tmp/missing"))
        self.assertNotIn(SENTENCE, out)
        for part in ("FileNotFoundError", "2", "/tmp/missing"):
            self.assertIn(part, out)

    def test_bad_exception_and_arguments(self):
        class Broken(Exception):
            @property
            def status_code(self):
                raise ValueError(SENTENCE)

            def __str__(self):
                raise ValueError(SENTENCE)

        self.assertEqual(self.render(Broken()), "Broken")
        cycle = [ValueError(SENTENCE)]
        cycle.append(cycle)
        self.assertNotIn(SENTENCE, self.render("%r", cycle))
        self.assertNotIn(SENTENCE, self.render("%d", Broken()))

    def test_traceback_and_stack(self):
        stack = 'Stack (most recent call last):\n  File "worker.py", line 7, in run\n    ' + SENTENCE
        try:
            raise RuntimeError(SENTENCE) from ValueError(SENTENCE)
        except RuntimeError:
            out = self.render("worker", exc_info=sys.exc_info(), stack_info=stack)
        self.assertNotIn(SENTENCE, out)
        self.assertIn("RuntimeError", out)
        self.assertIn("in test_traceback_and_stack", out)
        self.assertIn('File "worker.py", line 7, in run', out)

    def test_retry_tail_on_other_errors(self):
        tail = (" http_status=- bytes=10 chunks=2 elapsed=1.50s ttfb=0.2s serving_provider=- "
                "finish_reason_seen=no upstream=[" + SENTENCE + "]")
        for head in ("Title generation failed: ", "HTTP 400: ", "summary="):
            self.assertEqual(self.render("%s%s", head, tail), head + "[redacted]")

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

    def test_model_error_text(self):
        echo = "invalid request:\nprompt was " + SENTENCE
        body = "Error code: 400 - {'error': {'message': %r, 'code': 400}}" % echo
        for fmt, args, keep in (
                ("Streaming failed before delivery: %s", (body,), "Error code: 400 - [redacted]"),
                ("Streaming failed before delivery: %s [BadRequestError]", (echo,), "[redacted] [BadRequestError]"),
                ("API call failed (attempt 1/3) error_type=%s model=m summary=%s", ("BadRequestError", "HTTP 400: " + echo),
                 "error_type=BadRequestError model=m summary=HTTP 400: [redacted]"),
                ("Non-retryable client error: %s", (echo,), "Non-retryable client error: [redacted]"),
                ("Retrying API call in 2s (attempt 1/3) policy=default error=%s", (body,),
                 "error=Error code: 400 - [redacted]"),
                ("API call failed after %s retries. %s | provider=%s model=%s msgs=%s tokens=~%s",
                 (3, "HTTP 429: " + echo, "custom", "m", 2, 755),
                 "HTTP 429: [redacted] | provider=custom model=m msgs=2 tokens=~755"),
                ("Title generation failed: %s", (body,), "Title generation failed: Error code: 400 - [redacted]")):
            out = self.render(fmt, *args)
            self.assertNotIn("giraf", out)
            self.assertIn(keep, out)

    def test_stream_died_text(self):  # an error event after the answer started
        for head in ("Stream died after deltas but before any visible text was delivered (0 chars, no tool call in "
                     "flight); treating as an undelivered stream failure: ",
                     "Streaming failed after partial delivery, not retrying: ",
                     "Partial stream dropped tool call(s) ['x'] after 3 chars of text; surfaced warning to user: ",
                     "Partial stream ended on a context-overflow error after 3 chars; NOT seeding a continuation stub "
                     "(transcript is already over budget): ",
                     "Partial stream delivered before error; returning length-truncated stub with 3 chars of recovered "
                     "content so the loop can continue from where the stream died: "):
            self.assertEqual(self.render("%s%s", head, "failed on prompt:\n" + SENTENCE), head + "[redacted]")

    def test_other_model_call_lines(self):  # Argus 639-1: error text after a model call, without a status code
        echo = "failed on prompt:\n" + SENTENCE
        same = [(f + "%s", ()) for f in (
            "Failed to get summary response: ", "Non-streaming unmask probe surfaced the underlying error: ",
            "Non-streaming unmask probe response could not be replayed: ", "Codex auxiliary Responses API call failed: ",
            "Background memory/skill review failed: ", "Session hygiene auto-compress failed: ",
            "Manual compress failed: ", "micro-summarization call failed: ", "Micro-compaction failed: ",
            "Title generation failed: ", "Memory query rewrite failed: ", "Vision auto-analysis error: ",
            "Background task vision enrichment failed: ", "/btw side question failed: ",
            "Agent turn failed; reply sanitized for chat. Detail: ",
            "Agent turn ended partially; reply sanitized for chat. Detail: ",
            "Error running agent for streaming responses: ",
            "Auto-title failed (harmless; if this started after an update, restart the running Hermes process): ")]
        same += [
            ("MoA reference model %s failed: %s", ("m",)), ("MoA aggregator model %s failed: %s", ("m",)),
            ("Gateway auto-title failure suppressed (not user-visible): %s: %s", ("title",)),
            ("computer_use: auxiliary.vision pre-analysis failed (%s", ()), ("goal draft: API call failed (%s", ()),
            ("goal judge: API call failed (%s", ()), ("Subagent %d schema-retry turn failed: %s", (1,)),
            ("%s audio tag rewrite failed; using %s: %s", ("tts", "plain")),
            ("Auxiliary %s: transient transport error; retrying once on the same provider before fallback: %s", ("t",)),
            ("Auxiliary %s%s: timeout on the critical path; skipping same-provider retry and falling back: %s",
             ("t", "")),
            ("Error running agent for %s: %s", ("/v1/chat/completions",)),
            ("Agent task %s failed during SSE streaming: %s", ("chatcmpl-1",)),
            ("Agent crashed mid-stream for %s: %s", ("chatcmpl-1",))]
        for fmt, args in same:
            with self.subTest(fmt=fmt):
                self.assertEqual(self.render(fmt, *args, echo), fmt[:fmt.rindex("%s")] % args + "[redacted]")
        for fmt, args, want in (
                ("Failed to generate context summary: %s. Further summary attempts paused for %d seconds.", (echo, 60),
                 "Failed to generate context summary: [redacted]. Further summary attempts paused for 60 seconds."),
                ("Context compression failed: auxiliary LLM returned a non-JSON response. provider=%s summary_model=%s "
                 "main_model=%s base_url=%s err=%s", ("custom", "s", "m", "default", echo),
                 "Context compression failed: auxiliary LLM returned a non-JSON response. provider=custom "
                 "summary_model=s main_model=m base_url=default err=[redacted]"),
                ("Smart approvals: LLM call failed after %.1fs (%s: %s), escalating", (2.5, "APIError", echo),
                 "Smart approvals: LLM call failed after 2.5s (APIError: [redacted]), escalating"),
                ("Auxiliary %s: streamed request failed (%s); retrying non-streaming", ("title", echo),
                 "Auxiliary title: streamed request failed ([redacted]); retrying non-streaming"),
                ("Auxiliary %s: streamed async request failed (%s); retrying non-streaming", ("title", echo),
                 "Auxiliary title: streamed async request failed ([redacted]); retrying non-streaming")):
            with self.subTest(fmt=fmt):
                self.assertEqual(self.render(fmt, *args), want)
        counters = ("http_status=- bytes=%d chunks=%d elapsed=%.2fs ttfb=%s serving_provider=%s "
                    "finish_reason_seen=%s upstream=[%s]")
        out = self.render("Stream %s on attempt %s/%s \u2014 retrying. error_type=%s error=%s chain=%s " + counters,
                          "drop", 1, 3, "APIError", echo, "APIError(" + echo + ")", 10, 2, 1.5, "0.2s", "-", "no", "")
        self.assertEqual(out, "Stream drop on attempt 1/3 \u2014 retrying. error_type=APIError error=[redacted] "
                              "http_status=- bytes=10 chunks=2 elapsed=1.50s ttfb=0.2s serving_provider=- "
                              "finish_reason_seen=no upstream=[]")

    def test_printed_status_lines(self):
        code = ("import sys\n"
                "exec(compile(open(sys.argv[1]).read(), 'scrub', 'exec'), {'__name__': 'scrub'})\n"
                "print('\\u26a0\\ufe0f  Attempt 1/3 failed: HTTP 429: x\\n' + sys.argv[2])\n"
                "print('   \\U0001f480 Final error: HTTP 400: ' + sys.argv[2], file=sys.stderr)\n"
                "print('plain HTTP 200: kept')\n")
        r = subprocess.run([sys.executable, "-I", "-c", code, str(SCRUB), SENTENCE], capture_output=True, text=True,
                           encoding="utf-8", env={"PYTHONIOENCODING": "utf-8"}, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("giraf", r.stdout + r.stderr)
        self.assertIn("Attempt 1/3 failed: HTTP 429: [redacted]", r.stdout)
        self.assertIn("Final error: HTTP 400: [redacted]", r.stderr)
        self.assertIn("plain HTTP 200: kept", r.stdout)

    def test_query_quote_cut_by_error_marker(self):  # Argus 590-1
        for marker in ("HTTP 404: x", "summary=x", "Error code: 400 - x"):
            for q in ("'", '"'):
                out = self.render("zoeken mislukt voor query: %s", q + SENTENCE + " " + marker + q)
                self.assertNotIn("giraf", out)
                self.assertIn("zoeken mislukt voor query: ", out)

    def test_error_without_status_code(self):  # Argus 590-2
        out = self.render("Error during API call #%d: %s", 2, "weigering: " + SENTENCE)
        self.assertEqual(out, "Error during API call #2: [redacted]")

    def test_printed_lines_without_status_code(self):  # Argus 590-2
        lines = ["   \U0001f4dd Provider message: ", "\u274c API failed after 3 retries \u2014 ",
                 "\u274c Billing or credits exhausted \u2014 ", "\u274c The provider refused this request: ",
                 "[p] \u274c Error during API call #2: ", "\u26a0 Auxiliary title failed: ",
                 "\u26a0\ufe0f  Attempt 1/3 failed: ", "   \U0001f480 Final error: ", "   \U0001f4cb Details: ",
                 "\u26a0\ufe0f  Invalid API response (attempt 1/3): ", "\u26a0 Compression summary failed: "]
        keep = ["\u26a0\ufe0f  Max retries (3) reached", "\u274c Giving up.", "plain failed: kept",
                "   \u23f1\ufe0f  Elapsed: 2s"]
        code = ("import sys\n"
                "exec(compile(open(sys.argv[1], encoding='utf-8').read(), 'scrub', 'exec'), {'__name__': 'scrub'})\n"
                "n = int(sys.argv[2])\n"
                "for line in sys.argv[3:3 + n]:\n"
                "    print(line + sys.argv[-1] + '\\n' + sys.argv[-1])\n"
                "for line in sys.argv[3 + n:-1]:\n"
                "    print(line)\n")
        r = subprocess.run([sys.executable, "-I", "-c", code, str(SCRUB), str(len(lines)), *lines, *keep, SENTENCE],
                           capture_output=True, text=True, encoding="utf-8",
                           env={"PYTHONIOENCODING": "utf-8"}, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("giraf", r.stdout)
        self.assertEqual(r.stdout, "".join(x + "[redacted]\n" for x in lines) + "".join(x + "\n" for x in keep))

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
        if self.server.status == "mid":  # the answer starts, then an error event that echoes the question
            start = {"id": "x", "model": "m", "object": "chat.completion.chunk",
                     "choices": [{"index": 0, "delta": {"role": "assistant", "content": "Je zei: "},
                                  "finish_reason": None}]}
            error = {"error": {"message": "failed on prompt: " + SENTENCE, "code": 500}}
            self._send("text/event-stream", f"data: {json.dumps(start)}\n\ndata: {json.dumps(error)}\n\n".encode())
            return
        if self.server.status != 200:  # a model error that echoes the question
            self.send_response(self.server.status)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"error": {"message": "invalid request, prompt was: " + SENTENCE}}).encode())
            return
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
        self.turn(200)

    def test_model_error_that_echoes_the_question(self):
        for status in (400, 429):
            text = self.turn(status)
            self.assertIn(f"HTTP {status}: [redacted]", text["agent.log"])
            self.assertIn(f"HTTP {status}: [redacted]", text["stdout.log"])

    def test_error_in_the_middle_of_the_stream(self):
        text = self.turn("mid")
        self.assertIn("undelivered stream failure: [redacted]", text["agent.log"])

    def turn(self, status):
        with tempfile.TemporaryDirectory() as t:
            h = Path(t)
            (h / "py").mkdir()
            (h / "py/sitecustomize.py").write_bytes(SCRUB.read_bytes())
            mp, ap, wp = _port(), _port(), _port()
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", mp), _Model)
            srv.status = status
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
                        try:
                            with urllib.request.urlopen(req, timeout=20 if status == "mid" else 90) as r:
                                return r.status
                        except urllib.error.HTTPError as e:
                            return e.code
                        except OSError:
                            if status != "mid":  # Hermes keeps retrying a broken stream, the caller gives up first
                                raise
                    answer = post(f"http://127.0.0.1:{ap}/v1/chat/completions", {
                        "model": "hermes-agent", "messages": [{"role": "user", "content": SENTENCE}]},
                        {"authorization": "Bearer " + key})
                    if status == 200:
                        self.assertEqual(answer, 200)
                    self.assertEqual(post(f"http://127.0.0.1:{wp}/webhooks/p", {"text": SENTENCE}), 202)
                    time.sleep(8 if status == 200 else 20)
                finally:
                    gw.terminate()
                    try:
                        gw.wait(30)
                    except subprocess.TimeoutExpired:
                        gw.kill()
                        gw.wait(30)
            files = [f for f in (h / "stdout.log", *(h / "logs").rglob("*")) if f.is_file()]
            text = {f.name: f.read_text(errors="replace") for f in files}
            self.assertIn("inbound message: platform=webhook", text["agent.log"])  # the turn really was logged
            self.assertEqual({n: v.count("giraf") for n, v in text.items() if "giraf" in v}, {})
            return text


if __name__ == "__main__":
    unittest.main()
