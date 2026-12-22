"""Proof point 8, operator part, of docs/runbooks/minio-to-silo-swap.md, on throwaway servers and invented data.

Silo is in front. The CNPG operator archives and backs up drill-pg to it, VolSync backs up drill-files to it, and the
standby copy goes to old MinIO. Then Silo is taken away, step 3 of "If Silo dies" is done and old MinIO gets the front
label. Both operators must carry on by themselves and everything must come back from old MinIO. Two controls must show
a fault while nothing is in front: WAL archiving fails and queues, a VolSync round does not complete. The result is
the termination message of this container: DRILL=PASS, or DRILL=FAIL with the step.
"""
import json
import os
import pathlib
import signal
import ssl
import subprocess
import sys
import time
import traceback
import urllib.request

from s3 import S3, sha

NS = "minio-canary"
LABEL = "storage.vdhict.nl/s3-front"
FRONT, OLD, SILO = "drill-front", "drill-minio", "drill-silo"
BUCKETS = ("cnpg", "volsync")
API = "https://kubernetes.default.svc"
TOKEN_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"
TERMINATION = os.environ.get("TERMINATION", "/dev/termination-log")
FILES = pathlib.Path(os.environ.get("FILES", "/files"))
RESTORE = pathlib.Path(os.environ.get("RESTORE", "/restore"))
# How long a VolSync round gets to complete while nothing is in front.
HELD = float(os.environ.get("HELD", "90"))
PAUSE = float(os.environ.get("PAUSE", "2"))
CNPG = f"/apis/postgresql.cnpg.io/v1/namespaces/{NS}"
VOLSYNC = f"/apis/volsync.backube/v1alpha1/namespaces/{NS}"
ROWS = "select count(*)||' '||md5(string_agg(id||':'||v, ',' order by id)) from canary_rows"
facts = []
step = "start"


def note(text):
    facts.append(text)
    print(step, text, flush=True)


def need(ok, text):
    if not ok:
        raise RuntimeError(text)


def api(method, path, body=None):
    with open(f"{TOKEN_DIR}/token") as handle:
        head = {"accept": "application/json", "authorization": "Bearer " + handle.read().strip()}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        head["content-type"] = "application/merge-patch+json" if method == "PATCH" else "application/json"
    call = urllib.request.Request(API + path, data=data, headers=head, method=method)
    context = ssl.create_default_context(cafile=f"{TOKEN_DIR}/ca.crt")
    with urllib.request.urlopen(call, timeout=15, context=context) as answer:
        return json.load(answer)


def wait(what, check, seconds=300):
    end = time.time() + seconds
    while True:
        try:
            value = check()
            if value:
                return value
        except Exception as error:
            print("waiting", what, type(error).__name__, str(error)[:200], flush=True)
        if time.time() >= end:
            raise RuntimeError(f"timeout: {what}")
        time.sleep(PAUSE)


def sql(query, host="drill-pg-rw"):
    command = ["psql", "-h", host, "-U", "postgres", "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-Atqc", query]
    done = subprocess.run(command, capture_output=True, text=True, timeout=60,
                          env={**os.environ, "PGCONNECT_TIMEOUT": "10"})
    if done.returncode:
        raise RuntimeError(f"psql: {done.stderr.strip()[:200]}")
    return done.stdout.strip()


def client(server):
    return S3(server, os.environ["MINIO_ROOT_USER"], os.environ["MINIO_ROOT_PASSWORD"])


# -- servers ----------------------------------------------------------------------------------------------------------

def pods(name):
    return api("GET", f"/api/v1/namespaces/{NS}/pods?labelSelector=app.kubernetes.io/name%3D{name}")["items"]


def endpoints():
    query = f"?labelSelector=kubernetes.io/service-name%3D{FRONT}"
    slices = api("GET", f"/apis/discovery.k8s.io/v1/namespaces/{NS}/endpointslices{query}")["items"]
    return sorted(a for s in slices for e in (s.get("endpoints") or []) for a in e["addresses"])


def ready(name):
    found = pods(name)
    return len(found) == 1 and not found[0]["metadata"].get("deletionTimestamp") and any(
        c["type"] == "Ready" and c["status"] == "True" for c in found[0]["status"].get("conditions", []))


def in_front(name):
    return ready(name) and endpoints() == [pods(name)[0]["status"]["podIP"]]


# -- CNPG and VolSync -------------------------------------------------------------------------------------------------

def owner():
    """Everything the driver creates goes away with the Cluster drill-pg when Flux prunes it."""
    uid = api("GET", f"{CNPG}/clusters/drill-pg")["metadata"]["uid"]
    return [{"apiVersion": "postgresql.cnpg.io/v1", "kind": "Cluster", "name": "drill-pg", "uid": uid}]


def create(base, plural, version, kind, name, spec):
    api("POST", f"{base}/{plural}", {"apiVersion": version, "kind": kind,
                                     "metadata": {"name": name, "ownerReferences": owner()}, "spec": spec})


def healthy(name):
    status = api("GET", f"{CNPG}/clusters/{name}").get("status", {})
    return any(c["type"] == "Ready" and c["status"] == "True" for c in status.get("conditions", []))


def backup(name):
    create(CNPG, "backups", "postgresql.cnpg.io/v1", "Backup", name,
           {"cluster": {"name": "drill-pg"}, "method": "barmanObjectStore"})

    def done():
        phase = api("GET", f"{CNPG}/backups/{name}").get("status", {}).get("phase")
        return phase if phase in ("completed", "failed") else None
    phase = wait(f"backup {name}", done, 420)
    need(phase == "completed", f"backup {name} {phase}")


def switch_wal():
    return sql("select pg_walfile_name(pg_switch_wal())")


def archived(segment):
    wait(f"wal {segment} archived",
         lambda: sql("select coalesce(last_archived_wal,'') from pg_stat_archiver") >= segment, 600)


def queued():
    return int(sql("select count(*) from pg_ls_dir('pg_wal/archive_status') f where f like '%.ready'"))


def failed_archives():
    return int(sql("select failed_count from pg_stat_archiver"))


def add(first, last):
    sql(f"insert into canary_rows select g, md5(g::text) from generate_series({first},{last}) g")


def restic(extra):
    mover = {"runAsNonRoot": True, "runAsUser": 26, "runAsGroup": 26, "fsGroup": 26,
             "seccompProfile": {"type": "RuntimeDefault"}}
    return {"repository": "drill-s3", "copyMethod": "Direct", "cacheCapacity": "1Gi",
            "cacheStorageClassName": "rook-ceph-block", "cacheAccessModes": ["ReadWriteOnce"],
            "moverSecurityContext": mover, "moverPodLabels": {"drill.vdhict.nl/role": "volsync-mover"},
            "moverResources": {"requests": {"cpu": "50m", "memory": "128Mi"}, "limits": {"memory": "1Gi"}}, **extra}


def synced(plural, name, tag):
    status = api("GET", f"{VOLSYNC}/{plural}/{name}").get("status", {})
    return status.get("lastManualSync") == tag and status.get("latestMoverStatus", {}).get("result") == "Successful"


def write_files(prefix, count):
    for i in range(count):
        (FILES / f"{prefix}-{i}.bin").write_bytes(os.urandom(64 * 1024))


def digests(root):
    return {p.name: sha(p.read_bytes()) for p in root.iterdir() if p.is_file()}


# -- the drill --------------------------------------------------------------------------------------------------------

def run():
    global step
    step = "0-start"
    wait("silo in front", lambda: in_front(SILO) and ready(OLD))
    for server in (SILO, OLD):
        for bucket in BUCKETS:
            wait(f"bucket {bucket} on {server}", lambda s=server, b=bucket: client(s).make_bucket(b), 60)

    step = "1-on-silo"
    wait("drill-pg ready", lambda: healthy("drill-pg"), 600)
    wait("sql", lambda: sql("select 1") == "1")
    sql("create table if not exists canary_rows(id int primary key, v text)")
    add(1, 3000)
    archived(switch_wal())
    backup("drill-b1")
    write_files("before", 8)
    create(VOLSYNC, "replicationsources", "volsync.backube/v1alpha1", "ReplicationSource", "drill-files",
           {"sourcePVC": "drill-files", "trigger": {"manual": "r1"},
            "restic": restic({"retain": {"last": "10"}, "pruneIntervalDays": 30})})
    wait("volsync round 1", lambda: synced("replicationsources", "drill-files", "r1"), 420)
    note("backup1+round1 on silo ok")

    step = "1-standby"
    source, target = client(SILO), client(OLD)
    copied = 0
    for bucket in BUCKETS:
        for key in source.list(bucket):
            need(target.put(bucket, key, source.get(bucket, key)) == 200, f"copy {bucket}/{key}")
            copied += 1
    need(copied > 0, "nothing to copy to old MinIO")
    # WAL that reaches Silo after the copy: the gap the standby does not have.
    add(3001, 4000)
    archived(switch_wal())

    step = "2-silo-gone"
    api("PATCH", f"/apis/apps/v1/namespaces/{NS}/deployments/{SILO}", {"spec": {"replicas": 0}})
    wait("silo gone", lambda: not pods(SILO) and not endpoints(), 120)
    failed = failed_archives()
    add(4001, 5000)
    outage = switch_wal()
    wait("control: archiving fails", lambda: failed_archives() > failed and queued() > 0, 600)
    note(f"control wal fails queued={queued()}")
    write_files("during", 4)
    api("PATCH", f"{VOLSYNC}/replicationsources/drill-files", {"spec": {"trigger": {"manual": "r2"}}})
    end = time.time() + HELD
    while time.time() < end:
        need(not synced("replicationsources", "drill-files", "r2"), "control: a VolSync round completed, no server")
        time.sleep(PAUSE)
    note("control volsync round held")

    step = "3-retention"
    api("PATCH", f"{CNPG}/clusters/drill-pg", {"spec": {"backup": {"retentionPolicy": None}}})
    left = api("GET", f"{CNPG}/clusters/drill-pg")["spec"]["backup"].get("retentionPolicy")
    need(not left, f"retentionPolicy still {left}")

    step = "4-old-in-front"
    api("PATCH", f"/apis/apps/v1/namespaces/{NS}/deployments/{OLD}",
        {"spec": {"template": {"metadata": {"labels": {LABEL: "true"}}}}})
    wait("old MinIO in front", lambda: in_front(OLD) and not pods(SILO), 180)
    archived(outage)
    wait("wal queue empty", lambda: queued() == 0)
    note("wal drained by itself")
    backup("drill-b2")
    wait("volsync round 2", lambda: synced("replicationsources", "drill-files", "r2"), 900)
    note("backup2+round2 on old ok")

    step = "5-restore"
    add(5001, 6000)
    archived(switch_wal())
    want = sql("select 6000||' '||md5(string_agg(g||':'||md5(g::text), ',' order by g)) from generate_series(1,6000) g")
    need(sql(ROWS) == want, "live rows differ from what was written")
    spec = api("GET", f"{CNPG}/clusters/drill-pg")["spec"]
    store = {k: v for k, v in spec["backup"]["barmanObjectStore"].items() if k != "data"}
    create(CNPG, "clusters", "postgresql.cnpg.io/v1", "Cluster", "drill-pg-restore",
           {"instances": 1, "enablePDB": False, "imageName": spec["imageName"], "enableSuperuserAccess": True,
            "superuserSecret": {"name": "drill-pg-super"}, "storage": spec["storage"], "resources": spec["resources"],
            "bootstrap": {"recovery": {"source": "origin"}},
            "externalClusters": [{"name": "origin", "barmanObjectStore": {**store, "serverName": "drill-pg"}}]})
    wait("restored cluster ready", lambda: healthy("drill-pg-restore"), 900)
    got = wait("restored rows", lambda: sql(ROWS, "drill-pg-restore-rw"), 120)
    need(got == want, f"restored rows: {got.split()[0]} of 6000 or content differs")
    note("pg restore 6000 rows md5 equal")
    create(VOLSYNC, "replicationdestinations", "volsync.backube/v1alpha1", "ReplicationDestination", "drill-restore",
           {"trigger": {"manual": "back"}, "restic": restic({"destinationPVC": "drill-restore"})})
    wait("volsync restore", lambda: synced("replicationdestinations", "drill-restore", "back"), 600)
    expected, restored = digests(FILES), digests(RESTORE)
    need(len(expected) == 12, f"source has {len(expected)} files, not 12")
    wrong = [n for n, d in expected.items() if restored.get(n) != d]
    need(not wrong, f"restore: {len(wrong)} of {len(expected)} files missing or different")
    note("files restore 12 sha256 equal")


def result(verdict, why=""):
    head = f"DRILL={verdict} step={step}" + (f" {why[:200]}" if why else "")
    text = "\n".join([head] + facts).encode()[:600].decode(errors="ignore")
    with open(TERMINATION, "w") as handle:
        handle.write(text)
    print(text, flush=True)


def stopped(*_):
    result("FAIL", "stopped by the deadline")
    os._exit(1)


def main():
    signal.signal(signal.SIGTERM, stopped)
    try:
        run()
    except Exception as error:
        traceback.print_exc()
        result("FAIL", f"{type(error).__name__}: {error}")
        return 1
    result("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
