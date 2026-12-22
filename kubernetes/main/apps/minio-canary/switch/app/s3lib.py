"""Small S3 client (stdlib only, SigV4, path style, no retries) for the MinIO to Silo switch proof.

Used by driver.py and writer.py in the canary pods and by hack/minio-silo/mini-probe.py on the Mini, so all of them
judge a write the same way: only HTTP 200 counts as acknowledged.
"""
import datetime
import hashlib
import hmac
import http.client
import re
import socket
import urllib.parse

CHUNK = 64 * 1024


def sha(data):
    return hashlib.sha256(data).hexdigest()


class S3:
    def __init__(self, host, user, password, port=9000, timeout=3):
        self.host, self.port, self.user, self.password, self.timeout = host, port, user, password, timeout
        self.conn = None

    def close(self):
        if self.conn:
            self.conn.close()
        self.conn = None

    def _headers(self, method, path, query, payload_hash):
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        day = now[:8]
        head = {"host": f"{self.host}:{self.port}", "x-amz-content-sha256": payload_hash, "x-amz-date": now}
        names = ";".join(sorted(head))
        canonical = "\n".join([method, path, query, "".join(f"{k}:{head[k]}\n" for k in sorted(head)), names,
                               payload_hash])
        scope = f"{day}/us-east-1/s3/aws4_request"
        to_sign = "\n".join(["AWS4-HMAC-SHA256", now, scope, sha(canonical.encode())])
        key = ("AWS4" + self.password).encode()
        for part in (day, "us-east-1", "s3", "aws4_request"):
            key = hmac.new(key, part.encode(), hashlib.sha256).digest()
        sig = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
        head["authorization"] = (f"AWS4-HMAC-SHA256 Credential={self.user}/{scope}, SignedHeaders={names}, "
                                 f"Signature={sig}")
        return head

    def request(self, method, path, params=None, body=b""):
        """One request, connection kept open for the next one. Raises on any network error."""
        path = urllib.parse.quote(path)
        query = urllib.parse.urlencode(sorted((params or {}).items()), quote_via=urllib.parse.quote)
        head = self._headers(method, path, query, sha(body))
        try:
            if self.conn is None:
                self.conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
            self.conn.request(method, path + (f"?{query}" if query else ""), body=body, headers=head)
            answer = self.conn.getresponse()
            return answer.status, answer.read()
        except Exception:
            self.close()
            raise

    def put(self, bucket, key, data):
        return self.request("PUT", f"/{bucket}/{key}", body=data)[0]

    def get(self, bucket, key):
        return self.request("GET", f"/{bucket}/{key}")

    def list(self, bucket):
        keys, token = [], None
        while True:
            params = {"list-type": "2"}
            if token:
                params["continuation-token"] = token
            status, body = self.request("GET", f"/{bucket}", params)
            if status != 200:
                raise RuntimeError(f"list {bucket}: http {status}")
            text = body.decode()
            keys += [urllib.parse.unquote(k) for k in re.findall(r"<Key>([^<]*)</Key>", text)]
            more = re.search(r"<NextContinuationToken>([^<]*)<", text)
            if not more:
                return keys
            token = more.group(1)

    def slow_put(self, bucket, key, size, pause, state, sleep):
        """One upload that takes size / CHUNK * pause seconds. `state` is updated while it runs."""
        conn = http.client.HTTPConnection(self.host, self.port, timeout=15)
        path = f"/{bucket}/{key}"
        try:
            head = self._headers("PUT", path, "", "UNSIGNED-PAYLOAD")
            conn.connect()
            # Small buffer: a dead server must show as an error soon, not after megabytes of buffered sends.
            conn.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 128 * 1024)
            conn.putrequest("PUT", path, skip_host=True, skip_accept_encoding=True)
            for name, value in head.items():
                conn.putheader(name, value)
            conn.putheader("content-length", str(size))
            conn.endheaders()
            while state["sent"] < size:
                conn.send(b"s" * CHUNK)
                state["sent"] += CHUNK
                sleep(pause)
            state["status"] = conn.getresponse().status
        except Exception as error:
            state["status"] = f"error:{type(error).__name__}"
        finally:
            conn.close()
