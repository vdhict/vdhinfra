"""Lag of a bucket mirror, measured with a marker object (stdlib only).

Every INTERVAL seconds: write the time as an object to each bucket on SOURCE, read the same object from DESTINATION.
Metric: silo_mirror_marker_timestamp_seconds{bucket} = the newest marker seen at the destination, 0 if none was ever
seen. silo_mirror_full_pass_timestamp_seconds = end of the last clean hourly pass (file written by pass.sh), 0 = never. Any error (source, destination, mirror) leaves the old value in place, so the lag grows: it fails loud.
"""
import datetime
import hashlib
import hmac
import http.client
import http.server
import os
import re
import threading
import time
import urllib.parse

KEY = "mirror-marker"


class S3:
    """Path-style requests with SigV4, one connection each, no retries."""

    def __init__(self, url, user, password, timeout=5):
        parts = urllib.parse.urlsplit(url)
        self.kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        self.host, self.user, self.password, self.timeout = parts.netloc, user, password, timeout

    def request(self, method, path, body=b""):
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        digest = hashlib.sha256(body).hexdigest()
        head = {"host": self.host, "x-amz-content-sha256": digest, "x-amz-date": now}
        names = ";".join(sorted(head))
        canonical = "\n".join([method, path, "", *(f"{k}:{head[k]}" for k in sorted(head)), "", names, digest])
        scope = f"{now[:8]}/us-east-1/s3/aws4_request"
        key = ("AWS4" + self.password).encode()
        for part in scope.split("/"):
            key = hmac.new(key, part.encode(), hashlib.sha256).digest()
        text = "\n".join(["AWS4-HMAC-SHA256", now, scope, hashlib.sha256(canonical.encode()).hexdigest()])
        head["authorization"] = (f"AWS4-HMAC-SHA256 Credential={self.user}/{scope}, SignedHeaders={names}, "
                                 f"Signature={hmac.new(key, text.encode(), hashlib.sha256).hexdigest()}")
        conn = self.kind(self.host, timeout=self.timeout)
        try:
            conn.request(method, path, body=body, headers=head)
            answer = conn.getresponse()
            return answer.status, answer.read()
        finally:
            conn.close()


def servers():
    user, password = os.environ["MINIO_ROOT_USER"], os.environ["MINIO_ROOT_PASSWORD"]
    return S3(os.environ["SOURCE"], user, password), S3(os.environ["DESTINATION"], user, password)


def valid(status, body, now):
    """The marker time, or None. A time in the future is refused: it would hide a stalled mirror."""
    if status != 200 or not re.fullmatch(rb"[0-9]{10}", body) or int(body) > now + 60:
        return None
    return int(body)


def measure(source, destination, seen):
    for bucket in seen:
        path = f"/{bucket}/{KEY}"
        try:
            status, _ = source.request("PUT", path, str(int(time.time())).encode())
            if status != 200:
                print(f"write {bucket}: http {status}", flush=True)
        except (OSError, http.client.HTTPException) as error:
            print(f"write {bucket}: {type(error).__name__}", flush=True)
        try:
            found = valid(*destination.request("GET", path), time.time())
            if found:
                seen[bucket] = found
        except (OSError, http.client.HTTPException) as error:
            print(f"read {bucket}: {type(error).__name__}", flush=True)


def last_clean(path):
    try:
        with open(path) as handle:
            return int(handle.read().strip())
    except (OSError, ValueError):
        return 0


def page(seen, pass_file):
    name = "silo_mirror_marker_timestamp_seconds"
    return "".join([f"# HELP {name} Newest marker time seen at the mirror destination, 0 = never.\n",
                    f"# TYPE {name} gauge\n", *(f'{name}{{bucket="{b}"}} {t}\n' for b, t in seen.items()),
                    "# TYPE silo_mirror_full_pass_timestamp_seconds gauge\n",
                    f"silo_mirror_full_pass_timestamp_seconds {last_clean(pass_file)}\n"])


def main():
    seen = dict.fromkeys(os.environ["BUCKETS"].split(), 0)
    if not seen:
        raise SystemExit("BUCKETS is empty")
    pass_file = os.path.join(os.environ.get("STATE", "/state"), "last-clean")

    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = page(seen, pass_file).encode()
            self.send_response(200)
            self.send_header("content-type", "text/plain; version=0.0.4")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("", int(os.environ.get("PORT", "9180"))), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    source, destination = servers()
    while True:
        measure(source, destination, seen)
        time.sleep(float(os.environ.get("INTERVAL", "15")))


if __name__ == "__main__":
    main()
