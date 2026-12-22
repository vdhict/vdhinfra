#!/usr/bin/env python3
"""Offline test of the switch proof: the real driver, writer and Mini probe against a small fake S3 and Kubernetes API.

The good run must end in PASS, and each planted fault must end in FAIL. It tests our scripts, not MinIO or Cilium.
"""
import contextlib
import http.server
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse

HERE = pathlib.Path(__file__).resolve().parent
APP = HERE.parents[1] / "kubernetes/main/apps/minio-canary/switch/app"
sys.path.insert(0, str(APP))
from writer import Server  # noqa: E402

KEYS = {"MINIO_ROOT_USER": "u", "MINIO_ROOT_PASSWORD": "p"}


class World:
    def __init__(self, fault):
        self.fault, self.store = fault, {"minio": {}, "silo": {}}
        self.front, self.generation = {"minio": True, "silo": False}, 1

    def open_server(self):
        return next((s for s, on in self.front.items() if on), None)


def serve(handler):
    server = Server(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1]


def s3_handler(world, server):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def target(self):
            if server:
                return server
            if world.fault == "leak" and not world.open_server():
                return "minio"
            return world.open_server()

        def answer(self, status, body=b""):
            self.send_response(status)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_PUT(self):
            name, generation = self.target(), world.generation
            left, data = int(self.headers.get("content-length", 0)), b""
            while left:
                part = self.rfile.read(min(65536, left))
                if not part or (not server and world.generation != generation):
                    self.close_connection = True
                    return
                left, data = left - len(part), data + part
            if not name:
                self.close_connection = True
                return
            key = urllib.parse.unquote(self.path.strip("/")).partition("/")[2]
            if key and not (world.fault == "lost" and key.endswith("000007")):
                world.store[name][key] = data
            self.answer(200)

        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            key = urllib.parse.unquote(url.path.strip("/")).partition("/")[2]
            if key:
                self.answer(200, world.store[server][key])
            else:
                self.answer(200, "".join(f"<Key>{k}</Key>" for k in sorted(world.store[server])).encode())

        def log_message(self, *_):
            pass
    return Handler


def api_handler(world):
    label = "storage.vdhict.nl/s3-front"

    class Handler(http.server.BaseHTTPRequestHandler):
        def reply(self, data):
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if "/deployments/" in self.path:
                self.reply({"metadata": {"generation": 1}, "status": {"observedGeneration": 1}})
            elif "/pods" in self.path:
                name = re.search(r"switch-(\w+)", self.path).group(1)
                labels = {label: "true"} if world.front[name] else {}
                self.reply({"items": [{"metadata": {"labels": labels}, "status": {
                    "podIP": name, "conditions": [{"type": "Ready", "status": "True"}]}}]})
            else:
                name = world.open_server()
                self.reply({"items": [{"endpoints": [{"addresses": [name]}] if name else None}]})

        def do_PATCH(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            name = re.search(r"switch-(\w+)", self.path).group(1)
            world.front[name] = body["spec"]["template"]["metadata"]["labels"][label] == "true"
            world.generation += 1
            self.reply({})

        def log_message(self, *_):
            pass
    return Handler


WRITER = """
import sys; sys.path.insert(0, {app!r})
import http.server, threading, writer, urllib.request
api = {api!r}
def reach(host):
    import json
    name = host.split("-")[1]
    pods = json.load(urllib.request.urlopen(api + "/pods?switch-" + name))["items"]
    fenced = not pods[0]["metadata"]["labels"]
    return "open" if not fenced or {fault!r} == "nopolicy" else "closed"
writer.reach = reach
s = writer.Server(("127.0.0.1", {port}), writer.Handler)
threading.Thread(target=s.serve_forever, daemon=True).start()
writer.stop.wait(60)
"""


def play(fault, mini=False):
    world = World(fault)
    front, api = serve(s3_handler(world, None)), f"http://127.0.0.1:{serve(api_handler(world))}"
    ports = {s: serve(s3_handler(world, s)) for s in ("minio", "silo")}
    port = serve(http.server.BaseHTTPRequestHandler) + 1
    with tempfile.TemporaryDirectory() as tmp:
        out = pathlib.Path(tmp, "termination")
        env = {**os.environ, **KEYS, "ADDR_CLUSTERIP": "127.0.0.1", "ADDR_LB": "127.0.0.1", "PORT_S3": str(front),
               "SLOW_SECONDS": "60", "INTERVAL": "0.05", "API": api, "WRITER": f"http://127.0.0.1:{port}",
               "TERMINATION": str(out), "HOLD": "4", "TRAFFIC": "2", "MIN_HITS": "5",
               "MIGRATE_MINIO": "127.0.0.1", "MIGRATE_SILO": "127.0.0.1", "PORT_MINIO": str(ports["minio"]),
               "PORT_SILO": str(ports["silo"]), "PYTHONDONTWRITEBYTECODE": "1"}
        writer = subprocess.Popen([sys.executable, "-c", WRITER.format(app=str(APP), api=api, fault=fault, port=port)],
                                  env=env)
        log = pathlib.Path(tmp, "mini.log")
        if mini:
            sys.path[:0] = [str(HERE)]
            probe = __import__("mini-probe")
            threading.Thread(target=probe.run, args=(log, "127.0.0.1", front, 40, 0.05), daemon=True).start()
        try:
            code = subprocess.run([sys.executable, str(APP / "driver.py")], env=env, capture_output=True,
                                  timeout=110).returncode
        finally:
            writer.kill()
            writer.wait()
        text = out.read_text()
        judged = None
        if mini:
            time.sleep(1)
            pod = pathlib.Path(tmp, "pod.json")
            pod.write_text(json.dumps({"items": [{"status": {"containerStatuses": [
                {"name": "driver", "state": {"terminated": {"message": text}}}]}}]}))
            judged = probe.judge(log, pod)
        return code, text, judged


class Switch(unittest.TestCase):
    def test_good(self):
        code, text, judged = play(None, mini=True)
        self.assertEqual((code, text.split("\n")[0], judged), (0, "SWITCH=PASS", 0), text)
        self.assertLess(len(text), 4000)

    def test_faults(self):
        for fault, words in (("leak", "acknowledged on lb while fenced"), ("lost", "acknowledged writes missing"),
                             ("nopolicy", "control: the writer reaches fenced Silo")):
            with self.subTest(fault):
                code, text, _ = play(fault)
                self.assertEqual((code, text.split("\n")[0]), (1, "SWITCH=FAIL"), text)
                self.assertIn(words, text)

    def judge(self, leak=False):
        """A driver that says PASS and a hand-made Mini log, so only the judge itself can find the leak."""
        sys.path[:0] = [str(HERE)]
        probe = __import__("mini-probe")
        windows = {"to-silo": (1000, 1010, 1130, 1140), "back": (1200, 1210, 1330, 1340)}
        message = "\n".join(["SWITCH=PASS"] + [f"WINDOW {tag} begin={b} fenced={f} released={r} opened={o}"
                                               for tag, (b, f, r, o) in windows.items()])
        lines = []
        for second in range(960, 1380):
            fenced = any(b <= second <= o for b, _, _, o in windows.values())
            status = "error:ConnectionRefusedError" if fenced else 200
            if leak and second == 1270:
                status = 200
            lines.append({"kind": "put", "start": second, "end": second, "status": status})
        for begin, *_ in windows.values():
            lines.append({"kind": "long", "start": begin - 30, "end": begin + 5, "status": "error:BrokenPipeError"})
        with tempfile.TemporaryDirectory() as tmp:
            log, pod = pathlib.Path(tmp, "mini.log"), pathlib.Path(tmp, "pod.json")
            log.write_text("\n".join(map(json.dumps, lines)))
            pod.write_text(json.dumps({"items": [{"status": {"containerStatuses": [
                {"name": "driver", "state": {"terminated": {"message": message}}}]}}]}))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                return probe.judge(log, pod), out.getvalue()

    def test_judge_leak(self):
        code, text = self.judge()
        self.assertEqual(code, 0, text)
        code, text = self.judge(leak=True)
        self.assertEqual(code, 1, text)
        self.assertIn("to-silo PASS", text)
        self.assertRegex(text, r"back FAIL .* fenced-acked=1 ")
        self.assertIn("MINI=FAIL", text)


if __name__ == "__main__":
    unittest.main()
