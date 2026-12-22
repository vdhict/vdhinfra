"""The application side of the switch proof: writes through both addresses all the time, and never knows about the
switch. It is NOT the migration pod, so the network policy must keep it out of a fenced server.

GET /ledger   every attempt: address, key, sha256, start, end, status (200 = acknowledged)
GET /slow     start one long upload per address;  GET /slowstate  how those uploads stand
GET /reach?host=<name>  can this pod open port 9000 there;  GET /quit
"""
import http.server
import json
import os
import socket
import socketserver
import threading
import time
import urllib.parse

from s3lib import CHUNK, S3, sha

BUCKET = "front"
ADDRESSES = {"clusterip": os.environ.get("ADDR_CLUSTERIP", ""), "lb": os.environ.get("ADDR_LB", "")}
PORT_S3 = int(os.environ.get("PORT_S3", "9000"))
SLOW_SECONDS = float(os.environ.get("SLOW_SECONDS", "400"))
INTERVAL = float(os.environ.get("INTERVAL", "0.25"))
USER, PASSWORD = os.environ.get("MINIO_ROOT_USER", ""), os.environ.get("MINIO_ROOT_PASSWORD", "")
ledger, slow, stop = [], [], threading.Event()


def attempts(name, host):
    client, n = S3(host, USER, PASSWORD, PORT_S3), 0
    while not stop.is_set():
        n += 1
        key, data = f"{name}/{n:06d}", os.urandom(1024)
        start = time.time()
        try:
            status = client.put(BUCKET, key, data)
        except Exception as error:
            status = f"error:{type(error).__name__}"
        ledger.append([name, key, sha(data), start, time.time(), status])
        stop.wait(INTERVAL)


def start_slow():
    for name, host in ADDRESSES.items():
        size = 32 * 1024 * 1024
        state = {"addr": name, "key": f"slow/{name}-{len(slow)}", "sent": 0, "size": size, "status": "running"}
        slow.append(state)
        threading.Thread(target=S3(host, USER, PASSWORD, PORT_S3).slow_put, daemon=True,
                         args=(BUCKET, state["key"], size, SLOW_SECONDS / (size / CHUNK), state, time.sleep)).start()


def reach(host):
    try:
        socket.create_connection((host, PORT_S3), timeout=4).close()
        return "open"
    except OSError as error:
        return f"closed:{type(error).__name__}"


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):
        """Without the reverse DNS lookup of HTTPServer, which can take half a minute."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        if url.path == "/ledger":
            answer = list(ledger)
        elif url.path == "/slow":
            start_slow()
            answer = "started"
        elif url.path == "/slowstate":
            answer = slow
        elif url.path == "/reach":
            answer = reach(urllib.parse.parse_qs(url.query)["host"][0])
        elif url.path == "/start":
            for item in ADDRESSES.items():
                threading.Thread(target=attempts, args=item, daemon=True).start()
            answer = "started"
        elif url.path == "/quit":
            stop.set()
            answer = "bye"
        else:
            answer = "ok"
        body = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


if __name__ == "__main__":
    server = Server(("", 8080), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stop.wait(1500)
    time.sleep(2)
