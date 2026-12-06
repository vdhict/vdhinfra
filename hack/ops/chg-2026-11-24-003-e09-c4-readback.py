#!/usr/bin/env python3
"""chg-2026-11-24-003 / tsk-2026-11-17-110: Argus e09-r2 C4 readback rule for one e2e run (Atlas rule, not harness code).

Reads ONE report.json (copied out of the passkey-point-e2e-out PVC after the run) and, optionally, the captured e2e.log,
and prints a verdict for case E09:
  CLEAN                      E09 status pass, no chooseWay field in report.json, and (if --e2e-log) its "case done" line has
                             status pass and no chooseWay key.
  NOT CLEAN (pass, chooser)  E09 status pass with chooseWay: true (report) or a chooseWay key on its "case done" line (C4 a).
  NOT CLEAN (...)            anything else, fail closed (C4 b): report.json missing / unreadable / not JSON / not an object;
                             runId differs from --run-id; target is not dev-tenant; finishedAt empty (run did not finish);
                             cases missing; E09 row missing or more than one; E09 status not pass; artefactScan.hits non-empty;
                             with --e2e-log: log missing/unreadable, no E09 "case done" line, more than one, or its status
                             differs from report.json.
Exit: 0 = CLEAN, 1 = NOT CLEAN, 2 = usage. C4 c (client-bound evidence needs a CLEAN E09 or a written root cause) stays an
Atlas rule; this script only says whether a run is clean.

Never prints notes, reason, titles, screenshots, checks, selfCheck or any other value text from the report or the log: only
the case id, the status word, booleans and counts. So no page text, token or secret can reach stdout through it.

Usage: chg-2026-11-24-003-e09-c4-readback.py <report.json> --run-id <runId> [--e2e-log <e2e.log>]
"""
import json
import sys

CASE = "E09"
STATUSES = ("pass", "fail", "skipped", "not-run")


def usage():
    print(__doc__.strip().splitlines()[-1].strip())
    sys.exit(2)


def parse_args(argv):
    report, run_id, log = None, None, None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--run-id" and i + 1 < len(argv):
            run_id = argv[i + 1]
            i += 2
        elif a == "--e2e-log" and i + 1 < len(argv):
            log = argv[i + 1]
            i += 2
        elif not a.startswith("--") and report is None:
            report = a
            i += 1
        else:
            usage()
    if report is None or not run_id:
        usage()
    return report, run_id, log


def word(v):
    """A status word for printing: one of the known words, else a fixed placeholder (never the raw value)."""
    return v if isinstance(v, str) and v in STATUSES else "<unknown>"


def verdict(clean, why, facts):
    for f in facts:
        print("  " + f)
    if clean:
        print("E09 C4 VERDICT: CLEAN")
        sys.exit(0)
    print("E09 C4 VERDICT: NOT CLEAN (%s)" % why)
    sys.exit(1)


def main():
    report_path, run_id, log_path = parse_args(sys.argv[1:])
    facts = []
    try:
        with open(report_path, encoding="utf-8") as f:
            rep = json.load(f)
    except FileNotFoundError:
        verdict(False, "report.json missing", facts)
    except (OSError, UnicodeDecodeError):
        verdict(False, "report.json unreadable", facts)
    except json.JSONDecodeError:
        verdict(False, "report.json not JSON", facts)
    if not isinstance(rep, dict):
        verdict(False, "report.json not an object", facts)

    rid_ok = rep.get("runId") == run_id
    facts.append("runId matches --run-id: %s" % ("yes" if rid_ok else "NO"))
    if not rid_ok:
        verdict(False, "runId mismatch", facts)
    tgt_ok = rep.get("target") == "dev-tenant"
    facts.append("target dev-tenant: %s" % ("yes" if tgt_ok else "NO"))
    if not tgt_ok:
        verdict(False, "target is not dev-tenant", facts)
    fin = rep.get("finishedAt")
    fin_ok = isinstance(fin, str) and fin != ""
    facts.append("finishedAt set: %s" % ("yes" if fin_ok else "NO"))
    if not fin_ok:
        verdict(False, "run did not finish", facts)

    cases = rep.get("cases")
    if not isinstance(cases, list):
        verdict(False, "cases missing", facts)
    rows = [c for c in cases if isinstance(c, dict) and c.get("id") == CASE]
    facts.append("cases %d, E09 rows %d" % (len(cases), len(rows)))
    if len(rows) != 1:
        verdict(False, "E09 row missing" if not rows else "E09 row not unique", facts)
    row = rows[0]
    status = row.get("status")
    chooser = "chooseWay" in row
    notes = row.get("notes")
    facts.append("E09 status %s; chooseWay field %s; notes %d" % (
        word(status), "present" if chooser else "absent", len(notes) if isinstance(notes, list) else 0))

    scan = rep.get("artefactScan")
    hits = scan.get("hits") if isinstance(scan, dict) else None
    if not isinstance(hits, list):
        verdict(False, "artefactScan missing", facts)
    facts.append("artefactScan hits %d" % len(hits))

    log_status, log_chooser = None, False
    if log_path is not None:
        try:
            with open(log_path, encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
        except OSError:
            verdict(False, "e2e.log missing or unreadable", facts)
        done = []
        for ln in lines:
            try:
                o = json.loads(ln)
            except ValueError:
                continue
            if isinstance(o, dict) and o.get("msg") == "case done" and o.get("id") == CASE:
                done.append(o)
        facts.append("e2e.log E09 'case done' lines %d" % len(done))
        if len(done) != 1:
            verdict(False, "e2e.log E09 case-done line missing" if not done else "e2e.log E09 case-done line not unique", facts)
        log_status = done[0].get("status")
        log_chooser = "chooseWay" in done[0]
        facts.append("e2e.log E09 status %s; chooseWay key %s" % (word(log_status), "present" if log_chooser else "absent"))
        if log_status != status:
            verdict(False, "e2e.log and report.json disagree on E09 status", facts)

    if status != "pass":
        verdict(False, "E09 %s" % word(status), facts)
    if hits:
        verdict(False, "artefactScan hits", facts)
    if chooser or log_chooser:
        verdict(False, "pass, chooser", facts)
    verdict(True, "", facts)


if __name__ == "__main__":
    main()
