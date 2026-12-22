"""Gate point 7: does the alarm on the standby mirror fire when the mirror stalls, and only then?

Runs the mirror through fixed phases and checks at each step, on the two servers, that the mirror really did what the
phase says. It cannot see Prometheus (no network), so MIRROR=PASS says nothing about the alarm: the times it prints are
what hack/minio-silo/alarm-judge.py holds next to the alert history.
"""
import json
import os
import pathlib
import time

import marker

CTL = pathlib.Path(os.environ["CTL"])
VICTIM, WITNESS = os.environ["BUCKETS"].split()
SCALE = float(os.environ.get("SCALE", "1"))  # below 1 only for the offline test
RESULT = os.environ.get("RESULT", "/dev/termination-log")
SOURCE, DESTINATION = marker.servers()
times, written = {}, {VICTIM: [], WITNESS: []}


def check(ok, text):
    if not ok:
        raise RuntimeError(text)


def until(seconds, text, test):
    end = time.time() + seconds
    while True:
        try:
            if test():
                return
        except OSError:
            pass
        check(time.time() < end, f"timeout: {text}")
        time.sleep(1)


def mirror(bucket, want):
    (CTL / f"{bucket}.want").write_text(want)
    until(20, f"mirror {bucket} to {want}", lambda: state(bucket) == want)


def state(bucket):
    path = CTL / f"{bucket}.is"
    return path.read_text().strip() if path.exists() else "none"


def write(bucket):
    path = f"/{bucket}/wal/{len(written[bucket]):05d}"
    body = os.urandom(4096)
    status, _ = SOURCE.request("PUT", path, body)
    check(status == 200, f"write {path}: http {status}")
    written[bucket].append((path, body))


def arrived(items):
    n = 0
    for path, body in items:
        status, got = DESTINATION.request("GET", path)
        check(status in (200, 404), f"read {path}: http {status}")
        n += status == 200 and got == body
    return n


def hold(name, seconds, victim, witness="run"):
    """Stay in a phase, writing to both buckets; the mirrors must stay in the given state all the time."""
    times[name] = [int(time.time())]
    end = time.time() + seconds * SCALE
    while time.time() < end:
        for bucket, want in ((VICTIM, victim), (WITNESS, witness)):
            write(bucket)
            check(state(bucket) == want, f"{name}: mirror {bucket} is {state(bucket)}, not {want}")
        time.sleep(15 * SCALE)
    times[name].append(int(time.time()))


def all_there(bucket):
    until(120, f"{bucket}: every written object at the destination",
          lambda: arrived(written[bucket]) == len(written[bucket]))


def outage(name, how, seconds):
    """Mirror of VICTIM down or stalled: nothing of it may arrive, WITNESS goes on. Then restart, everything arrives."""
    first = len(written[VICTIM])
    mirror(VICTIM, how)
    hold(name, seconds, how)
    missed = written[VICTIM][first:]
    check(missed and arrived(missed) == 0, f"{name}: {arrived(missed)} of {len(missed)} objects arrived, 0 expected")
    all_there(WITNESS)
    mirror(VICTIM, "run")
    all_there(VICTIM)
    return len(missed)


def main():
    for server in (SOURCE, DESTINATION):
        until(120, "server up", lambda: server.request("GET", "/")[0] == 200)
        for bucket in written:
            status, _ = server.request("PUT", f"/{bucket}")
            check(status == 200, f"make bucket {bucket}: http {status}")
    for bucket in written:
        mirror(bucket, "run")
    hold("healthy", 600, "run")          # longer than both alarm delays: quiet must mean something
    for bucket in written:
        all_there(bucket)
    missed = {"restart": outage("restart", "down", 60)}   # shorter than the alarm delay: stays quiet
    hold("after_restart", 180, "run")
    missed["stall"] = outage("stall", "stall", 540)
    hold("after_stall", 240, "run")
    mute = pathlib.Path(os.environ["MUTE_FILE"])
    mute.touch()
    hold("no_metric", 480, "run")
    mute.unlink()
    hold("end", 240, "run")
    for bucket in written:
        all_there(bucket)
    return missed


if __name__ == "__main__":
    try:
        missed = main()
        line = (f"MIRROR=PASS missed_then_copied={json.dumps(missed)} "
                f"objects={sum(map(len, written.values()))} lost=0")
        code = 0
    except Exception as error:
        line, code = f"MIRROR=FAIL {type(error).__name__}: {str(error)[:200]}", 1
    text = f"{line}\ntimes={json.dumps(times, separators=(',', ':'))}\n"
    print(text, flush=True)
    pathlib.Path(RESULT).write_text(text)
    raise SystemExit(code)
