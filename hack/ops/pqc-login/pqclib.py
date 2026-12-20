"""Shared helpers for the PQC login-bundle scripts (tsk-2026-12-20-113). Python 3.9 compatible (Mini).

Rules the helpers enforce:
- No secret value is ever printed or put in argv. Values live in Python memory, or in mode-600 files under STATE.
- sops edits go through decrypt -> dict -> encrypt with --filename-override, so the creation rules (PQ-only
  recipients) apply and the file keeps its path.
- Cluster changes go through git on origin/main (Flux applies), never kubectl apply of a secret.
"""
import base64
import json
import os
import shutil
import subprocess
import sys
import time

import yaml

HOME = os.path.expanduser("~")
REPO = os.environ.get("PQ_REPO", HOME + "/Code/homelab-migration/vdhinfra-login-bundle")
CFG = os.environ.get("CFG", HOME + "/Code/homelab-migration/config")
STATE = os.environ.get("PQ_STATE", HOME + "/pqc-a/login-state")
os.makedirs(STATE, mode=0o700, exist_ok=True)
os.chmod(STATE, 0o700)
os.environ["SOPS_AGE_KEY_FILE"] = CFG + "/age.key"  # both identities (mise may point at another file)
os.umask(0o077)


def log(msg):
    print(time.strftime("%H:%M:%S", time.gmtime()) + "Z " + msg, flush=True)


def sh(cmd, inp=None, check=True, cwd=None, env=None, timeout=300):
    """Run a command; stdout/stderr are returned, never echoed."""
    p = subprocess.run(cmd, input=inp, capture_output=True, text=True, cwd=cwd, env=env, timeout=timeout)
    if check and p.returncode != 0:
        # stderr of kubectl/sops/git holds no secret values, but keep it short anyway
        raise RuntimeError("%s failed rc=%d: %s" % (cmd[0], p.returncode, p.stderr.strip()[:300]))
    return p


def kubectl(*args, **kw):
    return sh(["kubectl"] + list(args), **kw)


def kget(ns, kind, name):
    return json.loads(kubectl("-n", ns, "get", kind, name, "-o", "json").stdout)


def secret_value(ns, name, key):
    """Return a Secret value (str) or None. Never print the result."""
    p = kubectl("-n", ns, "get", "secret", name, "-o", "json", check=False)
    if p.returncode != 0:
        return None
    d = json.loads(p.stdout).get("data", {})
    return base64.b64decode(d[key]).decode() if key in d else None


def secret_hash(ns, name, key):
    import hashlib
    v = secret_value(ns, name, key)
    return None if v is None else hashlib.sha256(v.encode()).hexdigest()[:10]


# ---- sops -------------------------------------------------------------------------------------------------------
def sops_load(path):
    return json.loads(sh(["sops", "-d", "--output-type", "json", path]).stdout)


def sops_write(path, obj):
    """Encrypt obj to the recipients of the creation rule that matches `path` (relative to cwd = repo root)."""
    tmp = os.path.join(STATE, ".sopsedit.%d.yaml" % os.getpid())
    with open(tmp, "w") as f:
        yaml.safe_dump(obj, f, sort_keys=False, default_flow_style=False)
    os.chmod(tmp, 0o600)
    try:
        rel = path
        out = sh(["sops", "-e", "--filename-override", rel, "--input-type", "yaml", "--output-type", "yaml", tmp],
                 cwd=os.getcwd()).stdout
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    with open(path + ".new", "w") as f:
        f.write(out)
    os.replace(path + ".new", path)


def sops_set_string(path, updates):
    """updates: {stringData key: value}. Returns the list of keys changed."""
    d = sops_load(path)
    sd = d.get("stringData")
    if sd is None:
        raise RuntimeError("%s has no stringData" % path)
    for k, v in updates.items():
        sd[k] = v
    sops_write(path, d)
    chk = sops_load(path)["stringData"]
    for k, v in updates.items():
        assert chk[k] == v, "readback mismatch for key " + k
    return sorted(updates)


# ---- git / flux ---------------------------------------------------------------------------------------------------
def new_wt(name):
    """Detached worktree of origin/main under STATE (a clean base for a secret swap commit)."""
    sh(["git", "-C", REPO, "fetch", "-q", "origin"])
    wt = os.path.join(STATE, "wt-" + name)
    if os.path.isdir(wt):
        sh(["git", "-C", REPO, "worktree", "remove", "--force", wt], check=False)
        shutil.rmtree(wt, ignore_errors=True)
    sh(["git", "-C", REPO, "worktree", "add", "-q", "--detach", wt, "origin/main"])
    return wt


def drop_wt(wt):
    sh(["git", "-C", REPO, "worktree", "remove", "--force", wt], check=False)


def gh_push(wt, *push_args):
    """git push through hack/ops/gh-app-push.sh (short-lived GitHub App token in memory, never printed).
    The wrapper always exits 0 and prints 'git exit N' as its last line, so the real result is read from there.
    Returns (ok, last output line)."""
    ghpush = os.path.join(REPO, "hack/ops/gh-app-push.sh")
    p = sh(["bash", ghpush, wt, "push"] + list(push_args), cwd=wt, check=False)
    lines = [l for l in p.stdout.strip().splitlines() if l.strip()]
    last = lines[-1] if lines else ""
    return p.returncode == 0 and last.strip() == "git exit 0", (" | ".join(lines[-3:-1]))[-200:]


def commit_push(wt, files, message):
    """Commit `files` in worktree wt on top of origin/main and push to main through hack/ops/gh-app-push.sh
    (short-lived GitHub App token, never printed). Hooks run (no --no-verify)."""
    sh(["git", "add"] + files, cwd=wt)
    sh(["git", "commit", "-q", "-m", message], cwd=wt)
    for attempt in range(3):
        sh(["git", "fetch", "-q", "origin"], cwd=wt)
        sh(["git", "rebase", "origin/main"], cwd=wt)
        ok, why = gh_push(wt, "origin", "HEAD:main")
        if ok:
            return sh(["git", "rev-parse", "--short", "HEAD"], cwd=wt).stdout.strip()
        log("push attempt %d failed: %s" % (attempt + 1, why))
        time.sleep(5)
    raise RuntimeError("push to main failed after 3 attempts")


def ks_for_path(fragment):
    """Names (ns/name) of Flux Kustomizations whose spec.path contains `fragment`."""
    items = json.loads(kubectl("get", "kustomization", "-A", "-o", "json").stdout)["items"]
    return [i["metadata"]["namespace"] + "/" + i["metadata"]["name"] for i in items
            if fragment in i["spec"].get("path", "")]


def flux_sync(ks_names, sha=None, wait=300):
    sh(["flux", "reconcile", "source", "git", "flux-system", "-n", "flux-system"], check=False)
    for n in ks_names:
        ns, name = n.split("/")
        sh(["flux", "reconcile", "kustomization", name, "-n", ns, "--with-source"], check=False, timeout=wait)
    return flux_not_ready()


def flux_not_ready():
    items = json.loads(kubectl("get", "kustomization", "-A", "-o", "json").stdout)["items"]
    bad = [i["metadata"]["name"] for i in items
           if not any(c["type"] == "Ready" and c["status"] == "True" for c in i["status"].get("conditions", []))]
    return bad


def wait_for(pred, seconds, every=10):
    end = time.time() + seconds
    while time.time() < end:
        if pred():
            return True
        time.sleep(every)
    return pred()


def evidence(name, lines):
    """Write-once evidence file (counts only) and return its path."""
    p = os.path.join(STATE, "evidence-%s-%s.txt" % (name, time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())))
    with open(p, "x") as f:
        f.write("\n".join(lines) + "\n")
    return p
