"""The part of an S3 client the driver needs (stdlib, SigV4, path style): make a bucket, list, get, put.

Trimmed copy of ../../switch/app/s3lib.py: kustomize does not read files outside its own directory.
"""
import datetime
import hashlib
import hmac
import http.client
import re
import urllib.parse


def sha(data):
    return hashlib.sha256(data).hexdigest()


class S3:
    def __init__(self, host, user, password, port=9000, timeout=30):
        self.host, self.port, self.user, self.password, self.timeout = host, port, user, password, timeout

    def request(self, method, path, params=None, body=b""):
        path = urllib.parse.quote(path)
        query = urllib.parse.urlencode(sorted((params or {}).items()), quote_via=urllib.parse.quote)
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        head = {"host": f"{self.host}:{self.port}", "x-amz-content-sha256": sha(body), "x-amz-date": now}
        names = ";".join(sorted(head))
        lines = "".join(f"{k}:{head[k]}\n" for k in sorted(head))
        canonical = "\n".join([method, path, query, lines, names, sha(body)])
        scope = f"{now[:8]}/us-east-1/s3/aws4_request"
        key = ("AWS4" + self.password).encode()
        for part in (now[:8], "us-east-1", "s3", "aws4_request"):
            key = hmac.new(key, part.encode(), hashlib.sha256).digest()
        to_sign = "\n".join(["AWS4-HMAC-SHA256", now, scope, sha(canonical.encode())])
        signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
        head["authorization"] = (f"AWS4-HMAC-SHA256 Credential={self.user}/{scope}, SignedHeaders={names}, "
                                 f"Signature={signature}")
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            conn.request(method, path + (f"?{query}" if query else ""), body=body, headers=head)
            answer = conn.getresponse()
            return answer.status, answer.read()
        finally:
            conn.close()

    def make_bucket(self, bucket):
        return self.request("PUT", f"/{bucket}")[0] in (200, 409)

    def put(self, bucket, key, data):
        return self.request("PUT", f"/{bucket}/{key}", body=data)[0]

    def get(self, bucket, key):
        status, body = self.request("GET", f"/{bucket}/{key}")
        if status != 200:
            raise RuntimeError(f"get {bucket}/{key}: http {status}")
        return body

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
            keys += re.findall(r"<Key>([^<]*)</Key>", text)
            more = re.search(r"<NextContinuationToken>([^<]*)<", text)
            if not more:
                return keys
            token = more.group(1)
