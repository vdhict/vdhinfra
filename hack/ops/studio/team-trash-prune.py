#!/usr/bin/python3 -I
# chg-2026-12-06-004 (tsk-2026-12-06-101): daily prune of the Studio's ~/.team-trash.
# Deletes ONLY first-level subdirectories of the literal base /Users/sheijden/.team-trash whose NAME is a
# valid calendar date YYYY-MM-DD more than 7 days before today (local date). Everything else is refused
# and logged: files, symlinks, other names, impossible dates, future dates, anything 7 days old or newer.
# A base that is missing, a symlink or not a directory stops the run without deleting anything.
# Default is a dry run; --apply deletes. Every decision goes to the log, one line each.
#   usage: team-trash-prune.py [--apply]
import datetime
import os
import re
import shutil
import sys

BASE = "/Users/sheijden/.team-trash"
LOG = "/Users/sheijden/Library/Logs/pka-team-trash-prune.log"
KEEP_DAYS = 7
NAME_RE = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")


def du_kb(path):
    total = 0
    for root, dirs, files in os.walk(path, followlinks=False):
        for n in dirs + files:
            try:
                total += os.lstat(os.path.join(root, n)).st_blocks * 512
            except OSError:
                pass
    return total // 1024


def prune(base, today, apply, log):
    """Return the list of removed (or, dry, would-be-removed) entry names."""
    if os.path.islink(base) or not os.path.isdir(base):
        log(f"STOP base {base} missing, symlink or not a directory")
        return []
    removed = []
    for name in sorted(os.listdir(base)):
        path = os.path.join(base, name)
        if os.path.islink(path) or not os.path.isdir(path):
            log(f"skip {name}: not a real directory")
            continue
        if not NAME_RE.match(name):
            log(f"skip {name}: name is not YYYY-MM-DD")
            continue
        try:
            d = datetime.date.fromisoformat(name)
        except ValueError:
            log(f"skip {name}: not a valid date")
            continue
        age = (today - d).days
        if age <= KEEP_DAYS:
            log(f"keep {name}: {age} days old")
            continue
        kb = du_kb(path)
        if apply:
            shutil.rmtree(path)
            if os.path.lexists(path):
                log(f"FAIL {name}: still present")
                continue
            log(f"removed {name}: {age} days old, {kb} kB")
        else:
            log(f"would remove {name}: {age} days old, {kb} kB")
        removed.append(name)
    return removed


def main(argv):
    if argv[1:] not in ([], ["--apply"]):
        print("usage: team-trash-prune.py [--apply]", file=sys.stderr)
        return 2
    apply = argv[1:] == ["--apply"]
    stamp = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    mode = "apply" if apply else "dry"

    with open(LOG, "a", encoding="utf-8") as fh:
        def log(msg):
            line = f"{stamp} {mode} {msg}"
            fh.write(line + "\n")
            print(line)
        prune(BASE, datetime.date.today(), apply, log)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
