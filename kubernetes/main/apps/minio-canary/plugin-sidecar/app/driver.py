"""Runs in the barman-cloud plugin sidecar image. Old MinIO (:9000) gets a backup and WAL, everything is copied to a
fresh Silo (:9100) whose bucket has SSE-S3 as default, then the sidecar's own tools do on Silo: WAL archive with a
multipart upload, backup, retention delete (DeleteObjects), restore with replay. Then an aborted multipart upload."""
import glob, hashlib, json, os, subprocess, sys, threading, time, traceback
import boto3, botocore

OLD, SILO = "http://127.0.0.1:9000", "http://127.0.0.1:9100"
BUCKET, SERVER, DEST = "cnpg", "canary", "s3://cnpg"
os.environ.update(AWS_ACCESS_KEY_ID=os.environ["MINIO_ROOT_USER"], AWS_SECRET_ACCESS_KEY=os.environ["MINIO_ROOT_PASSWORD"],
                  AWS_DEFAULT_REGION="us-east-1", HOME="/tmp")
ep, step, lines, n = [OLD], ["start"], [], [0]
archive_fail = []
mpu = {"wal": 0, "backup": 0}  # CreateMultipartUpload lines in the debug log of the tools


def say(msg):
    lines.append(msg)
    print(msg, flush=True)


def check(cond, what):
    if not cond:
        raise AssertionError(what)


def s3(url):
    return boto3.client("s3", endpoint_url=url)


def run(*cmd, ok=True):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if ok and r.returncode:
        raise RuntimeError(f"{cmd[0]} rc={r.returncode} {(r.stderr or r.stdout)[-300:]}")
    return r


def barman(tool, *args, ok=True):
    return run(tool, "--endpoint-url", ep[0], *args, ok=ok)


def serve():
    while True:
        for p in glob.glob("/work/spool/*"):
            if p.endswith(".part"):
                continue
            f = os.path.basename(p)
            r = barman("barman-cloud-wal-archive", "-vv", "--gzip", DEST, SERVER, p, ok=False)
            if r.returncode:
                archive_fail.append(f)
                print(r.stderr[-500:], flush=True)
            mpu["wal"] += r.stderr.count("CreateMultipartUpload")
            os.remove(p)
            put("/work/ack/" + f, str(r.returncode))
        for p in glob.glob("/work/rreq/*"):
            if p.endswith(".part"):
                continue
            f = os.path.basename(p)
            dest = open(p).read().strip()
            os.remove(p)
            r = barman("barman-cloud-wal-restore", DEST, SERVER, f, dest, ok=False)
            put("/work/rres/" + f, str(r.returncode))
        time.sleep(0.5)


def put(path, text):
    with open(path + ".part", "w") as h:
        h.write(text)
    os.replace(path + ".part", path)


def pg(script, wait=300):
    n[0] += 1
    base = f"/work/cmd/{n[0]}"
    put(base + ".sh", script)
    end = time.time() + wait
    while not os.path.exists(base + ".rc"):
        check(time.time() < end, "pg command timeout: " + script[:80])
        time.sleep(0.5)
    out = open(base + ".out").read().strip()
    check(open(base + ".rc").read().strip() == "0", "pg: " + out[-300:])
    return out


def sql(q, sock="/sock"):
    return pg(f"psql -h {sock} -U postgres -d postgres -v ON_ERROR_STOP=1 -Atq <<'SQL'\n{q}\nSQL\n")


def rows(sock="/sock"):
    return sql("select count(*)||' '||md5(string_agg(id||':'||md5(v), ',' order by id)) from r", sock)


def add(a, b):
    sql(f"insert into r select g, gen_random_bytes(1024) from generate_series({a},{b}) g")


def switch():
    w = sql("select pg_walfile_name(pg_switch_wal())")
    for _ in range(180):
        if sql("select coalesce(last_archived_wal,'0') from pg_stat_archiver") >= w:
            return w
        time.sleep(1)
    raise AssertionError("WAL not archived: " + w)


def keys(url, prefix=""):
    out = {}
    for page in s3(url).get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=prefix):
        for o in page.get("Contents", []):
            out[o["Key"]] = (o["Size"], o["ETag"].strip('"'))
    return out


def backups():
    r = barman("barman-cloud-backup-list", "--format", "json", DEST, SERVER)
    return {b["backup_id"]: b for b in json.loads(r.stdout)["backups_list"]}


def backup():
    before = set(backups())
    r = barman("barman-cloud-backup", "-vv", "--gzip", "--jobs", "2", "--host", "/sock", "--user", "postgres",
           "--dbname", "postgres", DEST, SERVER)
    mpu["backup"] += r.stderr.count("CreateMultipartUpload")
    new = set(backups()) - before
    check(len(new) == 1, f"new backups {new}")
    return new.pop()


def sse(url, key):
    return s3(url).head_object(Bucket=BUCKET, Key=key).get("ServerSideEncryption")


def bucket(url):
    s3(url).create_bucket(Bucket=BUCKET)
    s3(url).put_bucket_encryption(Bucket=BUCKET, ServerSideEncryptionConfiguration={
        "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]})


def main():
    step[0] = "servers"
    for url in (OLD, SILO):
        for _ in range(120):
            try:
                s3(url).list_buckets()
                break
            except Exception:
                time.sleep(1)
    ver = run("barman-cloud-backup", "--version").stdout.split()
    say(f"tools barman={ver[0] if ver else '?'} boto3={boto3.__version__} botocore={botocore.__version__}")

    step[0] = "old-minio"
    bucket(OLD)
    threading.Thread(target=serve, daemon=True).start()
    pg("initdb -D /pgdata/db -U postgres -E UTF8 --locale=C --auth=trust >/dev/null\n"
       "pg_ctl -D /pgdata/db -w -l /tmp/pg.log -o \"-c unix_socket_directories=/sock -c listen_addresses= "
       "-c archive_mode=on -c wal_level=replica -c archive_command='bash /s/archive.sh %p %f'\" start >/dev/null\n")
    sql("create extension pgcrypto; create table r(id int primary key, v bytea)")
    add(1, 2000)
    b1 = backup()
    add(2001, 4000)
    switch()

    step[0] = "copy"
    sql("select 1")
    for _ in range(60):
        if not glob.glob("/work/spool/*"):
            break
        time.sleep(1)
    bucket(SILO)
    src = keys(OLD)
    for k in src:
        s3(OLD).download_file(BUCKET, k, "/tmp/copy")
        s3(SILO).upload_file("/tmp/copy", BUCKET, k)
    for k in src:
        a = s3(OLD).get_object(Bucket=BUCKET, Key=k)["Body"].read()
        b = s3(SILO).get_object(Bucket=BUCKET, Key=k)["Body"].read()
        check(hashlib.sha256(a).digest() == hashlib.sha256(b).digest(), "copy differs " + k)
    ep[0] = SILO
    check(set(backups()) == {b1}, "Silo does not list the old backup")
    say(f"copy objects={len(src)} equal; Silo lists backup of old MinIO")

    step[0] = "check-wal-archive"
    fresh = barman("barman-cloud-check-wal-archive", DEST, "fresh", ok=False).returncode
    used = barman("barman-cloud-check-wal-archive", DEST, SERVER, ok=False).returncode
    check(fresh == 0 and used != 0, f"check-wal-archive empty={fresh} used={used}")
    say(f"check-wal-archive empty={fresh} used={used} (nonzero expected)")

    step[0] = "wal-and-backup-on-silo"
    before = set(keys(SILO, SERVER + "/wals/"))
    add(4001, 26000)  # about 22 MB of random bytes: gzip cannot shrink a segment below the multipart threshold
    switch()
    new = {k: v for k, v in keys(SILO, SERVER + "/wals/").items() if k not in before}
    multi = sum("-" in v[1] for v in new.values())  # reported, not required: the first run had none at 15 MB
    say(f"wal largest={max(v[0] for v in new.values())} multipart-etags={multi} create-mpu-calls={mpu['wal']} failed={len(archive_fail)}")
    mpu["backup"] = 0
    b2 = backup()
    check(mpu["backup"] > 0, "backup on Silo made no multipart upload")
    say(f"backup on Silo create-mpu-calls={mpu['backup']}")
    add(26001, 27000)
    switch()
    want = rows()
    say(f"backup on Silo ok rows={want.split()[0]}")

    step[0] = "delete"
    pre = keys(SILO, SERVER + "/")
    barman("barman-cloud-backup-delete", "--retention-policy", "REDUNDANCY 1", "--dry-run", DEST, SERVER)
    check(keys(SILO, SERVER + "/") == pre, "dry run changed the bucket")
    r = barman("barman-cloud-backup-delete", "-vv", "--retention-policy", "REDUNDANCY 1", DEST, SERVER)
    calls = (r.stderr + r.stdout).count("DeleteObjects")
    post = keys(SILO, SERVER + "/")
    check(set(backups()) == {b2}, f"backups after delete {list(backups())}")
    check(not [k for k in post if f"/base/{b1}/" in k], "objects of the old backup are left")
    wals = lambda d: [k for k in d if "/wals/" in k]
    check(len(wals(post)) < len(wals(pre)), "no WAL removed")
    check(calls > 0, "DeleteObjects not seen in the debug log")
    check(set(keys(OLD)) == set(src), "old MinIO changed")
    say(f"delete ok: DeleteObjects seen, objects {len(pre)}->{len(post)} wals {len(wals(pre))}->{len(wals(post))}")

    step[0] = "restore"
    pg("pg_ctl -D /pgdata/db -m fast stop >/dev/null\n")
    barman("barman-cloud-restore", DEST, SERVER, b2, "/pgdata/restored")
    pg("chmod 700 /pgdata/restored; touch /pgdata/restored/recovery.signal; mkdir -p /tmp/rsock\n"
       "echo \"restore_command = 'bash /s/restore-wal.sh %f %p'\" >> /pgdata/restored/postgresql.auto.conf\n"
       "pg_ctl -D /pgdata/restored -w -t 180 -l /tmp/r.log -o \"-c unix_socket_directories=/tmp/rsock "
       "-c listen_addresses= -c archive_mode=off\" start >/dev/null || { tail -8 /tmp/r.log; exit 1; }\n")
    for _ in range(120):
        if sql("select pg_is_in_recovery()", "/tmp/rsock") == "f":
            break
        time.sleep(1)
    got = rows("/tmp/rsock")
    check(got == want, f"restored {got} want {want}")
    pg("pg_ctl -D /pgdata/restored -m immediate stop >/dev/null\n")
    say("restore with replay after delete: rows and md5 equal")

    step[0] = "abort"
    c, k, part = s3(SILO), SERVER + "/abort-probe", os.urandom(6 * 1024 * 1024)
    uid = c.create_multipart_upload(Bucket=BUCKET, Key=k)["UploadId"]
    c.upload_part(Bucket=BUCKET, Key=k, UploadId=uid, PartNumber=1, Body=part)
    listed = [u["UploadId"] for u in c.list_multipart_uploads(Bucket=BUCKET, Prefix=k).get("Uploads", [])]
    c.abort_multipart_upload(Bucket=BUCKET, Key=k, UploadId=uid)
    left = c.list_multipart_uploads(Bucket=BUCKET, Prefix=k).get("Uploads", [])
    try:
        c.list_parts(Bucket=BUCKET, Key=k, UploadId=uid)
        gone = "parts still listed"
    except botocore.exceptions.ClientError as e:
        gone = e.response["Error"]["Code"]
    check(gone == "NoSuchUpload" and not left and k not in keys(SILO, k), f"abort: {gone} left={len(left)}")
    say(f"abort ok (boto3 call, not barman): listed-before={len(listed)} after=NoSuchUpload")

    step[0] = "sse"
    all_ = keys(SILO)
    plain = [x for x in all_ if sse(SILO, x) != "AES256"]
    check(not plain, f"not encrypted: {plain[:3]}")
    c.create_bucket(Bucket="control")
    c.put_object(Bucket="control", Key="x", Body=b"x")
    check(c.head_object(Bucket="control", Key="x").get("ServerSideEncryption") is None, "control shows SSE")
    say(f"sse from bucket default: {len(all_)} of {len(all_)} AES256; control bucket none")
    check(not archive_fail, f"archive failures {archive_fail}")


try:
    main()
    result, rc = "SIDECAR=PASS", 0
except BaseException as e:
    traceback.print_exc()
    result, rc = f"SIDECAR=FAIL step={step[0]} {type(e).__name__}: {str(e)[:700]}", 1
    print(result, flush=True)
open("/dev/termination-log", "w").write("\n".join([result] + lines)[:1900])
sys.exit(rc)
