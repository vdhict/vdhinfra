"""Single-node Silo proof. Only fixed step names ever reach the termination log."""
import os
from pathlib import Path
import subprocess
import time

BUCKET = "sse-proof"
ENDPOINT = "http://127.0.0.1:9000"
MARKER = b"FORGE-SSE-CANARY-MARKER"
WAL = "000000010000000000000001"
WAL_KEY = f"barman/canary/wals/{WAL[:16]}/{WAL}"


def clients():
    import boto3
    from botocore.config import Config
    from botocore.exceptions import ClientError, EndpointConnectionError

    os.environ["AWS_ACCESS_KEY_ID"] = Path("/keys/root/user").read_text()
    os.environ["AWS_SECRET_ACCESS_KEY"] = Path("/keys/root/password").read_text()
    config = Config(connect_timeout=2, read_timeout=10, retries={"max_attempts": 1},
                    s3={"addressing_style": "path"})
    servers = []
    for url in (ENDPOINT, "http://127.0.0.1:9100"):
        server = boto3.client("s3", endpoint_url=url, config=config)
        for _ in range(60):
            try:
                server.list_buckets()
                break
            except (ClientError, EndpointConnectionError):
                time.sleep(1)
        else:
            raise TimeoutError
        server.create_bucket(Bucket=BUCKET)
        servers.append(server)
    return servers[0], servers[1], ClientError


def archive(path):
    # No gzip: compression alone would hide the marker.
    subprocess.run(["barman-cloud-wal-archive", "--endpoint-url", ENDPOINT,
                    "-e", "AES256", f"s3://{BUCKET}/barman", "canary", str(path)],
                   check=True, timeout=120, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def on_disk(directory, size, sealed):
    # Large objects on this single drive have xl.meta and UUID/part.N files.
    # Require payload bytes so missing, truncated or unreadable data cannot pass.
    meta = (directory / "xl.meta").read_bytes()
    if not meta or (b"Server-Side-Encryption" in meta) != sealed:
        return False
    total = 0
    visible = MARKER in meta
    for version in directory.iterdir():
        if version.is_dir():
            for part in version.iterdir():
                data = part.read_bytes()
                visible |= MARKER in data
                if part.name.startswith("part."):
                    total += len(data)
    return total >= size and visible != sealed


def matches(server, key, payload):
    obj = server.get_object(Bucket=BUCKET, Key=key)
    return obj["ServerSideEncryption"] == "AES256" and obj["Body"].read() == payload


def refused(server, payload, client_error):
    # Prove ordinary writes work. A timeout or authentication failure is inconclusive.
    server.put_object(Bucket=BUCKET, Key="plain", Body=payload)
    try:
        server.put_object(Bucket=BUCKET, Key="sealed", Body=payload, ServerSideEncryption="AES256")
    except client_error as exc:
        error = exc.response["Error"]
        message = error.get("Message", "").lower()
        return (error["Code"] in ("KMSNotConfigured", "XMinioKMSNotConfigured")
                or ("kms" in message and "not configured" in message))
    return False


def run(log, disk=Path("/data"), tmp=Path("/tmp")):
    step = "setup"

    def passed():
        print("PASS", step, file=log, flush=True)

    try:
        server, control, client_error = clients()
        # Incompressible blocks with a marker in every block, well above the inline threshold.
        block = MARKER + os.urandom(65536 - len(MARKER))
        payload = block * 16
        bucket = disk / BUCKET
        passed()

        step = "sse-roundtrip"
        server.put_object(Bucket=BUCKET, Key="sealed", Body=payload, ServerSideEncryption="AES256")
        if not matches(server, "sealed", payload):
            raise ValueError
        passed()

        step = "plaintext-control"
        server.put_object(Bucket=BUCKET, Key="plain", Body=payload)
        if not on_disk(bucket / "plain", len(payload), False):
            raise ValueError
        passed()

        step = "sse-disk"
        if not on_disk(bucket / "sealed", len(payload), True):
            raise ValueError
        passed()

        step = "wal-archive"
        wal = payload * 16
        path = tmp / WAL
        path.write_bytes(wal)
        archive(path)
        if not matches(server, WAL_KEY, wal):
            raise ValueError
        passed()

        step = "wal-disk"
        if not on_disk(bucket / WAL_KEY, len(wal), True):
            raise ValueError
        passed()

        step = "no-kms-refusal"
        if not refused(control, payload, client_error):
            raise ValueError
        passed()
        return 0
    except Exception:
        print("FAIL", step, file=log, flush=True)
        return 1


if __name__ == "__main__":
    with open("/dev/termination-log", "w") as result:
        raise SystemExit(run(result))
