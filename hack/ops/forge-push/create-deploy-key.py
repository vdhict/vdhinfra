#!/usr/bin/env python3
"""Create the forge write deploy key for one registry repo (chg-2026-11-13-002 L1/L2, Argus K5/K7), no secret printed.

Usage: create-deploy-key.py <chg-id> <owner/repo> [--execute]
Dry run shows the plan. With --execute: ssh-keygen (0600, no passphrase, file from the registry), POST the public
key as a write deploy key with a short-lived admforgejo token (deleted after, rows left 0), read back via SQL
(deploy_key row, mode, repo), fill public_key_id, deploy_key_id, fingerprint and status active in deploy-keys.json,
write one executed line to the change log. Then (tsk-2026-12-20-511) closes `main` of that repo to deploy keys only and reads it back (forge_main_lock.py:
users allowlist empty, sheijden user_can_push False); --no-lock skips that step. Other branches' rules are untouched.
Last (tsk-2026-12-22-102) it runs `forge-identities.py pr-identity-sync --execute --chg=<chg>` so the new repo gets the
forge-pr identity and its pull-request unit; --no-sync skips that (the dry run prints the plan, nothing is run).
"""
import json, os, pathlib, subprocess, sys
HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lib"))
import forge_admin_token as fat
sys.path.insert(0, str(HERE))
import forge_main_lock as fml
REG = HERE / "deploy-keys.json"
OPS = HERE.parents[2] / "ops" / "ops"

def sync_cmd(chg):
    return [sys.executable, "-I", str(HERE / "forge-identities.py"), "pr-identity-sync", "--execute", "--chg=" + chg]


def lock_cmd(chg, repo):
    return [sys.executable, "-I", str(HERE / "forge-identities.py"), "merge-lock", "--execute", "--repos=" + repo, "--chg=" + chg]


def run_sync(chg, repo=None):
    """Merge-lock the new repo first (tsk-2026-12-22-103: no API merge for forge-pr), then give it the forge-pr identity and its
    pull-request unit (idempotent; a repo whose main is not locked is skipped by both steps). A failed lock stops before the sync."""
    if repo:
        rc = subprocess.run(lock_cmd(chg, repo)).returncode
        if rc != 0:
            print("MERGE-LOCK FAILED (rc %s) for %s: pr-identity-sync NOT run; run %s merge-lock (dry run), then --execute" % (rc, repo, HERE / "forge-identities.py"))
            return rc
    rc = subprocess.run(sync_cmd(chg)).returncode
    if rc != 0:
        print("PR-IDENTITY-SYNC FAILED (rc %s): run %s pr-identity-sync (dry run), then --execute" % (rc, HERE / "forge-identities.py"))
    return rc


def main(argv):
    execute = "--execute" in argv
    lock = "--no-lock" not in argv
    sync = "--no-sync" not in argv
    a = [x for x in argv if x not in ("--execute", "--no-lock", "--no-sync")]
    if len(a) != 2:
        sys.exit(__doc__)
    chg, repo = a
    reg = json.load(open(REG))
    e = next((k for k in reg["keys"] if k["repo"] == repo), None)
    if not e:
        sys.exit("repo not in registry")
    if e["status"] != "planned":
        sys.exit("entry status is %s, not planned" % e["status"])
    kf = os.path.expanduser(e["key_file"])
    if os.path.lexists(kf) or os.path.lexists(kf + ".pub"):
        sys.exit("key file already exists: %s" % kf)
    existing = fat.sql("select dk.id, dk.mode from deploy_key dk join repository r on r.id=dk.repo_id "
                       "where lower(r.owner_name)||'/'||r.lower_name=%s" % fat.lit(repo.lower()))
    print("existing deploy keys on %s (id|mode): %s" % (repo, existing.replace("\n", ", ") or "none"))
    print("plan: ssh-keygen -> %s ; POST write key ; readback ; registry active ; change line %s ; %s" % (
        kf, chg, "then lock main to deploy keys only + readback" if lock else "main lock SKIPPED (--no-lock)") + (" ; then pr-identity-sync --execute" if sync else " ; pr-identity-sync SKIPPED (--no-sync)"))
    if not execute:
        print("dry run: nothing created")
        return 0
    old = os.umask(0o077)
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "vdhmini01 %s push (%s)" % (repo, chg), "-f", kf], check=True)
    os.umask(old)
    os.chmod(kf, 0o600)
    pub = open(kf + ".pub").read().strip()
    fp = subprocess.run(["ssh-keygen", "-l", "-E", "sha256", "-f", kf], capture_output=True, text=True, check=True).stdout.split()[1]
    with fat.temp_token("%s-key" % chg, "write:repository", log=print) as tok:
        code, body = fat.pod_api(tok, "POST", "/repos/%s/keys" % repo, {"title": e["title"], "key": pub, "read_only": False})
        print("POST deploy key -> HTTP %s" % code)
        if code != 201:
            sys.exit("not created (HTTP %s)" % code)
        j = json.loads(body)
        dkid = j["id"]
    row = fat.sql("select dk.id, dk.key_id, dk.mode from deploy_key dk where dk.id=%d" % dkid).split("|")
    print("readback deploy_key id|key_id|mode = %s" % "|".join(row))
    if int(row[2]) < 2:
        sys.exit("READBACK: key is not write mode")
    e.update({"status": "active", "public_key_id": int(row[1]), "deploy_key_id": int(row[0]), "fingerprint": fp})
    json.dump(reg, open(REG, "w"), indent=2)
    open(REG, "a").write("\n")
    subprocess.run([sys.executable, str(OPS), "change", "event", chg, "executed", "--actor", "k8s-engineer",
                    "--payload-json", json.dumps({"repo": repo, "deploy_key_id": e["deploy_key_id"], "public_key_id": e["public_key_id"],
                                              "fingerprint": fp, "mode": "write", "key_file": e["key_file"]})], check=False)
    print("CREATED %s deploy_key_id=%s public_key_id=%s fingerprint=%s" % (repo, e["deploy_key_id"], e["public_key_id"], fp))
    rc = 0
    if lock:
        rc = fml.cmd_lock([repo])
    subprocess.run([sys.executable, str(OPS), "change", "event", chg, "executed", "--actor", "k8s-engineer",
                    "--payload-json", json.dumps({"repo": repo, "main_lock": ("ok" if rc == 0 else "FAILED") if lock else "skipped"})], check=False)
    if rc != 0:
        print("KEY CREATED BUT MAIN LOCK FAILED for %s: fix with forge_main_lock.py lock %s" % (repo, repo))
        return rc
    if sync and not lock:
        print("pr-identity-sync NOT run: main was not locked (--no-lock), the step would skip this repo anyway")
        return 0
    return run_sync(chg, repo) if sync else 0

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
