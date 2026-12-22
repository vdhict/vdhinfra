#!/usr/bin/env python3
"""The part of proof point 2 that only the Mini can show: writing through the LAN address fails while fenced.

  mini-probe.py run <log>                 on the Mini, start BEFORE the merge; stops by itself after 40 minutes, or
                                          2 minutes after the address stopped answering for good
  mini-probe.py judge <log> <pod.json>    pod.json = `pka-gate-kube get pod -n minio-canary -o json`

`run` writes a small object every half second and keeps one long upload going, to the canary address only (synthetic
data, public canary credentials read from the manifest in this repo). `judge` takes the fence windows from the driver's
termination message and exits 0 only if the Mini wrote before and after each window and never during one.
"""
import json
import os
import pathlib
import re
import sys
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
CANARY = ROOT / "kubernetes/main/apps/minio-canary"
sys.path.insert(0, str(CANARY / "switch/app"))
from s3lib import S3, sha  # noqa: E402

ADDRESS = re.search(r"lbipam.cilium.io/ips: (\S+)", (CANARY / "switch/app/services.yaml").read_text()).group(1)
MIN_HITS = 10


def credentials():
    text = (CANARY / "canary/canary.yaml").read_text()
    return [re.search(rf"^  {name}: (\S+)$", text, re.M).group(1) for name in ("MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD")]


def run(log, host=ADDRESS, port=9000, seconds=2400, pause=0.5, quiet=120):
    user, password = credentials()
    client, end, n, last_ok = S3(host, user, password, port), time.time() + seconds, 0, None
    lock = threading.Lock()
    with open(log, "a", buffering=1) as out:
        def line(**item):
            with lock:
                out.write(json.dumps(item) + "\n")

        def long_upload(number):
            state = {"sent": 0, "status": "running"}
            start = time.time()
            S3(host, user, password, port).slow_put("front", f"slow/mini-{number}", 32 * 1024 * 1024, 0.8, state,
                                                    time.sleep)
            line(kind="long", start=start, end=time.time(), status=state["status"], sent=state["sent"])

        upload = None
        while time.time() < end and not (last_ok and time.time() - last_ok > quiet + 180):
            n += 1
            key, data, start = f"mini/{os.getpid()}-{n:06d}", os.urandom(512), time.time()
            try:
                status = client.put("front", key, data)
            except Exception as error:
                status = f"error:{type(error).__name__}"
            line(kind="put", key=key, sha=sha(data), start=start, end=time.time(), status=status)
            if status == 200:
                last_ok = time.time()
                if upload is None or not upload.is_alive():
                    upload = threading.Thread(target=long_upload, args=(n,), daemon=True)
                    upload.start()
            time.sleep(pause)


def judge(log, pods):
    message = ""
    for pod in json.loads(pathlib.Path(pods).read_text())["items"]:
        for status in pod["status"].get("containerStatuses", []):
            if status["name"] == "driver":
                message = (status["state"].get("terminated") or {}).get("message", "")
    windows = re.findall(r"WINDOW (\S+) begin=(\d+) fenced=(\d+) released=(\d+) opened=(\d+)", message)
    lines = [json.loads(x) for x in pathlib.Path(log).read_text().splitlines()]
    puts, longs = [x for x in lines if x["kind"] == "put"], [x for x in lines if x["kind"] == "long"]
    ok = message.startswith("SWITCH=PASS") and len(windows) == 2
    print("driver", message.split("\n")[0] or "no message", "windows", len(windows))
    for tag, *times in windows:
        begin, fenced, released, opened = map(int, times)
        # The driver rounds to whole seconds: stay one second inside the window.
        during = [p for p in puts if fenced + 1 <= p["start"] <= released - 1]
        through = [p for p in during if p["status"] == 200]
        before = [p for p in puts if begin - 25 <= p["start"] < begin and p["status"] == 200]
        after = [p for p in puts if opened < p["start"] <= opened + 25 and p["status"] == 200]
        cut = [x for x in longs if x["start"] < begin and x["end"] >= begin and str(x["status"]).startswith("error:")]
        kept = [x for x in longs if x["start"] < released and x["end"] >= begin and x["status"] == 200]
        good = (len(during) >= MIN_HITS and not through and len(before) >= MIN_HITS and len(after) >= MIN_HITS
                and len(cut) == 1 and not kept)
        ok = ok and good
        print(f"{tag} {'PASS' if good else 'FAIL'} before={len(before)} fenced-tried={len(during)} "
              f"fenced-acked={len(through)} after={len(after)} long-upload-cut={len(cut)} long-upload-kept={len(kept)}")
    print("MINI=" + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "run":
        run(sys.argv[2])
    elif len(sys.argv) == 4 and sys.argv[1] == "judge":
        sys.exit(judge(sys.argv[2], sys.argv[3]))
    else:
        sys.exit(__doc__)
