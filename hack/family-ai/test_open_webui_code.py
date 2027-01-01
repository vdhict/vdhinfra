#!/usr/bin/env python3
"""CI entry point for all family-ai tests.

The PR workflow runs only this file, so it discovers the other tests recursively.
Each runs in its own directory and process to keep local imports isolated.

Open WebUI guard (tsk-2026-12-22-123)

Two things must hold for Open WebUI, or Python in the chat can leave its fence:
1. ENABLE_PYODIDE_FILE_PERSISTENCE is "true". Only then does code run in the Web Worker that carries the CSP from the
   HTTPRoutes; otherwise it runs in a srcdoc iframe that no header binds. Required always, not only while the env flags
   say "on": the admin setting in the database can switch code running on whatever the manifest says.
2. The image is the one the exact file list in the route header was made for. File names carry a build hash.
   After an upgrade: rebuild the list in route/httproute*.yaml, update HEADER_IMAGE here, and run the smoke test
   eval/rooktest-code.py from family-ai-cluster.
"""
import pathlib
import re
import subprocess
import sys
import unittest

import yaml

HEADER_IMAGE = "ghcr.io/open-webui/open-webui:v0.11.4@sha256:9591b13f13843c7721c2b8eaf7382846c81b3ffe126526d1888d1fed50c6a33f"
REPOSITORY = "ghcr.io/open-webui/open-webui"
FLAG = "ENABLE_PYODIDE_FILE_PERSISTENCE"
MANIFEST = pathlib.Path(__file__).resolve().parents[2] / "kubernetes/main/apps/family-ai/open-webui/app/deployment.yaml"


def problems(text):
    found, seen = [], 0
    for doc in yaml.safe_load_all(text):
        if not doc or doc.get("kind") != "Deployment":
            continue
        spec = doc["spec"]["template"]["spec"]
        for c in spec.get("initContainers", []) + spec["containers"]:
            if not c.get("image", "").startswith(REPOSITORY):
                continue
            if c["image"] != HEADER_IMAGE:
                found.append(f"{c['name']}: image differs from the one the header file list was made for")
            if c["name"] == "app":
                seen += 1
                env = {e["name"]: e.get("value") for e in c.get("env", [])}
                if str(env.get(FLAG, "")).lower() != "true":
                    found.append(f"app: {FLAG} is not \"true\"")
    if seen != 1:
        found.append(f"expected one Open WebUI app container, found {seen}")
    return found


def sample(image=HEADER_IMAGE, flag="true"):
    env = [] if flag is None else [{"name": FLAG, "value": flag}]
    return yaml.safe_dump({"kind": "Deployment", "spec": {"template": {"spec": {
        "containers": [{"name": "app", "image": image, "env": env}]}}}})


class Guard(unittest.TestCase):
    def test_good_sample_is_quiet(self):
        self.assertEqual(problems(sample()), [])

    def test_flag_false_or_missing_fires(self):
        for flag in ("false", None):
            self.assertEqual(len(problems(sample(flag=flag))), 1, flag)

    def test_other_version_or_digest_fires(self):
        self.assertEqual(len(problems(sample(image=HEADER_IMAGE.replace("v0.11.4", "v0.11.5")))), 1)
        self.assertEqual(len(problems(sample(image=HEADER_IMAGE[:-1] + "0"))), 1)

    def test_no_container_fires(self):
        self.assertEqual(len(problems("kind: Service")), 1)

    def test_repository_manifest(self):
        self.assertEqual(problems(MANIFEST.read_text()), [])


class FamilyAI(unittest.TestCase):
    def test_other_files(self):
        here = pathlib.Path(__file__).resolve()
        root = here.parent
        files = sorted(p for p in root.rglob("test_*.py") if p.is_file() and p.resolve() != here)
        for path in files:
            with self.subTest(file=str(path.relative_to(root))):
                try:
                    result = subprocess.run(
                        [sys.executable, "-B", "-m", "unittest", path.stem],
                        cwd=path.parent, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300,
                    )
                except subprocess.TimeoutExpired as exc:
                    self.fail(f"Timed out after 300s\n{(exc.output or b'')[-4000:].decode(errors='replace')}")
                tail = result.stdout[-4000:].decode(errors="replace")
                self.assertEqual(result.returncode, 0, tail)
                if not re.search(rb"(?m)^Ran [1-9]\d* tests?\b", result.stdout):
                    self.fail(f"No tests reported\n{tail}")
        self.assertIn(root / "test_check_pins.py", files)


if __name__ == "__main__":
    unittest.main()
