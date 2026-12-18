#!/usr/bin/env python3
"""cluster-wires pin state file for myPKA (chg-2026-12-15-015, tsk-2026-12-08-103 point 7).

Runs inside the Mini launchd job net.vdhict.opslog-spool-drain (every 15 min, after the ops-log worktree was
fetched to origin/main). READ ONLY: `kubectl get` on GitRepository/Kustomization with the existing kubeconfig,
`git show`/`git blame` on the local vdhinfra origin/main ref. No new credential, no cluster write, no network
write. Output: one JSON file, written atomically (tmp in the same directory + os.replace), mode 0644.

Fields:
  sha, branch      the cluster-wires commit the cluster runs now (Kustomization status.lastAppliedRevision)
  applied_at       GitRepository status.artifact.lastUpdateTime, when Flux fetched that revision (null when the
                   artifact no longer is the applied revision, i.e. a newer pin is fetched but not applied yet)
  accepted_sha     the pin in vdhinfra origin/main (spec.ref.commit of the cluster-wires GitRepository)
  accepted_branch  spec.ref.branch next to that pin
  accepted_at      committer time of the vdhinfra commit that last touched the pin line (git blame)
  accepted_commit  that vdhinfra commit
  in_sync          sha == accepted_sha
  kustomizations_ready  every consuming Kustomization has Ready=True
  checked_at       when this run measured (the file is rewritten every run; older than ~1 day = job broken)

On any error nothing is written (the previous file stays, its checked_at ages) and the exit code is 1. A failing
kubectl puts its last stderr line in the error line. With --alert-after N, N consecutive failed runs raise a pka-alert
on wire `cluster-wires-pin` (pka-alert itself keeps it silent 23:00-07:00, AGR-074); a good run stamps `--ok`.

Local Network Privacy (inc-2026-12-18-002): under launchd macOS blocks the mise kubectl from the on-link API VIP
(EHOSTUNREACH "no route to host", from 2026-12-17T06:32Z; /usr/bin/nc to the same port works). --ssh-host mini-host
runs kubectl through the existing self-SSH alias (sshd children are exempt), as ar024-tailscale-drift.py does. No new
key or token. --context pins the kube context so a test cluster that switches current-context cannot redirect it.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import urllib.parse

GITREPO_PATH = "kubernetes/main/apps/mypka/wires/source/gitrepository.yaml"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def utc(ts: dt.datetime) -> str:
    return ts.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_cluster_wires(url: str) -> bool:
    path = urllib.parse.urlparse(url).path if "://" in url else url.split(":", 1)[-1]
    path = path.strip("/").lower()
    if path.endswith(".git"):
        path = path[:-4]
    return path.rsplit("/", 1)[-1] == "cluster-wires"


SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]


def kubectl_cmd(kubectl: str, ssh_host: str | None = None, context: str | None = None) -> list[str]:
    cmd = [kubectl] + (["--context", context] if context else [])
    if ssh_host:
        return ["/usr/bin/ssh", *SSH_OPTS, ssh_host, shlex.join(cmd)]
    return cmd


def kget(kubectl, kind: str) -> list[dict]:
    base = [kubectl] if isinstance(kubectl, str) else list(kubectl)
    if len(base) > 1 and base[0].endswith("ssh"):  # remote: extend the one shell-quoted command string
        argv = base[:-1] + [base[-1] + " " + shlex.join(["get", kind, "-A", "-o", "json", "--request-timeout=20s"])]
    else:
        argv = base + ["get", kind, "-A", "-o", "json", "--request-timeout=20s"]
    p = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        lines = [l.strip() for l in p.stderr.splitlines() if l.strip() and "mise WARN" not in l]
        raise RuntimeError(f"kubectl get {kind} exit {p.returncode}: {(lines[-1] if lines else 'no stderr')[:300]}")
    return json.loads(p.stdout)["items"]


def split_rev(rev: str) -> tuple[str, str]:
    # Flux v1 revision format: "<branch>@sha1:<sha>" (or "sha1:<sha>" for a commit-only ref)
    m = re.fullmatch(r"(?:(.*)@)?sha1:([0-9a-f]{40})", rev or "")
    if not m:
        raise ValueError(f"unexpected revision format: {rev!r}")
    return (m.group(1) or "").removeprefix("refs/heads/"), m.group(2)


def live(kubectl: str) -> dict:
    grs = [g for g in kget(kubectl, "gitrepositories.source.toolkit.fluxcd.io")
           if is_cluster_wires(g.get("spec", {}).get("url", ""))]
    if len(grs) != 1:
        raise RuntimeError(f"expected exactly 1 cluster-wires GitRepository, found {len(grs)}")
    gr = grs[0]
    ns, name = gr["metadata"]["namespace"], gr["metadata"]["name"]
    kss = [k for k in kget(kubectl, "kustomizations.kustomize.toolkit.fluxcd.io")
           if k["spec"].get("sourceRef", {}).get("kind") == "GitRepository"
           and k["spec"]["sourceRef"].get("name") == name
           and k["spec"]["sourceRef"].get("namespace", k["metadata"]["namespace"]) == ns]
    if not kss:
        raise RuntimeError("no Kustomization consumes the cluster-wires GitRepository")
    applied = {k["status"].get("lastAppliedRevision", "") for k in kss}
    if len(applied) != 1:
        raise RuntimeError(f"consuming Kustomizations disagree on lastAppliedRevision: {sorted(applied)}")
    rev = applied.pop()
    branch, sha = split_rev(rev)
    art = gr.get("status", {}).get("artifact", {})
    applied_at = art.get("lastUpdateTime") if art.get("revision") == rev else None
    ready = all(any(c.get("type") == "Ready" and c.get("status") == "True"
                    for c in k.get("status", {}).get("conditions", [])) for k in kss)
    return {"sha": sha, "branch": branch, "applied_at": applied_at, "kustomizations_ready": ready,
            "kustomizations": sorted(f'{k["metadata"]["namespace"]}/{k["metadata"]["name"]}' for k in kss)}


def git(repo: str, *args: str) -> str:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=60,
                          check=True).stdout


def accepted(repo: str, ref: str) -> dict:
    text = git(repo, "show", f"{ref}:{GITREPO_PATH}")
    code = [l for l in text.splitlines() if not l.lstrip().startswith("#")]
    commits = [m.group(1) for l in code if (m := re.fullmatch(r"\s+commit:\s*\"?([0-9a-f]{40})\"?\s*", l))]
    branches = [m.group(1) for l in code if (m := re.fullmatch(r"\s+branch:\s*\"?([^\"\s#]+)\"?\s*", l))]
    if len(commits) != 1:
        raise RuntimeError(f"expected exactly 1 spec.ref.commit in {GITREPO_PATH} at {ref}, found {len(commits)}")
    pin = commits[0]
    cur_commit = cur_time = None
    for line in git(repo, "blame", "--line-porcelain", ref, "--", GITREPO_PATH).splitlines():
        if re.match(r"^[0-9a-f]{40} \d+ \d+", line):
            cur_commit = line.split()[0]
        elif line.startswith("committer-time "):
            cur_time = int(line.split()[1])
        elif line.startswith("\t") and not line.lstrip().startswith("#") and re.fullmatch(
                r"\s+commit:\s*\"?" + pin + r"\"?\s*", line[1:]):
            return {"accepted_sha": pin, "accepted_branch": branches[0] if len(branches) == 1 else None,
                    "accepted_at": utc(dt.datetime.fromtimestamp(cur_time, dt.timezone.utc)),
                    "accepted_commit": cur_commit}
    raise RuntimeError("pin line not found in git blame output")


def write_atomic(path: str, data: dict) -> None:
    d = os.path.dirname(path)
    os.makedirs(d, mode=0o755, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".cluster-wires-pin.", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2, sort_keys=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        with open(tmp) as f:  # the file must parse before it replaces the old one
            json.load(f)
        os.replace(tmp, path)
    except BaseException:
        os.replace(tmp, tmp + ".failed")  # AGR-121: no unlink; leave it for inspection
        raise


def track_failures(path: str | None, ok: bool, now: dt.datetime, alert_after: int, alert_exe: str,
                   wire: str, err: str = "") -> None:
    """Consecutive-failure counter (own state dir, atomic replace, never unlinked). Alert at >= alert_after."""
    if not path or alert_after <= 0:
        return
    try:
        with open(path) as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    n = 0 if ok else int(st.get("consecutive", 0)) + 1
    st = {"consecutive": n, "first_failure": None if ok else (st.get("first_failure") or utc(now)),
          "last_error": None if ok else err[:300], "updated": utc(now)}
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".fail.", suffix=".tmp", dir=os.path.dirname(path))
    with os.fdopen(fd, "w") as f:
        json.dump(st, f)
        f.write("\n")
    os.replace(tmp, path)
    if not os.access(alert_exe, os.X_OK):
        print(f"cluster-wires-pin: ALERT-ROUTE-MISSING {alert_exe}", file=sys.stderr)
        return
    if ok:
        args = [alert_exe, "--ok", wire]
    elif n >= alert_after:
        args = [alert_exe, wire, f"cluster-wires pin state failing ({n} runs)",
                f"since {st['first_failure']}; previous pin file kept. {err[:200]} "
                f"(~/Library/Logs/opslog-spool-drain.log)"]
    else:
        return
    try:
        subprocess.run(args, timeout=60, check=False)
    except Exception as e:  # noqa: BLE001 - alert route trouble must not mask the run result
        print(f"cluster-wires-pin: alert call failed: {type(e).__name__}", file=sys.stderr)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--kubectl", required=True)
    ap.add_argument("--vdhinfra", required=True, help="a vdhinfra checkout/worktree with a fresh origin/main ref")
    ap.add_argument("--ref", default="refs/remotes/origin/main")
    ap.add_argument("--out", required=True)
    ap.add_argument("--print", action="store_true", help="print the JSON instead of writing it")
    ap.add_argument("--ssh-host", help="run kubectl through this self-SSH alias (Local Network Privacy under launchd)")
    ap.add_argument("--context", help="explicit kube context, e.g. admin@vdhinfra")
    ap.add_argument("--alert-after", type=int, default=0, help="pka-alert after N consecutive failed runs (0 = off)")
    ap.add_argument("--fail-state", default=os.path.expanduser("~/.local/state/cluster-wires-pin-state/failures.json"))
    ap.add_argument("--alert-wire", default="cluster-wires-pin")
    ap.add_argument("--pka-alert", default=os.path.expanduser("~/pka-alert/bin/pka-alert"))
    a = ap.parse_args()
    now = dt.datetime.now(dt.timezone.utc)
    track = (lambda ok, err="": track_failures(a.fail_state, ok, now, a.alert_after, a.pka_alert, a.alert_wire, err)) \
        if not a.print else (lambda ok, err="": None)
    try:
        lv = live(kubectl_cmd(a.kubectl, a.ssh_host, a.context))
        ac = accepted(a.vdhinfra, a.ref)
        if not SHA_RE.match(lv["sha"]) or not SHA_RE.match(ac["accepted_sha"]):
            raise RuntimeError("sha is not 40 hex")
    except Exception as e:  # noqa: BLE001 - one line in the job log, previous file kept
        print(f"cluster-wires-pin: {utc(now)} ERROR {type(e).__name__}: {e} (file not written)", file=sys.stderr)
        track(False, f"{type(e).__name__}: {e}")
        return 1
    data = {
        "schema": 1,
        "repo": "VDHICT/cluster-wires",
        "sha": lv["sha"],
        "branch": lv["branch"],
        "applied_at": lv["applied_at"],
        "accepted_sha": ac["accepted_sha"],
        "accepted_branch": ac["accepted_branch"],
        "accepted_at": ac["accepted_at"],
        "accepted_commit": ac["accepted_commit"],
        "in_sync": lv["sha"] == ac["accepted_sha"],
        "kustomizations": lv["kustomizations"],
        "kustomizations_ready": lv["kustomizations_ready"],
        "checked_at": utc(now),
        "writer": "net.vdhict.opslog-spool-drain / hack/ops/pin-state/cluster-wires-pin-state.py (chg-2026-12-15-015)",
    }
    if a.print:
        print(json.dumps(data, indent=2))
        return 0
    write_atomic(a.out, data)
    track(True)
    print(f"cluster-wires-pin: {utc(now)} wrote sha={data['sha'][:8]} accepted={data['accepted_sha'][:8]} "
          f"in_sync={data['in_sync']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
