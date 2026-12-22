#!/usr/bin/env python3
"""inc-2026-12-18-001 / chg-2026-12-16-014 - lock the NAS scheduled snapshots as immutable for 7 days.

Why: Snapshot Replication 7.4.7 silently takes NO scheduled snapshot when the share has the immutable lock
(worm_lock) switched on (proven on share `cluster`, 2026-12-18). The share-level lock is therefore off, and this job
locks each scheduled snapshot shortly after it is taken (manual post-lock via SYNO.Core.Share.Snapshot `set` works).

What it does, daily at 05:00 with a second idempotent pass at 05:20 (the schedule runs at 04:55):
  - logs in to DSM as atlas-ops through hack/ops/chg-2026-10-21-001-dsm.sh (password/OTP/sid never printed);
  - per share: lists snapshots, picks those taken by the scheduler in the last 24 h that are not yet locked,
    locks them for 7 days, reads back worm_lock + worm_lock_end per snapshot;
  - a share without any scheduled snapshot in the last 24 h is a FAILURE too (this is how the incident hid);
  - logs out (always, also on error).
Idempotent: already-locked snapshots are skipped; a second run the same day changes nothing.
It never deletes anything and never touches schedules, retention or share settings.

Exit 0 = all shares ok; exit 1 = at least one share failed (one line per failure on stdout, plus an alert through
pka-alert unless --dry-run or --no-alert; pka-alert clamps to silent 23:00-07:00, AGR-074); exit 2 = login failed.

usage:
  nas-snapshot-lock.py --dry-run        # list what would be locked; no writes, no alert
  nas-snapshot-lock.py                  # lock + readback
  nas-snapshot-lock.py --share cluster  # limit to one share (repeatable)
"""
import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DSM = os.environ.get("NAS_LOCK_DSM") or os.path.join(HERE, "chg-2026-10-21-001-dsm.sh")  # override: tests only
WIRE = "nas-snapshot-lock"
LOCK_DAYS = 7
WINDOW_H = 24
SHARES = ["DATA", "VDHICT", "homes", "photo", "minio", "applications", "BACKUP", "NetBackup", "docker",
          "MULTIMEDIA", "cluster", "AITeam", "RESOURCES", "web", "web_packages", "FTP", "music", "video",
          "clusterbackup", "family-photos"]
NAME_RE = re.compile(r"^GMT([+-])(\d{2})(?::?(\d{2}))?-(\d{4})\.(\d{2})\.(\d{2})-(\d{2})\.(\d{2})\.(\d{2})$")


# inc-2026-12-18-001 (19-12): dsm.sh stderr was dropped, so a login failure only said `code=None`. Keep the last
# stderr lines that have a known tool-error shape. Allowlist, never everything: a curl -K config warning can echo a
# config value (password/OTP/sid), so `Warning:` lines and anything unrecognised stay out.
ERR_RE = re.compile(r"^(mise ERROR |error: |Error from server|Unable to connect|E\d{4} |curl: \(\d+\)|ssh: |"
                    r"[A-Za-z_.]*(Error|Exception|StopIteration)\b)")


def err_tail(text, n=3):
    keep = [ln.strip()[:200] for ln in (text or "").splitlines() if ERR_RE.match(ln.strip())]
    return " | ".join(keep[-n:])


def _dsm(*args):
    """Never raises: a timeout, a non-JSON reply (HTML 502) or a non-object becomes success=false (Argus C1)."""
    try:
        p = subprocess.run([DSM, *args], capture_output=True, text=True, timeout=180)
    except Exception as e:  # noqa: BLE001 - timeout, missing helper
        return {"success": False, "error": f"dsm.sh {type(e).__name__}"}
    try:
        r = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        r = {"success": False, "error": f"no json (rc={p.returncode})"}
    r = r if isinstance(r, dict) else {"success": False, "error": "reply is not an object"}
    if p.returncode != 0 and err_tail(p.stderr):
        r["stderr"] = err_tail(p.stderr)
    return r


def login():
    """Login; DSM refuses a TOTP code that was already used (404), so retry once in the next 30 s window."""
    r = _dsm("login")
    if r.get("login") != "success":
        time.sleep(float(os.environ.get("NAS_LOCK_RETRY_S", "31")))  # override: tests only
        r = _dsm("login")
    return r


def dsm(*args):
    """Run dsm.sh; return parsed JSON (stdout only carries the API reply, never a secret).
    A lost session (119, seen once on 2026-12-18) gets one re-login and one retry."""
    r = _dsm(*args)
    err = r.get("error")
    if args and args[0] == "call" and not r.get("success") and isinstance(err, dict) and err.get("code") in (106, 107, 119):
        if login().get("login") == "success":
            r = _dsm(*args)
    return r


def snap_time(name):
    """GMT+01-2026.12.18-05.13.02 -> aware datetime (the name carries the offset)."""
    m = NAME_RE.match(name)
    if not m:
        return None
    sign, oh, om, y, mo, d, h, mi, s = m.groups()
    off = dt.timedelta(hours=int(oh), minutes=int(om or 0)) * (1 if sign == "+" else -1)
    return dt.datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), tzinfo=dt.timezone(off))


def list_snaps(share):
    r = dsm("call", "SYNO.Core.Share.Snapshot", "2", "list", f"name={share}", "offset=0", "limit=-1",
            'additional=["desc","worm_lock","worm_lock_end","schedule_snapshot"]')
    if not r.get("success"):
        return None, f"list failed {r.get('error')}"
    data = r.get("data")
    snaps = data.get("snapshots") if isinstance(data, dict) else None
    if not isinstance(snaps, list):
        return None, "list reply has no snapshot list"
    # Argus C2: without the worm_lock field we cannot tell locked from unlocked -> fail, never send `set` blind.
    for s in snaps:
        if not isinstance(s, dict) or "time" not in s or "worm_lock" not in s or "schedule_snapshot" not in s:
            return None, "list reply lacks worm_lock/schedule_snapshot/time; nothing written"
    return snaps, None


def utc(epoch):
    """Raises on a missing/odd value; do_share turns that into a FAIL line (Argus C1)."""
    if epoch in (None, ""):
        raise ValueError("worm_lock_end missing")
    return dt.datetime.fromtimestamp(int(epoch), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def do_share(share, now, dry):
    """Return (ok, lines); any exception is a FAIL for this share (Argus C1)."""
    try:
        return _do_share(share, now, dry)
    except Exception as e:  # noqa: BLE001
        return False, [f"{share}: FAIL {type(e).__name__}: {e}"]


def _do_share(share, now, dry):
    snaps, err = list_snaps(share)
    if err:
        return False, [f"{share}: FAIL {err}"]
    recent = []
    for s in snaps:
        t = snap_time(s.get("time", ""))
        if s.get("schedule_snapshot") and t and now - t <= dt.timedelta(hours=WINDOW_H):
            recent.append(s)
    if not recent:
        return False, [f"{share}: FAIL no scheduled snapshot in the last {WINDOW_H} h"]
    lines, ok = [], True
    for s in recent:
        name = s["time"]
        if s.get("worm_lock"):
            lines.append(f"{share}: {name} already locked until {utc(s.get('worm_lock_end'))}")
            continue
        if dry:
            lines.append(f"{share}: {name} WOULD lock {LOCK_DAYS} d")
            continue
        r = dsm("call", "SYNO.Core.Share.Snapshot", "1", "set", f"name={share}", f"snapshot={name}",
                "snapinfo=" + json.dumps({"worm_lock": True, "worm_lock_day": LOCK_DAYS}, separators=(",", ":")))
        if not r.get("success"):
            ok = False
            lines.append(f"{share}: FAIL lock {name} {r.get('error')}")
    if dry:
        return ok, lines
    # readback after writes
    snaps, err = list_snaps(share)
    if err:
        return False, lines + [f"{share}: FAIL readback {err}"]
    by_name = {s["time"]: s for s in snaps}
    for s in recent:
        b = by_name.get(s["time"])
        if not b or not b.get("worm_lock") or not b.get("worm_lock_end"):
            ok = False
            lines.append(f"{share}: FAIL readback {s['time']} not locked")
        elif not s.get("worm_lock"):
            lines.append(f"{share}: {s['time']} locked until {utc(b['worm_lock_end'])}")
    return ok, lines


def alert(title, body):
    exe = os.environ.get("NAS_LOCK_ALERT") or shutil.which("pka-alert") or os.path.expanduser("~/pka-alert/bin/pka-alert")
    if os.access(exe, os.X_OK):
        subprocess.run([exe, WIRE, title, body], timeout=60, check=False)
    else:
        print(f"ALERT-ROUTE-MISSING {title}: {body}")


def ok_stamp():
    exe = os.environ.get("NAS_LOCK_ALERT") or shutil.which("pka-alert") or os.path.expanduser("~/pka-alert/bin/pka-alert")
    if os.access(exe, os.X_OK):
        subprocess.run([exe, "--ok", WIRE], timeout=60, check=False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-alert", action="store_true")
    ap.add_argument("--share", action="append")
    a = ap.parse_args()
    shares = a.share or SHARES
    unknown = [s for s in shares if s not in SHARES]
    if unknown:
        print(f"unknown share(s): {unknown}")
        return 2
    now = dt.datetime.now(dt.timezone.utc)
    print(f"{now:%Y-%m-%dT%H:%M:%SZ} {WIRE} {'DRY-RUN' if a.dry_run else 'RUN'} shares={len(shares)}")
    r = login()
    if r.get("login") != "success":
        print(f"FAIL login code={r.get('code')} error={r.get('error')} stderr={r.get('stderr') or '-'}")
        if not (a.dry_run or a.no_alert):
            alert("NAS snapshot lock: DSM login failed", "no snapshots locked today (inc-2026-12-18-001)")
        return 2
    failed = []
    try:
        for share in shares:
            ok, lines = do_share(share, now, a.dry_run)
            for line in lines:
                print(line)
            if not ok:
                failed.append(share)
    finally:
        _dsm("logout")
    print(f"result: {len(shares) - len(failed)}/{len(shares)} ok" + (f", failed: {','.join(failed)}" if failed else ""))
    if a.dry_run or a.no_alert:
        return 1 if failed else 0
    if failed:
        alert("NAS snapshot lock failed", f"shares: {', '.join(failed)} (see log; inc-2026-12-18-001)")
        return 1
    ok_stamp()
    return 0


def guarded_main():
    """Argus C1: whatever goes wrong outside a share (argparse aside) -> exit 1 with the alert."""
    try:
        return main()
    except SystemExit:
        raise
    except BaseException as e:  # noqa: BLE001
        print(f"FAIL unexpected {type(e).__name__}: {e}")
        if "--dry-run" not in sys.argv and "--no-alert" not in sys.argv:
            try:
                alert("NAS snapshot lock crashed", f"{type(e).__name__} (see log; inc-2026-12-18-001)")
            except Exception:  # noqa: BLE001
                print("ALERT-ROUTE-FAILED")
        return 1


if __name__ == "__main__":
    sys.exit(guarded_main())
