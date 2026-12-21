#!/usr/bin/env python3
"""Gate: every gitleaks hit of the nightly posture scan is already judged (tsk-2026-12-21-106).

The nightly scan (ops_security_scan.check_gitleaks) runs gitleaks over the WORKING TREE (--no-git, --redact, repo
.gitleaks.toml and .gitleaksignore) and opens an incident for every hit whose finding id is not in
hack/ops/posture-baseline.json. The PR gitleaks job scans only the PR's commits, so a PR that moves a judged line
(the fingerprint holds the line number) passed CI and reopened the finding at 04:00. This check runs the scan's own
code path on the PR tree and fails when a hit is neither in .gitleaksignore / .gitleaks.toml nor in the baseline.

Usage: python3 hack/ci/gitleaks-judged-check.py [repo-dir]
Env:   GITLEAKS_CMD    gitleaks binary (default "gitleaks")
       GITLEAKS_IMAGE  run that image through docker instead of a local binary (CI)
Output: rule, file and line of unjudged hits only, never a value. Exit 0 all judged, 1 unjudged hits, 2 tool error.
"""
import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "kubernetes/main/apps/observability/cluster-health/app/scripts"
_DATA = tempfile.TemporaryDirectory()
os.environ["DATA_DIR"] = _DATA.name  # lib.py makes its dirs under DATA_DIR at import time
sys.path.insert(0, str(SCRIPTS))
import ops_security_scan as scan  # noqa: E402

FLAGS = ["--source", ".", "--no-banner", "--no-git", "--redact", "--report-format=json", "--exit-code=0"]


def run_gitleaks(repo: Path):
    """The scan's invocation (cwd = repo, --source .). Returns the parsed JSON report, or None on a tool error."""
    with tempfile.TemporaryDirectory() as out:
        os.chmod(out, 0o777)
        image = os.environ.get("GITLEAKS_IMAGE")
        if image:
            cmd = ["docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tmp",
                   "-v", f"{repo}:/repo:ro", "-v", f"{out}:/out", "-w", "/repo", image, "detect",
                   *FLAGS, "--report-path=/out/r.json"]
        else:
            cmd = [*shlex.split(os.environ.get("GITLEAKS_CMD", "gitleaks")), "detect", *FLAGS,
                   f"--report-path={out}/r.json"]
        res = subprocess.run(cmd, cwd=str(repo), capture_output=True, text=True, timeout=300)
        if res.returncode not in (0, 1):
            print(f"gitleaks-judged-check: gitleaks exit {res.returncode}", file=sys.stderr)
            return None
        try:
            return json.loads((Path(out) / "r.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            print("gitleaks-judged-check: report unreadable", file=sys.stderr)
            return None


def unjudged(repo: Path, report) -> tuple[int, list[dict]]:
    """(reported, findings that would open an incident), through the scan's own id and baseline code."""
    findings = scan.gitleaks_findings(report, repo)
    for f in findings:
        f["check"] = "gitleaks"
    baseline = scan.load_baseline(repo)
    return len(findings), [f for f in findings if scan.finding_id(f) not in baseline]


def main(argv) -> int:
    repo = Path(argv[1] if len(argv) > 1 else ".").resolve()
    report = run_gitleaks(repo)
    if report is None:
        return 2
    total, new = unjudged(repo, report)
    print(f"gitleaks-judged-check: {total} hit(s) reported, {total - len(new)} judged in the baseline, "
          f"{len(new)} unjudged")
    for f in new:
        rule, rel, line = f["key"].split("|")[:3]
        print(f"  UNJUDGED {rel}:{line} rule {rule}")
    if new:
        print("Judge each one (false positive: entry in hack/ops/posture-baseline.json with a reason, or a narrow "
              "allowlist in .gitleaks.toml; real secret: rotate and remove) in this PR, or the 04:00 scan opens an "
              "incident for it.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
