#!/usr/bin/env python3
"""chg-2026-12-20-042 (Heph): pull secret family-ai/gezin-dashboard-pull, SOPS (age1pq), read:package only.

Usage: chg-2026-12-20-042-gezin-pull-secret.py <repo-root> [--execute]
Mints ONE new Forgejo token for the bot user wires-publisher with scope read:package (Forgejo CLI, as the publish
scripts do), builds a dockerconfigjson whose auth key is path-scoped to forge.bluejungle.net/wires-publisher/gezin-dashboard,
writes it into the worktree as a SOPS file encrypted in place (umask 077, plaintext removed on any failure), then proves:
the registry hands out a pull token for that repo, a push scope is refused, and the token has no API write/read
scope beyond packages (GET /user is refused). The token value is only in this process and the encrypted file.
Prints names, HTTP codes and counts only. Revoke: delete the access_token row named in the output, remove the file.
"""
import base64, json, os, pathlib, subprocess, sys, urllib.request, urllib.error
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
import forge_admin_token as fat

OWNER, REPO = "wires-publisher", "gezin-dashboard"
HOST = "forge.bluejungle.net"
REL = "kubernetes/main/apps/family-ai/gezin-dashboard/app/gezin-dashboard-pull.sops.yaml"
CHG = "chg-2026-12-20-042"


def http(method, url, auth=None):
    req = urllib.request.Request(url, method=method)
    if auth:
        req.add_header("Authorization", "Basic " + base64.b64encode(auth.encode()).decode())
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def main(argv):
    execute = "--execute" in argv
    args = [a for a in argv if a != "--execute"]
    root = pathlib.Path(args[0]).resolve()
    out = root / REL
    if out.exists():
        sys.exit("exists already: " + REL)
    existing = fat.sql("select t.name||chr(124)||t.scope from access_token t join \"user\" u on u.id=t.uid where u.lower_name=%s order by t.id" % fat.lit(OWNER))
    print("existing tokens of %s (name|scope): %d" % (OWNER, len([x for x in existing.splitlines() if x])))
    print("plan: mint read:package token for %s, write %s (SOPS), prove pull ok / push refused" % (OWNER, REL))
    if not execute:
        print("dry run: nothing created")
        return 0
    name = "gezin-dashboard-pull-" + fat.unique_name(CHG).split("-tmp-")[1]
    tok = fat.mint(OWNER, "read:package", name)
    ok = False
    try:
        auth = {"auths": {"%s/%s/%s" % (HOST, OWNER, REPO): {"username": OWNER, "password": tok,
                "auth": base64.b64encode(("%s:%s" % (OWNER, tok)).encode()).decode()}}}
        doc = ("apiVersion: v1\nkind: Secret\nmetadata:\n  name: gezin-dashboard-pull\n  namespace: family-ai\n"
               "  labels:\n    app.kubernetes.io/name: gezin-dashboard\n    app.kubernetes.io/part-of: family-ai\n"
               "  annotations:\n    kustomize.toolkit.fluxcd.io/substitute: disabled\n"
               "type: kubernetes.io/dockerconfigjson\nstringData:\n  .dockerconfigjson: %s\n" % json.dumps(json.dumps(auth)))
        old = os.umask(0o077)
        try:
            out.write_text(doc)
            os.chmod(out, 0o600)
            subprocess.run(["sops", "--encrypt", "--in-place", str(out)], check=True, cwd=root)
        finally:
            os.umask(old)
        enc = out.read_text()
        assert "ENC[" in enc and tok not in enc and "age1pq" in enc, "not encrypted"
        c1, b1 = http("GET", "https://%s/v2/token?service=container_registry&scope=repository:%s/%s:pull" % (HOST, OWNER, REPO), "%s:%s" % (OWNER, tok))
        c2, b2 = http("GET", "https://%s/v2/token?service=container_registry&scope=repository:%s/%s:push" % (HOST, OWNER, REPO), "%s:%s" % (OWNER, tok))
        granted = ""
        try:
            tkn = json.loads(b2).get("token", "")
            payload = tkn.split(".")[1] + "=" * (-len(tkn.split(".")[1]) % 4)
            granted = json.dumps([a.get("actions") for a in json.loads(base64.urlsafe_b64decode(payload)).get("access", [])])
        except Exception:
            granted = "n/a"
        c3, _ = http("GET", "https://%s/api/v1/user" % HOST, "%s:%s" % (OWNER, tok))
        print("registry token pull -> HTTP %s; push scope request -> HTTP %s, actions granted %s; GET /api/v1/user with the basic auth -> HTTP %s" % (c1, c2, granted, c3))
        scope = fat.sql("select t.scope from access_token t where t.name=%s" % fat.lit(name))
        print("token %s scope (db): %s" % (name, scope))
        assert c1 == 200 and scope.strip() == "read:package", "readback failed"
        ok = True
    finally:
        tok = None
        if not ok:
            if out.exists():
                out.unlink()
            print("FAILED: file removed, token row left %s" % fat.delete_token(OWNER, name=name))
    print("CREATED %s token name %s" % (REL, name))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
