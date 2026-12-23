#!/usr/bin/env python3
"""Weekly run of hack/ops/pqc-residual-check.sh on the Mini (tsk-2026-12-23-113), with a signal when it fails.

FAIL, timeout or a missing script: an alert card (same alert-cards endpoint and token as pqc_probe.py) and one silent push.
The first PASS after a FAIL posts `resolved`. Read-only towards the cluster apart from what the check itself does
(`kubectl get` and `kubectl exec` of read commands). Exit 0 PASS, 1 FAIL or a signal that could not be delivered,
3 refused (quiet hours, AGR-074). Stdlib only, Python 3.9, run as `/usr/bin/python3 -I`; pqc_probe.py must sit next to it."""
import argparse, datetime, hashlib, importlib.util, json, os, signal, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("pqc_probe", os.path.join(HERE, "pqc_probe.py"))
probe = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(probe)

LABELS = {"alertname": "PqcResidualRegression", "severity": "warning", "cause": "pqc-residual",
          "cause_scope": "residual-check"}
STATE = "~/.local/state/pqc-residual/weekly.json"


def default_check():
    local = os.path.join(HERE, "pqc-residual-check.sh")  # deployed copy; in the repo it lives in hack/ops
    return local if os.path.exists(local) else os.path.join(HERE, "..", "ops", "pqc-residual-check.sh")


def run_check(check, kubectl, timeout):
    """(exit code, output). A hang kills the whole process group and counts as a failure."""
    env = dict(os.environ, KUBECTL=kubectl)
    p = subprocess.Popen(["/bin/bash", check], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, start_new_session=True)
    try:
        out = p.communicate(timeout=timeout)[0]
        return p.returncode, out.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        out = p.communicate()[0]
        return 124, out.decode("utf-8", "replace") + "\nFAIL check timed out after %ss\n" % timeout


def summary_of(out):
    lines = [l.split(" ", 1)[1] for l in out.splitlines() if " FAIL " in l or " NOT-ACCEPTED" in l]
    lines += [l for l in out.splitlines() if l.startswith("FAIL ")]
    return probe.clean_text("; ".join(lines) or "check ended without a FAIL line, see the log")[:600]


def payload(state, text, now_iso):
    alert = {"status": state, "labels": LABELS,
             "annotations": {"summary": "PQC residual check %s" % ("fails" if state == "firing" else "passes again"),
                             "description": text},
             "startsAt": now_iso, "endsAt": now_iso if state == "resolved" else "0001-01-01T00:00:00Z",
             "generatorURL": "",
             "fingerprint": hashlib.sha256(json.dumps(sorted(LABELS.items())).encode()).hexdigest()[:16]}
    return {"version": "4", "groupKey": "pqc-residual", "status": state, "receiver": "pqc-residual",
            "groupLabels": {"cause": "pqc-residual"},
            "commonLabels": {k: v for k, v in LABELS.items() if k != "cause_scope"},
            "commonAnnotations": {}, "externalURL": "", "alerts": [alert]}


def was_failing(path):
    try:
        with open(path, encoding="utf-8") as f:
            return bool(json.load(f).get("failing"))
    except (OSError, ValueError, AttributeError):
        return False


def save(path, failing):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"failing": failing}, f)


def main(argv=None, now=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", default=default_check())
    ap.add_argument("--kubectl", default=probe.KUBECTL)
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--card-url", default=probe.DEFAULT_CARD_URL)
    ap.add_argument("--token-file", default=probe.DEFAULT_TOKEN_FILE)
    ap.add_argument("--state-file", default=STATE)
    ap.add_argument("--dry-run", action="store_true", help="no card, no push, no state change")
    ap.add_argument("--force", action="store_true", help="run inside quiet hours")
    ap.add_argument("--no-push", action="store_true")
    a = ap.parse_args(argv)
    if probe.quiet_hours(now or datetime.datetime.now()) and not a.force:
        print("pqc-residual: refused, quiet hours")
        return 3
    rc, out = run_check(a.check, a.kubectl, a.timeout)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print("== %s pqc-residual rc=%s" % (stamp, rc))
    print(out.rstrip())
    if a.dry_run:
        return 0 if rc == 0 else 1
    path = os.path.expanduser(a.state_file)
    if rc == 0:
        if was_failing(path):
            ok, why = probe.post_card(payload("resolved", "The weekly residual check passed again.", stamp),
                                      a.card_url, a.token_file)
            print("card resolved post: %s" % why)
            if not ok:
                return 1  # state kept, retried next run
        save(path, False)
        return 0
    save(path, True)
    text = summary_of(out)
    ok, why = probe.post_card(payload("firing", text, stamp), a.card_url, a.token_file)
    print("card firing post: %s" % why)
    if not a.no_push and os.path.exists(probe.PKA_ALERT):
        prc, _ = probe.checked_cmd([probe.PKA_ALERT, "--info", "pqc-residual", "PQC residual check failed",
                                    text[:300]], 30)
        print("push rc=%s" % prc)
    return 1


if __name__ == "__main__":
    sys.exit(main())
