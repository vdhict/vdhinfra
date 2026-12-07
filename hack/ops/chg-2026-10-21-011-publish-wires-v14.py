#!/usr/bin/env python3
"""chg-2026-10-21-011 (tsk-2026-10-21-009, wq-371): publish cluster-wires v14-b943629 (amd64) from the Mini, byte for byte.

Same shape as chg-2026-10-21-011-publish-runner-v6.py: `crane push <layout> <ref> --index` of the OCI layout built on
vdhwslin01 (cluster-wires b943629 = cf4806b + ortho db8ae27 pin), so the registry serves exactly that index.
Owner wires-publisher (route A identity since v8): the token is minted by the Forgejo CLI FOR wires-publisher
(hack/ops/lib/forge_admin_token.temp_token), scope write:package (publish) or read:package (baseline), lives in a
0600 docker auth file in the scratch dir for the crane calls only, is deleted by SQL in a finally block and proven
dead (401). Nothing secret is printed.
publish.sh's rule is kept: the served digest must equal the cluster-wires digest that deploy/kustomization.yaml pins
in the cluster-wires commit given as <pin-kustomization>, else MISMATCH and exit 1.

Usage:
  chg-2026-10-21-011-publish-wires-v14.py baseline <out-dir> <scratch-dir>
      pull the live v13 index 3bf1cee4's amd64 child as an OCI layout (trivy baseline)
  chg-2026-10-21-011-publish-wires-v14.py publish <layout-dir> <scratch-dir> <pin-kustomization>
Exit 0 only if tag v14-b943629 reads back as the expected index with the one expected amd64 child and equals the pin.
"""
import base64
import hashlib
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
import forge_admin_token as fat  # noqa: E402

CHG = "chg-2026-10-21-011"
OWNER = "wires-publisher"
REPO = "forge.bluejungle.net/wires-publisher/cluster-wires"
REF = REPO + ":v14-b943629"
INDEX = "sha256:7319f00ccf614cd7bf55690367c014f369449a4c536807f7fdfac61b12866610"
CHILDREN = {"amd64": "sha256:a4a577e489f716f319b0a4d889d24de5f2749e8e22d4deb78e801f68cd74bea4"}
PREV = REPO + "@sha256:3bf1cee4e58b20df42c3da935ad3deea9e11518af3ad201fa389c92d452e280f"
CRANE_DIR = os.path.expanduser("~/.local/share/mise/installs/aqua-google-go-containerregistry")


def crane(env, *args):
    exe = [os.path.join(CRANE_DIR, d, "crane") for d in sorted(os.listdir(CRANE_DIR))
           if os.path.exists(os.path.join(CRANE_DIR, d, "crane"))][-1]
    return subprocess.run([exe, *args], env=env, capture_output=True, text=True)


def pinned(kust):
    lines = open(kust).read().splitlines()
    for i, l in enumerate(lines):
        if l.strip() == "- name: forge.bluejungle.net/vdhict/cluster-wires":
            for m in lines[i + 1:]:
                if m.startswith("- "):
                    break
                if m.strip().startswith("digest:"):
                    return m.split(":", 1)[1].strip()
    return None


def with_auth(scratch, scopes, purpose, fn):
    authdir = os.path.join(scratch, "regauth-wires-v14")
    os.makedirs(authdir, mode=0o700, exist_ok=True)
    auth = os.path.join(authdir, "config.json")
    env = dict(os.environ, DOCKER_CONFIG=authdir)
    with fat.temp_token("%s-%s" % (CHG, purpose), scopes, username=OWNER, log=print) as tok:
        try:
            fd = os.open(auth, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"auths": {"forge.bluejungle.net": {
                    "auth": base64.b64encode(("%s:%s" % (OWNER, tok)).encode()).decode()}}}, f)
            return fn(env)
        finally:
            with open(auth, "w") as f:
                f.write('{"auths":{}}\n')
            print("auth file reset")


def baseline(out, scratch):
    def run(env):
        m = crane(env, "manifest", PREV)
        kids = {k["platform"]["architecture"]: k["digest"] for k in json.loads(m.stdout)["manifests"]} if m.returncode == 0 else {}
        print("v13 index children %s" % json.dumps(kids, sort_keys=True))
        if "amd64" not in kids:
            return 1
        p = crane(env, "pull", "--format", "oci", "%s@%s" % (REPO, kids["amd64"]), out)
        print("crane pull amd64 exit %d" % p.returncode)
        return p.returncode
    sys.exit(with_auth(scratch, "read:package", "baseline", run))


def publish(layout, scratch, kust):
    # Flattened layout (as the runner v6 publish): index.json IS the single-arch index, so `crane push --index` tags
    # exactly that index. podman's wrapped layout (outer index -> index) gets MANIFEST_INVALID from Forgejo (measured
    # 2026-12-07 17:55Z, nested index on the tag PUT).
    with open(os.path.join(layout, "index.json"), "rb") as f:
        local = "sha256:" + hashlib.sha256(f.read()).hexdigest()
    print("layout index.json %s (expected %s)" % (local, INDEX))
    if local != INDEX:
        sys.exit("refusing: layout index is not the canaried index")
    want = pinned(kust)
    print("pin in %s: %s" % (os.path.basename(kust), want))
    if want != INDEX:
        sys.exit("refusing: deploy/kustomization.yaml does not pin %s (publish.sh rule)" % INDEX)
    res = {}

    def run(env):
        before = crane(env, "digest", REF)
        print("tag before: exit %d %s" % (before.returncode, before.stdout.strip() or "absent"))
        if before.returncode == 0 and before.stdout.strip() != INDEX:
            print("refusing: tag exists with another digest")
            return 1
        p = crane(env, "push", layout, REF, "--index")
        print("crane push exit %d" % p.returncode)
        for line in (p.stdout + p.stderr).splitlines()[-4:]:
            print("  " + line)
        res["push"] = p.returncode
        res["digest"] = crane(env, "digest", REF).stdout.strip()
        res["manifest"] = crane(env, "manifest", REF).stdout
        res["prev"] = crane(env, "digest", PREV).stdout.strip()
        return 0

    if with_auth(scratch, "write:package", "publish", run):
        sys.exit(1)
    kids = {}
    try:
        kids = {m["platform"]["architecture"]: m["digest"] for m in json.loads(res["manifest"])["manifests"]}
    except Exception as e:  # noqa: BLE001
        print("manifest read failed: %s" % e)
    print("readback %s -> %s (expected %s)" % (REF, res.get("digest"), INDEX))
    print("children %s (expected %s)" % (json.dumps(kids, sort_keys=True), json.dumps(CHILDREN, sort_keys=True)))
    print("rollback index still served: %s" % (res.get("prev") or "NO"))
    ok = res.get("push") == 0 and res.get("digest") == INDEX == want and kids == CHILDREN and res.get("prev", "").endswith("3bf1cee4e58b20df42c3da935ad3deea9e11518af3ad201fa389c92d452e280f")
    print("RESULT %s" % ("OK" if ok else "FAIL"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "baseline":
        baseline(sys.argv[2], sys.argv[3])
    elif len(sys.argv) == 5 and sys.argv[1] == "publish":
        publish(sys.argv[2], sys.argv[3], sys.argv[4])
    else:
        sys.exit(__doc__)
