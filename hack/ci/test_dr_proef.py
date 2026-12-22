"""Offline test of kubernetes/main/apps/dr-proef: the real proof.sh, workload.py, restore script and flux build
against a small pretend cluster. Each fault below must turn the proof red, at the step that is meant to see it."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "kubernetes/main/apps/dr-proef"
FAKE = r'''#!/usr/bin/env python3
import json, os, shutil, subprocess, sys, time
from datetime import datetime, timezone
from pathlib import Path
W = Path(os.environ["WORLD"]); FAULT = os.environ.get("FAULT", "")
S = json.loads((W / "state").read_text())
a = [x for x in sys.argv[1:]]; line = " ".join(a)
def out(x=""): print(x); save()
def save(): (W / "state").write_text(json.dumps(S))
def iso(t): return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
def boot():
    log = subprocess.run([sys.executable, W / "workload.py"], env=dict(os.environ, ROOT=str(W / "vol"), ONCE="1"),
                         text=True, capture_output=True, check=True).stdout
    S["log"] = log
def beat():  # the running workload keeps writing
    if S["replicas"] and (W / "vol/beats").exists():
        with open(W / "vol/beats", "a") as f: f.write("%d\n" % time.time())
def flux_applies():
    if FAULT == "flux-drops-pause": S["paused"] = ""
    if FAULT == "flux-drops-marker" and S["pvc"]: S["pvc"]["metadata"].get("annotations", {}).clear()
    if FAULT == "flux-replaces-volume" and S["asof"]: S["pvc"]["metadata"]["uid"] = "other"
    S["canary"] = "from-git"
beat()
sys.stdin_text = sys.stdin.read() if "-f -" in line else ""
doc = json.loads(subprocess.check_output(["yq", "-o=json", "."], input=sys.stdin_text, text=True)) if sys.stdin_text else None
if "--type merge" in line and "configmap" in line: S["canary"] = "broken-by-proof"; S["polls"] = 0; out()
elif "get configmap" in line:
    S["polls"] += 1
    if S["polls"] > 2 and FAULT != "flux-silent": flux_applies()
    out(S["canary"])
elif "patch replicationsource" in line:
    S["paused"] = "true" if '"paused":true' in line else "false"
    if FAULT == "stays-paused": S["paused"] = "true"
    out()
elif "get replicationsource" in line:
    if "-o name" in line: out("replicationsource/dr-proef")
    elif "schedule" in line: out("*/10 * * * *")
    elif "paused" in line: out(S["paused"])
    else:
        now = time.time()
        if not S["backup"] and now > S["born"] + 3:
            shutil.copytree(W / "vol", W / "backup", dirs_exist_ok=True); S["backup"] = now
        out(json.dumps({"status": {"lastSyncTime": iso(now), "lastSyncDuration": "0.1s",
            "latestMoverStatus": {"result": "Failed" if FAULT == "backup-fails" else "Successful"}} if S["backup"] else {}}))
elif "get pvc" in line:
    p = S["pvc"]
    if p is None: out()
    elif "phase" in line: out("Bound")
    elif ".metadata.uid" in line: out(p["metadata"]["uid"])
    elif "annotations" in line: out(p["metadata"].get("annotations", {}).get("dr.vdhinfra/restored", ""))
    elif "dataSource" in line: out(p["spec"].get("dataSource", {}).get("kind", ""))
    else: out(json.dumps(p))
elif "delete pvc" in line: S["pvc"] = None; shutil.rmtree(W / "vol"); out()
elif "create --field-manager" in line:
    if doc["metadata"]["name"] != "dr-proef-data": sys.exit("wrong claim")
    doc["metadata"]["uid"] = "new"; S["pvc"] = doc
    if FAULT == "no-marker": doc["metadata"].pop("annotations")
    if FAULT == "empty-volume": (W / "vol").mkdir()
    else: shutil.copytree(W / "backup", W / "vol")
    if FAULT == "damaged-file": (W / "vol/seed/f03").write_text("x")
    if FAULT == "live-data":
        with open(W / "vol/beats", "a") as f: f.write("%d\n" % (time.time() + 60))
    out()
elif "apply -f -" in line: S["trigger"] = doc["spec"]["trigger"]["manual"]; S["asof"] = doc["spec"]["restic"]["restoreAsOf"]; out()
elif "get replicationdestination" in line:
    if "lastManualSync" in line: out(S["trigger"])
    elif "logs" in line: out("No eligible snapshots" if FAULT == "no-snapshot" else "Selected restic snapshot")
    else: out("snap")
elif "get deployment" in line: out(S["replicas"])
elif " scale " in line:
    n = int(line.rsplit("=", 1)[1]); was = S["replicas"]; S["replicas"] = n
    if n and not was: boot()
    out()
elif "get pods" in line and "-o json" in line: out('{"items":[]}')
elif "get pods" in line: out("pod/dr-proef-x")
elif " logs " in line: out(S["log"].strip())
elif "get secret" in line: out("secret/dr-proef-volsync-secret")
elif "get helmrelease" in line or "get namespace" in line or " wait " in line or "rollout status" in line \
        or "delete replicationdestination" in line: out()
else: sys.exit("pretend kubectl does not know: " + line)
'''


@unittest.skipUnless(shutil.which("flux") and shutil.which("yq"), "requires flux and mikefarah yq v4 on PATH")
class Proof(unittest.TestCase):
    def run_proof(self, fault="", script_edit=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        t = Path(tmp.name)
        for d in ("world/vol", "scripts", "tree", "tools", "work"):
            (t / d).mkdir(parents=True)
        # Exactly the files the ConfigMaps carry.
        kust = json.loads(subprocess.check_output(
            ["yq", "-o=json", ".", APP / "proof/kustomization.yaml"], text=True))
        for gen, target in zip(kust["configMapGenerator"], ("scripts", "tree")):
            for f in gen["files"]:
                shutil.copy(APP / "proof" / f, t / target)
        if script_edit:
            p = t / "scripts/30-restore-volsync-app.sh"
            old = p.read_text()
            self.assertIn(script_edit[0], old)
            p.write_text(old.replace(*script_edit))
        (t / "world/workload.py").write_text(subprocess.check_output(
            ["yq", "-N", 'select(.metadata.name == "dr-proef-workload") | .data["workload.py"]',
             APP / "app/workload.yaml"], text=True))
        (t / "tools/kubectl").write_text(FAKE)
        (t / "tools/kubectl").chmod(0o755)
        (t / "tools/flux").symlink_to(shutil.which("flux"))
        env = dict(os.environ, WORLD=str(t / "world"), FAULT=fault, HOME=str(t / "work"), WORK=str(t / "work"),
                   TOOLS=str(t / "tools"), SCRIPTS=str(t / "scripts"), TREE=str(t / "tree"),
                   RESULT=str(t / "result"), POLL="1", KUBECONFIG="/dev/null",
                   PROOF_LIMIT="12", PROOF_MARGIN="2")
        first = subprocess.run(["python3", t / "world/workload.py"], text=True, capture_output=True, check=True,
                               env=dict(env, ROOT=str(t / "world/vol"), ONCE="1")).stdout
        (t / "world/state").write_text(json.dumps({
            "log": first, "replicas": 1, "canary": "from-git", "polls": 0, "paused": "", "backup": 0,
            "born": time.time(), "trigger": "", "asof": "",
            "pvc": {"metadata": {"uid": "old"}, "spec": {"resources": {"requests": {"storage": "1Gi"}}}}}))
        run = subprocess.run(["bash", APP / "proof/proof.sh"], env=env, text=True, capture_output=True, timeout=120)
        result = (t / "result").read_text()
        self.assertEqual(run.returncode == 0, result.startswith("DR-PROOF PASS"), result + run.stderr)
        self.assertEqual(result.count("\n"), 1)
        return result, run.stdout + run.stderr

    def test_pass(self):
        result, log = self.run_proof()
        self.assertIn("DR-PROOF PASS", result, log)
        self.assertIn("not-proven=flux-suspend-resume", result)

    def test_faults(self):
        faults = {
            "backup-fails": "backup",
            "flux-silent": "pause-survives-flux",
            "flux-drops-pause": "pause-survives-flux",
            "no-snapshot": "restore",
            "no-marker": "restore",
            "stays-paused": "restore",
            "empty-volume": "data",
            "damaged-file": "data",
            "live-data": "data",
            "flux-drops-marker": "marker-survives-flux",
            "flux-replaces-volume": "marker-survives-flux",
        }
        with ThreadPoolExecutor(4) as pool:
            runs = list(pool.map(self.run_proof, faults))
        for (fault, phase), (result, log) in zip(faults.items(), runs):
            with self.subTest(fault):
                self.assertIn(f"DR-PROOF FAIL phase={phase} ", result, log)

    def test_broken_script(self):
        for edit, phase in (
            (("flux suspend ks", "true ks"), "restore"),
            (('$DR_RESTORE_AS_OF != "$marker"', '$DR_RESTORE_AS_OF == "$marker"'), "refuses-second-restore"),
        ):
            with self.subTest(edit[0]):
                result, log = self.run_proof(script_edit=edit)
                self.assertIn(f"DR-PROOF FAIL phase={phase} ", result, log)

    def test_no_right_on_flux(self):
        rules = json.loads(subprocess.check_output(
            ["yq", "-o=json", 'select(.kind == "Role") | .rules', APP / "proof/rbac.yaml"], text=True))
        self.assertNotIn("kustomize.toolkit.fluxcd.io", {g for r in rules for g in r["apiGroups"]})
        self.assertNotIn("*", {v for r in rules for k in r.values() for v in k})
        self.assertNotIn("ClusterRole", (APP / "proof/rbac.yaml").read_text())


if __name__ == "__main__":
    unittest.main()
