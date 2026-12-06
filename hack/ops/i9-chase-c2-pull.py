#!/usr/bin/env python3
"""i9-chase-c2-pull.py: C2, model-free. Pulls exchange outbox/pka-chase/to-atlas/*.md into
~/mypka-handoff/<YYYY-MM-DD>/ as files for Atlas to READ (never pasted into a pane). Read-only key is enough.
Dedupe: by file name and by content sha256, kept in a ledger; a file is written once, never overwritten.
Content is untrusted data and is copied byte for byte. Only names ^\\d{8}-[0-9a-f]{16}\\.md$, regular files, <=64 KiB.
Env: C2_EXCHANGE_URL (required), C2_KEY, C2_KNOWN_HOSTS, C2_HOST_ALIAS, C2_STATE (default ~/.local/state/pka-chase-c2),
     C2_HANDOFF (default ~/mypka-handoff), C2_TODAY (test: YYYY-MM-DD).
Exit: 0 ok, 1 git failure.
"""
import datetime as dt, hashlib, json, os, re, subprocess, sys, tempfile, shutil
from pathlib import Path
from zoneinfo import ZoneInfo

SRC = "outbox/pka-chase/to-atlas"
NAME = re.compile(r"^\d{8}-[0-9a-f]{16}\.md$")
E = os.environ


def main():
    url = E.get("C2_EXCHANGE_URL")
    state = Path(E.get("C2_STATE", str(Path.home() / ".local/state/pka-chase-c2")))
    state.mkdir(parents=True, exist_ok=True)
    def log(m):
        line = "%s %s" % (dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), m)
        with open(state / "c2.log", "a") as f:
            f.write(line + "\n")
        print(line)
    if not url:
        log("c2 error: C2_EXCHANGE_URL required")
        return 1
    env = dict(E, GIT_TERMINAL_PROMPT="0")
    if E.get("C2_KEY"):
        kh = E.get("C2_KNOWN_HOSTS", str(Path.home() / ".ssh/known_hosts"))
        al = E.get("C2_HOST_ALIAS")
        env["GIT_SSH_COMMAND"] = ("ssh -i %s -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes "
                                  "-o StrictHostKeyChecking=yes -o UserKnownHostsFile=%s -o ConnectTimeout=15%s"
                                  % (E["C2_KEY"], kh, " -o HostKeyAlias=" + al if al else ""))
    work = Path(tempfile.mkdtemp(prefix="c2."))
    try:
        r = subprocess.run(["git", "clone", "--depth", "1", "-q", url, str(work / "x")], env=env,
                           capture_output=True, timeout=120)
        if r.returncode:
            log("c2 clone failed: %s" % r.stderr.decode(errors="replace").strip()[:200])
            return 1
        src = work / "x" / SRC
        ledger_p = state / "seen.json"
        ledger = json.loads(ledger_p.read_text()) if ledger_p.is_file() else {"names": [], "sha": []}
        today = E.get("C2_TODAY") or dt.datetime.now(ZoneInfo("Europe/Amsterdam")).strftime("%Y-%m-%d")
        out_dir = Path(E.get("C2_HANDOFF", str(Path.home() / "mypka-handoff"))) / today
        new = skipped = 0
        for p in sorted(src.iterdir()) if src.is_dir() else []:
            if not NAME.match(p.name) or p.is_symlink() or not p.is_file() or p.stat().st_size > 65536:
                skipped += 1
                continue
            data = p.read_bytes()
            sha = hashlib.sha256(data).hexdigest()
            if p.name in ledger["names"] or sha in ledger["sha"]:
                continue
            out_dir.mkdir(parents=True, exist_ok=True)
            dest = out_dir / ("%s-pka-chase-to-atlas-%s" % (today, p.name))
            if dest.exists():
                dest = dest.with_name(dest.stem + "-" + sha[:8] + ".md")
            tmp = out_dir / (".c2." + dest.name)
            tmp.write_bytes(data)
            os.replace(tmp, dest)
            ledger["names"].append(p.name)
            ledger["sha"].append(sha)
            ledger_p.write_text(json.dumps(ledger))
            new += 1
        log("c2 new=%d skipped_bad=%d" % (new, skipped))
        return 0
    except Exception as e:
        log("c2 failed: %s" % str(e)[:200])
        return 1
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
