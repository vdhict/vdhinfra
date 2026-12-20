#!/usr/bin/env python3
"""venv-audit: weekly pip-audit over the live Python virtualenvs on the Mini (wq-336, tsk-2026-12-06-978, AGR-029).

What it does
  1. Finds the live venvs of the wires (see ROOTS; retired, worktree, build and scratch venvs are not live).
  2. Runs `uvx --from pip-audit pip-audit --path <site-packages>` on each (read-only, no install into the venv).
  3. Writes ~/.local/state/pka-venv-audit/report.json (venv, python, packages, vulns with fix versions).
  4. A vulnerability WITH a fix version is a defect (AGR-029): one team alert (pka-alert, quiet hours handled by
     pka-alert) naming venv, package, advisory and fix. Same finding set again is not repeated for 6 days.
  5. `pka-alert --ok venv-audit` only when every venv was audited (tool error = no stamp = heartbeat goes red).

Rebuild policy (what the team does with a finding, not done by this job: a rebuild can break a wire)
  * The owner wire bumps the pin in its lock file, rebuilds the venv with `uv sync --frozen` (or `uv pip sync`), runs
    its own tests, and only then replaces the venv. Dated venvs (`.venvs/py<ver>-<date>`) are replaced by a new
    dated directory; the old one goes to ~/pka-retired/<date>/ (never deleted by this job).
  * No fix version yet: the finding stays in the report as `no-fix`, no alert; the next weekly run re-checks.
  * A venv whose python is no longer the pinned minor is reported as `python-stale` (info in the report only).

Usage: venv-audit.py [--dry-run] [--roots-from-env]
Test hooks: PKA_VENV_AUDIT_STATE, PKA_VENV_AUDIT_HOME, PKA_ALERT_BIN.
"""
import glob
import hashlib
import json
import os
import subprocess
import sys
import time

HOME = os.environ.get("PKA_VENV_AUDIT_HOME", os.path.expanduser("~"))
STATE = os.environ.get("PKA_VENV_AUDIT_STATE", os.path.join(HOME, ".local", "state", "pka-venv-audit"))
ALERT = os.environ.get("PKA_ALERT_BIN", os.path.join(HOME, "pka-alert", "bin", "pka-alert"))
WIRE = "venv-audit"
REPEAT_S = 6 * 86400
ROOTS = [
    "pka-*/.venv", "pka-*/.venvs/*", "Code/pka-wires/*/.venv", "Code/pka-wires/_toolchains/*/.venv",
    "booker-btw/.venv", "garmin-health/.venv",
]
EXCLUDE = ("/pka-retired/", "/_wt/", "/.team-work/", "/build/", "/-test/", "open-webui-0.11.4-test")


def discover(home=HOME):
    found = []
    for pat in ROOTS:
        for p in sorted(glob.glob(os.path.join(home, pat))):
            if os.path.isfile(os.path.join(p, "pyvenv.cfg")) and not any(x in p + "/" for x in EXCLUDE):
                found.append(p)
    return sorted(set(found))


def site_packages(venv):
    c = sorted(glob.glob(os.path.join(venv, "lib", "python*", "site-packages")))
    return c[0] if c else None


def python_of(venv):
    try:
        for line in open(os.path.join(venv, "pyvenv.cfg")):
            if line.startswith("version"):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return "?"


def run_pip_audit(sp, timeout=240):
    p = subprocess.run(["uvx", "--from", "pip-audit", "pip-audit", "--path", sp, "--progress-spinner", "off",
                        "--format", "json"], capture_output=True, text=True, timeout=timeout)
    # pip-audit exits 1 when it finds vulnerabilities; the JSON is on stdout either way. Anything else is an error.
    if p.returncode not in (0, 1):
        raise RuntimeError("pip-audit rc %d: %s" % (p.returncode, p.stderr.strip()[-200:]))
    start = p.stdout.find("{")
    return json.loads(p.stdout[start:]) if start >= 0 else {"dependencies": []}


def summarise(venv, data):
    vulns = []
    for d in data.get("dependencies", []):
        for v in d.get("vulns", []):
            fixes = v.get("fix_versions") or []
            vulns.append({"package": d["name"], "version": d["version"], "id": v["id"],
                          "fix": fixes, "state": "fix" if fixes else "no-fix"})
    return {"venv": venv, "python": python_of(venv), "packages": len(data.get("dependencies", [])), "vulns": vulns}


def audit_all(venvs, runner=run_pip_audit):
    out, errors = [], []
    for v in venvs:
        sp = site_packages(v)
        if not sp:
            errors.append({"venv": v, "error": "no site-packages"})
            continue
        try:
            out.append(summarise(v, runner(sp)))
        except Exception as e:  # noqa: BLE001 - one broken venv must not hide the others
            errors.append({"venv": v, "error": str(e)[:200]})
    return out, errors


def findings(results):
    return sorted("%s|%s %s|%s|%s" % (r["venv"].replace(HOME, "~"), v["package"], v["version"], v["id"], ",".join(v["fix"]))
                  for r in results for v in r["vulns"] if v["state"] == "fix")


def alert(args):
    if os.path.exists(ALERT) and os.access(ALERT, os.X_OK):
        subprocess.run([ALERT, *args], capture_output=True, timeout=60)


def main(argv, runner=run_pip_audit):
    dry = "--dry-run" in argv
    venvs = discover()
    results, errors = audit_all(venvs, runner)
    fx = findings(results)
    report = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "venvs": len(venvs), "audited": len(results),
              "errors": errors, "fix_findings": len(fx), "no_fix_findings": sum(
                  1 for r in results for v in r["vulns"] if v["state"] == "no-fix"), "results": results}
    print("venvs %d audited %d errors %d fix-findings %d no-fix %d" % (
        len(venvs), len(results), len(errors), len(fx), report["no_fix_findings"]))
    if dry:
        for f in fx:
            print("  FIX " + f)
        return 0 if not errors else 1
    os.makedirs(STATE, exist_ok=True)
    with open(os.path.join(STATE, "report.json"), "w") as f:
        json.dump(report, f, indent=1)
    sig = hashlib.sha256("\n".join(fx).encode()).hexdigest()
    sf = os.path.join(STATE, "last-alert.json")
    try:
        last = json.load(open(sf))
    except (OSError, ValueError):
        last = {}
    if fx and (last.get("sig") != sig or time.time() - last.get("t", 0) > REPEAT_S):
        body = "; ".join(fx[:8]) + ("; +%d more (report.json)" % (len(fx) - 8) if len(fx) > 8 else "")
        alert([WIRE, "venv-audit: %d kwetsbare pakketten met fix" % len(fx), body[:600]])
        json.dump({"sig": sig, "t": time.time()}, open(sf, "w"))
    if errors:
        alert([WIRE, "venv-audit: %d venvs niet gecontroleerd" % len(errors), "; ".join(
            "%s: %s" % (e["venv"].replace(HOME, "~"), e["error"]) for e in errors[:5])[:400]])
        return 1
    alert(["--ok", WIRE])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
