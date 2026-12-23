# Proof point 5 (tsk-2026-12-20-121): synthetic data only. Modes: seed (fill old MinIO), check (content check old
# MinIO against Silo, then the same-size overwrite control, then empty Silo's share).
import hashlib, os, shutil, sys, time
from concurrent.futures import ThreadPoolExecutor

import boto3
from boto3.s3.transfer import TransferConfig
from botocore.config import Config

E = os.environ
WORK = E.get("WORK", "/work")
SHARE = E.get("SHARE", "/data")  # the NFS share, Silo's datadir
OBJECTS = int(E.get("OBJECTS", 32655))
BYTES = int(E.get("BYTES", 68_800_000_000))  # 68.8 GB, decimal
BIG = int(E.get("BIG", 20))
BIG_SIZE = int(E.get("BIG_SIZE", 1 << 30))
ENC = int(E.get("ENC", 2000))
THREADS = int(E.get("THREADS", 16))
BUCKETS = ("base", "enc", "plain")


def client(url):
    return boto3.client("s3", endpoint_url=url, region_name="us-east-1",
                        config=Config(signature_version="s3v4", s3={"addressing_style": "path"},
                                      retries={"max_attempts": 5}, max_pool_connections=THREADS * 2))


def A():
    return client(E.get("A", "http://127.0.0.1:9000"))


def B():
    return client(E.get("B", "http://127.0.0.1:9100"))


def say(line):
    print(line, flush=True)
    with open(f"{WORK}/result", "a") as f:
        f.write(line + "\n")


def plan():
    """(bucket, key, size): OBJECTS objects, BYTES bytes together, ENC of them with SSE-S3."""
    n = OBJECTS - BIG
    size, extra = divmod(BYTES - BIG * BIG_SIZE, n)
    out = [("base", f"b-{i:03d}", BIG_SIZE) for i in range(BIG)]
    for i in range(n):
        out.append(("enc" if i < ENC else "plain", f"d{i % 64:02d}/o-{i:05d}", size + (i < extra)))
    return out


class Body:
    """Object content: the hash of the name, then a random block repeated from a per-name offset."""
    BLOCK = os.urandom(8 << 20)

    def __init__(self, name, size):
        self.head = hashlib.sha256(name.encode()).hexdigest().encode()[:size]
        self.size, self.pos = size, 0
        self.off = int.from_bytes(hashlib.sha256(name.encode()).digest()[:4], "big") % len(self.BLOCK)

    def read(self, n=-1):
        end = self.size if n is None or n < 0 else min(self.size, self.pos + n)
        parts = []
        while self.pos < end:
            if self.pos < len(self.head):
                p = self.head[self.pos:end]
            else:
                i = (self.off + self.pos - len(self.head)) % len(self.BLOCK)
                p = self.BLOCK[i:i + end - self.pos]
            parts.append(p)
            self.pos += len(p)
        return b"".join(parts)


def wait_up(s3):
    for _ in range(300):
        try:
            return s3.list_buckets()["Buckets"]
        except Exception:
            time.sleep(2)
    raise SystemExit("server does not answer")


def share_files():
    # @eaDir and #recycle are made by the NAS itself.
    return [x for x in os.listdir(SHARE) if x not in ("@eaDir", "#recycle", ".minio.sys")]


def seed():
    a, b = A(), B()
    wait_up(a)
    # Guard for the share: this run ends by emptying Silo, so it only starts on an empty one.
    if wait_up(b) or share_files():
        say("FULL=FAIL step=seed the share is not empty")
        return False
    fs = os.statvfs(SHARE)
    if fs.f_bavail * fs.f_frsize < int(E.get("MIN_FREE", 150_000_000_000)):
        say("FULL=FAIL step=seed share has less than 150 GB free")
        return False
    open(f"{WORK}/share-was-empty", "w").close()
    for bucket in BUCKETS:
        a.create_bucket(Bucket=bucket)
    t0 = time.time()
    cfg = TransferConfig(multipart_threshold=64 << 20, multipart_chunksize=8 << 20, max_concurrency=2)
    cfg.max_in_memory_upload_chunks = 2

    def put(o):
        bucket, key, size = o
        extra = {"ServerSideEncryption": "AES256"} if bucket == "enc" else {}
        body = Body(f"{bucket}/{key}", size)
        if size >= 64 << 20:
            a.upload_fileobj(body, bucket, key, ExtraArgs=extra, Config=cfg)
        else:
            a.put_object(Bucket=bucket, Key=key, Body=body.read(), **extra)

    with ThreadPoolExecutor(THREADS) as ex:
        list(ex.map(put, plan()))
    say(f"seed objects={OBJECTS} bytes={BYTES} seconds={time.time() - t0:.0f}")
    return True


def listing(s3):
    out = {}
    for bk in s3.list_buckets()["Buckets"]:
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bk["Name"]):
            out.update({(bk["Name"], o["Key"]): o["Size"] for o in page.get("Contents", [])})
    return out


def digest(s3, o):
    r = s3.get_object(Bucket=o[0], Key=o[1])
    h = hashlib.sha256()
    for c in r["Body"].iter_chunks(1 << 20):
        h.update(c)
    return h.digest(), r.get("ServerSideEncryption")


def check(label):
    """Every object on both sides, read in full. A read or list error counts as a difference."""
    a, b = A(), B()
    t0 = time.time()
    la, lb = listing(a), listing(b)
    one_side = sorted(set(la) ^ set(lb))
    sizes = sum(la[k] != lb[k] for k in set(la) & set(lb))

    def same(k):
        try:
            x, y = digest(a, k), digest(b, k)
        except Exception as e:
            return k, f"error {type(e).__name__}"
        if x[0] != y[0]:
            return k, "content"
        if x[1] != y[1] or (x[1] == "AES256") != (k[0] == "enc"):
            return k, "encryption"
        return None

    with ThreadPoolExecutor(THREADS) as ex:
        bad = [r for r in ex.map(same, sorted(set(la) & set(lb))) if r]
    secs = time.time() - t0
    say(f"{label} objects={len(la)}/{len(lb)} bytes={sum(la.values())}/{sum(lb.values())} one-side={len(one_side)} "
        f"size-differs={sizes} differ={len(bad)} seconds={secs:.0f}")
    for k, why in bad[:5]:
        say(f"{label} {k[0]}/{k[1]} {why}")
    for k in one_side[:5]:
        say(f"{label} {k[0]}/{k[1]} on one side")
    return la, lb, one_side, bad


def proof():
    la, lb, one_side, bad = check("check")
    if not (len(la) == OBJECTS and sum(la.values()) == BYTES and la == lb and not bad):
        say("FULL=FAIL step=check")
        return False
    # Control: other bytes, same size, on Silo only. Counts and sizes stay equal; the check must name exactly this key.
    bucket, key, size = plan()[-1]
    B().put_object(Bucket=bucket, Key=key, Body=os.urandom(size))
    la, lb, one_side, bad = check("control")
    if not (la == lb and bad == [((bucket, key), "content")]):
        say("FULL=FAIL step=control the same-size overwrite was not found, or more differs")
        return False
    return True


def empty_share():
    """Silo's objects and then its own metadata, so the share is left empty. Also after a FAIL."""
    b = B()
    t0 = time.time()
    keys = list(listing(b))
    for bucket in {x["Name"] for x in b.list_buckets()["Buckets"]}:
        ks = [{"Key": k} for bk, k in keys if bk == bucket]
        for i in range(0, len(ks), 1000):
            response = b.delete_objects(Bucket=bucket, Delete={"Objects": ks[i:i + 1000], "Quiet": True})
            if response.get("Errors"):
                say(f"share NOT emptied: delete_objects errors in {bucket}")
                return False
        b.delete_bucket(Bucket=bucket)
    open(f"{WORK}/kill-silo", "w").close()
    for _ in range(int(E.get("STOP_WAIT", 120))):
        if os.path.exists(f"{WORK}/silo-stopped"):
            break
        time.sleep(1)
    else:
        say("share NOT emptied: Silo did not stop")
        return False
    try:
        shutil.rmtree(f"{SHARE}/.minio.sys")
    except OSError as e:
        say(f"share NOT emptied: {e}")
        return False
    if ".minio.sys" in os.listdir(SHARE):
        say("share NOT emptied: .minio.sys remains")
        return False
    left = len(share_files())
    if left:
        say(f"share NOT emptied: left={left}")
        return False
    say(f"share emptied left={left} seconds={time.time() - t0:.0f}")
    return True


def main(mode):
    if mode == "seed":
        return seed()
    ok = False
    wait_up(B())
    try:
        if os.path.exists(f"{WORK}/failed"):
            say("FULL=FAIL step=" + open(f"{WORK}/failed").read().strip())
        else:
            ok = proof()
    except Exception as e:
        say(f"FULL=FAIL step=check error={type(e).__name__}")
    # A share that was not empty at the start is not ours to empty.
    ours = os.path.exists(f"{WORK}/share-was-empty")
    if not ours and not ok:
        return False
    try:
        cleaned = ours and empty_share()
    except Exception as e:
        say(f"share NOT emptied: {type(e).__name__}: {e}")
        cleaned = False
    if not cleaned:
        say("FULL=FAIL step=cleanup")
        return False
    if ok:
        say("FULL=PASS the copy equals the source and the same-size overwrite was found")
    return ok


if __name__ == "__main__":
    sys.exit(0 if main(sys.argv[1]) else 1)
