#!/usr/bin/env python3
"""chg-2026-10-21-011 (tsk-2026-10-21-009, wq-099): publish mypka-runner v6-1fecd0b (amd64) from the Mini, byte for byte.

Same route as chg-2026-11-03-001-publish-v4.py (v4-4ae7497 / 7bff7529) and the 23-11 v5-bb52d9d publish:
`crane push <layout> <ref> --index` of the OCI layout built on vdhwslin01 (cluster-wires 1fecd0b = Mack's cf148e4 +
the Argus C1 base pin node:22.23.5-trixie-slim@f0960f8d), so the registry serves exactly that index. Credential: a
short-lived admforgejo token minted by the Forgejo CLI, scope write:package only, in a 0600 docker auth file in the
scratchpad for the one crane call, deleted by SQL in a finally block and proven dead (401). Nothing secret is printed.
publish.sh's check is kept: the served digest must equal the mypka-runner digest that deploy/kustomization.yaml pins
in the cluster-wires commit given as <pin-kustomization> (a file path), else MISMATCH and exit 1.
crane reaches the forge directly from the Mini since 2026-12-07 (measured: UNAUTHORIZED from the registry, not an
NECP drop); pass a proxy URL as 4th argument only if that changes.

Usage: chg-2026-10-21-011-publish-runner-v6.py <layout-dir> <scratch-dir> <pin-kustomization> [<proxy-url>|direct]
Exit 0 only if tag v6-1fecd0b reads back as the expected index with the one expected amd64 child and equals the pin.
"""
import base64
import datetime
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("fpct", os.path.join(HERE, "forge-push-cli-token.py"))
fpct = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fpct)

CHG = "chg-2026-10-21-011"
REF = "forge.bluejungle.net/vdhict/mypka-runner:v6-1fecd0b"
INDEX = "sha256:63a167d13bfde55629b9b7743f9bb2846629a790f43fd49dfff1dfae68d2f637"
CHILDREN = {"amd64": "sha256:9a48df0222a97a9bc5c85b736aa999c6551988404a4d2b64d490f3003aa3b8c8"}
CRANE_DIR = os.path.expanduser("~/.local/share/mise/installs/aqua-google-go-containerregistry")


def crane(env, *args):
    exe = [os.path.join(CRANE_DIR, d, "crane") for d in sorted(os.listdir(CRANE_DIR))
           if os.path.isfile(os.path.join(CRANE_DIR, d, "crane"))][0]
    return subprocess.run([exe, *args], env=env, capture_output=True, text=True, timeout=1800)


def pinned(path):
    # publish.sh: the digest line right after the vdhict/mypka-runner name line
    lines = open(path).read().splitlines()
    for i, line in enumerate(lines):
        if "vdhict/mypka-runner" in line and i + 1 < len(lines):
            m = re.search(r"digest:\s*(sha256:[0-9a-f]{64})", lines[i + 1])
            if m:
                return m.group(1)
    return None


def main():
    if len(sys.argv) not in (4, 5):
        sys.exit(__doc__)
    layout, scratch, kust = sys.argv[1:4]
    proxy = sys.argv[4] if len(sys.argv) == 5 and sys.argv[4] != "direct" else None
    with open(os.path.join(layout, "index.json"), "rb") as f:
        local = "sha256:" + hashlib.sha256(f.read()).hexdigest()
    print("layout index.json %s (expected %s)" % (local, INDEX))
    if local != INDEX:
        sys.exit("refusing: layout index is not the canaried index")
    want = pinned(kust)
    print("pin in %s: %s" % (os.path.basename(kust), want))
    if want != INDEX:
        sys.exit("refusing: deploy/kustomization.yaml does not pin %s (publish.sh rule)" % INDEX)
    name = "%s-publish-%s" % (CHG, datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S"))
    authdir = os.path.join(scratch, "regauth-v6")
    os.makedirs(authdir, mode=0o700, exist_ok=True)
    auth = os.path.join(authdir, "config.json")
    env = dict(os.environ, DOCKER_CONFIG=authdir)
    if proxy:
        env.update(HTTPS_PROXY=proxy, https_proxy=proxy, NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    tok = fpct.kc("exec", "deploy/forgejo", "-c", "forgejo", "--", "forgejo", "admin", "user", "generate-access-token",
                  "--username", fpct.USER, "--token-name", name, "--scopes", "write:package", "--raw").strip()
    print("minted %s token %s (write:package), value not shown" % (fpct.USER, name))
    p = subprocess.CompletedProcess([], 1)
    rd = rm = subprocess.CompletedProcess([], 1, "", "")
    try:
        fd = os.open(auth, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"auths": {"forge.bluejungle.net": {
                "auth": base64.b64encode(("%s:%s" % (fpct.USER, tok)).encode()).decode()}}}, f)
        p = crane(env, "push", layout, REF, "--index")
        print("crane push exit %d" % p.returncode)
        for line in (p.stdout + p.stderr).splitlines()[-5:]:
            print("  " + line)
        rd = crane(env, "digest", REF)
        rm = crane(env, "manifest", REF)
    finally:
        with open(auth, "w") as f:
            f.write('{"auths":{}}\n')
        fpct.sql("DELETE FROM access_token WHERE name=%s" % fpct.lit(name), write=True)
        print("auth file reset; token rows left: %s" % fpct.sql(
            "SELECT count(*) FROM access_token WHERE name=%s" % fpct.lit(name)))
        print("token after delete: GET /api/v1/user -> HTTP %s" % fpct.fpst.token_status(tok))
        tok = None
    served = rd.stdout.strip()
    kids = {}
    try:
        kids = {m["platform"]["architecture"]: m["digest"] for m in json.loads(rm.stdout)["manifests"]}
    except Exception as e:  # noqa: BLE001
        print("manifest read failed: %s" % e)
    print("readback %s -> %s (expected %s)" % (REF, served, INDEX))
    print("children %s (expected %s)" % (json.dumps(kids, sort_keys=True), json.dumps(CHILDREN, sort_keys=True)))
    if served == want:
        print("OK %s@%s (matches deploy/kustomization.yaml)" % (REF, served))
    else:
        print("MISMATCH: forge has %s, deploy/kustomization.yaml pins %s" % (served, want))
    ok = p.returncode == 0 and served == INDEX == want and kids == CHILDREN
    print("RESULT %s" % ("OK" if ok else "FAIL"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
