#!/usr/bin/env python3
"""tsk-2026-11-19-967 / 12-22-517 / 10-07-005: publish the combined cluster-wires image (amd64), byte for byte.

Same shape as chg-2026-12-20-042-publish-wires-v16.py, but the login is the standing write:package token of
wires-publisher from 1Password (mypka-cluster/forge-wires-publisher-packages, tsk-2026-12-23-107): no temp token,
no exec, no SQL. The token is read into memory, lives in a 0600 docker auth file only around the crane calls,
and is scrubbed from anything printed. Runs on the Mini.

Usage: publish-wires.py <oci-layout-dir> <tag> <expected-index-digest> <previous-index-digest>
"""
import base64, hashlib, json, os, subprocess, sys

REPO = "forge.bluejungle.net/wires-publisher/cluster-wires"
OP = "/opt/homebrew/bin/op"
CRANE_DIR = os.path.expanduser("~/.local/share/mise/installs/aqua-google-go-containerregistry")


def token():
    env = dict(os.environ)
    with open(os.path.expanduser("~/.config/op-sa/mypka-team.token")) as f:
        env["OP_SERVICE_ACCOUNT_TOKEN"] = f.read().strip()
    r = subprocess.run([OP, "read", "--no-newline", "op://mypka-cluster/forge-wires-publisher-packages/credential"],
                       env=env, capture_output=True, text=True, timeout=60)
    if r.returncode or not r.stdout:
        sys.exit("refusing: op read failed (exit %d)" % r.returncode)
    return r.stdout


def main(layout, tag, index, prev):
    with open(os.path.join(layout, "index.json"), "rb") as f:
        raw = f.read()
    local = "sha256:" + hashlib.sha256(raw).hexdigest()
    print("layout index.json %s (expected %s)" % (local, index))
    if local != index:
        sys.exit("refusing: layout is not the tested image")
    kids = {m["platform"]["architecture"]: m["digest"] for m in json.loads(raw)["manifests"]}
    exe = [p for p in (os.path.join(CRANE_DIR, d, "crane") for d in sorted(os.listdir(CRANE_DIR))) if os.path.exists(p)][-1]
    ref = REPO + ":" + tag
    authdir = os.path.join(os.path.dirname(os.path.abspath(layout)), "regauth")
    os.makedirs(authdir, mode=0o700, exist_ok=True)
    auth = os.path.join(authdir, "config.json")
    secret = token()
    basic = base64.b64encode(("wires-publisher:" + secret).encode()).decode()
    env = dict(os.environ, DOCKER_CONFIG=authdir)

    def crane(*args):
        p = subprocess.run([exe, *args], env=env, capture_output=True, text=True)
        p.stdout, p.stderr = (s.replace(secret, "***").replace(basic, "***") for s in (p.stdout, p.stderr))
        return p

    try:
        fd = os.open(auth, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"auths": {"forge.bluejungle.net": {"auth": basic}}}, f)
        before = crane("digest", ref)
        print("tag before: exit %d %s" % (before.returncode, before.stdout.strip() or "absent"))
        if before.returncode and "MANIFEST_UNKNOWN" not in before.stderr and "NAME_UNKNOWN" not in before.stderr:
            sys.exit("refusing: tag lookup failed for another reason than absent")
        if not before.returncode and before.stdout.strip() != index:
            sys.exit("refusing: tag exists with another digest")
        p = crane("push", layout, ref, "--index")
        print("crane push exit %d" % p.returncode)
        for line in (p.stdout + p.stderr).splitlines()[-4:]:
            print("  " + line)
        got = crane("digest", ref).stdout.strip()
        manifest = crane("manifest", ref).stdout
        old = crane("digest", REPO + "@" + prev).stdout.strip()
    finally:
        with open(auth, "w") as f:
            f.write('{"auths":{}}\n')
        print("auth file reset")
    served = {m["platform"]["architecture"]: m["digest"] for m in json.loads(manifest or '{"manifests":[]}')["manifests"]}
    print("readback %s -> %s (expected %s)" % (ref, got, index))
    print("children %s" % json.dumps(served, sort_keys=True))
    print("rollback index still served: %s" % (old or "NO"))
    ok = p.returncode == 0 and got == index and served == kids and old == prev
    print("RESULT %s" % ("OK" if ok else "FAIL"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    main(*sys.argv[1:])
