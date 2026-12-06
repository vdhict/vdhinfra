#!/usr/bin/env python3
"""chg-2026-11-03-001 (tsk-2026-11-03-048): publish mypka-runner v4-4ae7497 from the Mini, byte for byte.

The OCI layout Heph assembled (index.json = sha256:7bff7529..., amd64 b6e4f46d + arm64 59e5136d, Argus C1 qa_passed
05-11) is pushed with `crane push <layout> <ref> --index`, so the registry serves exactly that index. Credential route
of chg-2026-11-03-006 (publish-v3.sh's admin basic auth now gets 401): a short-lived admforgejo token minted by the
Forgejo CLI with scope write:package only, held in a 0600 docker auth file in the scratchpad for the one crane call,
deleted by SQL in a finally block and proven dead (401). Nothing secret is printed.
crane is not Apple-signed, so it reaches the forge through Atlas's loopback CONNECT proxy (forge:443 only).

Usage: chg-2026-11-03-001-publish-v4.py <layout-dir> <scratch-dir> <proxy-url> [--readback-only]
The package is private: the readback runs with its own read:package token (run 2 read anonymously after the delete).
Exit 0 only if the tag v4-4ae7497 reads back as the expected index digest with both expected children.
"""
import datetime
import importlib.util
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("fpct", os.path.join(HERE, "forge-push-cli-token.py"))
fpct = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fpct)

CHG = "chg-2026-11-03-001"
REF = "forge.bluejungle.net/vdhict/mypka-runner:v4-4ae7497"
INDEX = "sha256:7bff7529f48875c528e0910c7f95f09f0059aed503b0972dbf841132fad67b58"
CHILDREN = {"amd64": "sha256:b6e4f46de14362252d835feefac40622a593b0a039a88d8d006249f3685fd53d",
            "arm64": "sha256:59e5136d6236518976ff3d302992fd04ccfd3de387248cf7b50405ff11278f47"}
CRANE_DIR = os.path.expanduser("~/.local/share/mise/installs/aqua-google-go-containerregistry")


def crane(env, *args):
    # run 1 (09:35Z) picked .mise.backend.toml: only version directories that hold a crane binary
    exe = [os.path.join(CRANE_DIR, d, "crane") for d in sorted(os.listdir(CRANE_DIR))
           if os.path.isfile(os.path.join(CRANE_DIR, d, "crane"))][0]
    return subprocess.run([exe, *args], env=env, capture_output=True, text=True, timeout=1800)


def main():
    if len(sys.argv) not in (4, 5):
        sys.exit(__doc__)
    layout, scratch, proxy = sys.argv[1:4]
    with open(os.path.join(layout, "index.json"), "rb") as f:
        import hashlib
        local = "sha256:" + hashlib.sha256(f.read()).hexdigest()
    print("layout index.json %s (expected %s)" % (local, INDEX))
    if local != INDEX:
        sys.exit("refusing: layout index is not the Argus-cleared index")
    readback_only = len(sys.argv) > 4 and sys.argv[4] == "--readback-only"
    name = "%s-publish-%s" % (CHG, datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S"))
    authdir = os.path.join(scratch, "regauth-v4")
    os.makedirs(authdir, mode=0o700, exist_ok=True)
    auth = os.path.join(authdir, "config.json")
    env = dict(os.environ, DOCKER_CONFIG=authdir, HTTPS_PROXY=proxy, https_proxy=proxy,
               NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    tok = fpct.kc("exec", "deploy/forgejo", "-c", "forgejo", "--", "forgejo", "admin", "user", "generate-access-token",
                  "--username", fpct.USER, "--token-name", name, "--scopes", "read:package" if readback_only else "write:package", "--raw").strip()
    print("minted %s token %s (%s), value not shown" % (fpct.USER, name, "read:package" if readback_only else "write:package"))
    p = subprocess.CompletedProcess([], 0)
    try:
        import base64
        fd = os.open(auth, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"auths": {"forge.bluejungle.net": {
                "auth": base64.b64encode(("%s:%s" % (fpct.USER, tok)).encode()).decode()}}}, f)
        if not readback_only:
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
    ok = p.returncode == 0 and served == INDEX and kids == CHILDREN
    print("RESULT %s" % ("OK" if ok else "FAIL"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
