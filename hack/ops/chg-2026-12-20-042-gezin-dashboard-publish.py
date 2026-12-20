#!/usr/bin/env python3
"""Publish the gezin-dashboard image (forge VDHICT/gezin-dashboard main, tag = short commit) to the forge registry, byte for byte.

Same shape as chg-2026-10-21-011-publish-wires-v14.py: `crane push <oci layout> <ref>` of the image built on vdhnblin01
(podman, linux/amd64, `podman save --format oci-dir`), owner wires-publisher, token minted by the Forgejo CLI
(hack/ops/lib/forge_admin_token.temp_token, scope write:package), 0600 docker auth file in the scratch dir, reset in a
finally block, token row deleted by SQL and proven dead. Nothing secret is printed (tsk-2026-10-23-010, tsk-2026-11-06-105).

Usage: chg-2026-12-20-042-gezin-dashboard-publish.py <layout-dir> <scratch-dir> <expected-manifest-digest> <tag>
Exit 0 only if the tag reads back as exactly that digest.
"""
import base64
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
import forge_admin_token as fat  # noqa: E402

CHG = "chg-2026-12-20-042"
OWNER = "wires-publisher"
REPO = "forge.bluejungle.net/wires-publisher/gezin-dashboard"
TAG = sys.argv[4] if len(sys.argv) == 5 else sys.exit(__doc__)
CRANE_DIR = os.path.expanduser("~/.local/share/mise/installs/aqua-google-go-containerregistry")


def crane(env, *args):
    exe = [os.path.join(CRANE_DIR, d, "crane") for d in sorted(os.listdir(CRANE_DIR))
           if os.path.exists(os.path.join(CRANE_DIR, d, "crane"))][-1]
    return subprocess.run([exe, *args], env=env, capture_output=True, text=True)


def main(layout, scratch, want):
    with open(os.path.join(layout, "index.json")) as f:
        local = json.load(f)["manifests"][0]["digest"]
    print("layout manifest %s (expected %s)" % (local, want))
    if local != want:
        sys.exit("refusing: layout is not the expected image")
    authdir = os.path.join(scratch, "regauth-gezin-dashboard")
    os.makedirs(authdir, mode=0o700, exist_ok=True)
    auth = os.path.join(authdir, "config.json")
    env = dict(os.environ, DOCKER_CONFIG=authdir)
    ref = "%s:%s" % (REPO, TAG)
    res = {}
    with fat.temp_token(CHG, "write:package", username=OWNER, log=print) as tok:
        try:
            fd = os.open(auth, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"auths": {"forge.bluejungle.net": {
                    "auth": base64.b64encode(("%s:%s" % (OWNER, tok)).encode()).decode()}}}, f)
            before = crane(env, "digest", ref)
            print("tag before: exit %d %s" % (before.returncode, before.stdout.strip() or "absent"))
            if before.returncode == 0 and before.stdout.strip() != want:
                sys.exit("refusing: tag exists with another digest")
            if before.returncode != 0 and "MANIFEST_UNKNOWN" not in before.stderr and "NAME_UNKNOWN" not in before.stderr:
                sys.exit("refusing: tag lookup failed for another reason than absent (Codex review)")
            p = crane(env, "push", layout, ref)
            print("crane push exit %d" % p.returncode)
            res["digest"] = crane(env, "digest", ref).stdout.strip()
        finally:
            with open(auth, "w") as f:
                f.write('{"auths":{}}\n')
            print("auth file reset")
    print("readback %s -> %s" % (ref, res.get("digest")))
    ok = res.get("digest") == want
    print("RESULT %s" % ("OK" if ok else "FAIL"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    main(*sys.argv[1:4])
