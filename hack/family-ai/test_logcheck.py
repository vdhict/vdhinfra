"""Hermes log scrub startup checks and profile wiring."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

HERMES = Path(__file__).resolve().parents[2] / "kubernetes/main/apps/family-ai/hermes"
BASE = HERMES / "base"
V023 = HERMES / "components/logscrub-v023"


def run_check(source, args=(BASE / "logcheck.py",)):
    with tempfile.TemporaryDirectory() as tmp:
        if source is not None:
            (Path(tmp) / "sitecustomize.py").write_text(source)
        return subprocess.run(
            [sys.executable, *args],
            env={"PYTHONPATH": tmp, "PYTHONNOUSERSITE": "1"},
            capture_output=True, text=True, timeout=10,
        )


class LogCheck(unittest.TestCase):
    def test_real_scrubs(self):
        for directory in (BASE, V023):
            with self.subTest(directory=directory):
                result = run_check((directory / "logscrub_sitecustomize.py").read_text())
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "logcheck: ok\n")
                self.assertEqual(result.stderr, "")

    def test_scrub_install_streams(self):
        probe = ("-c", "import os; os.write(1, b'continued')")
        for directory in (BASE, V023):
            scrub = (directory / "logscrub_sitecustomize.py").read_text()
            for stream in ("stdout", "stderr"):
                with self.subTest(directory=directory, stream=stream):
                    result = run_check(f"""
import sys
class ReadOnlyStream:
    __slots__ = ()
    write = sys.{stream}.write
    flush = sys.{stream}.flush
sys.{stream} = ReadOnlyStream()
""" + scrub, probe)
                    self.assertEqual(result.returncode, 78, result.stderr)
                    self.assertEqual(result.stderr, "logscrub: install failed\n")
                    self.assertEqual(result.stdout, "")
            with self.subTest(directory=directory, stdout=None):
                result = run_check("import sys\nsys.stdout = None\n" + scrub, probe)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "continued")
                self.assertEqual(result.stderr, "")

    def assert_rejected(self, source, reason="logcheck:"):
        result = run_check(source)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn(reason, result.stderr)
        self.assertNotIn("hermes-logcheck-dummy", result.stderr)

    def test_missing_or_broken_scrub(self):
        for source in (None, "", "def broken(", "raise RuntimeError('broken')"):
            with self.subTest(source=source):
                self.assert_rejected(source)

    def test_import_must_finish_even_if_hooks_were_installed(self):
        scrub = (BASE / "logscrub_sitecustomize.py").read_text()
        self.assert_rejected(scrub + "\nraise RuntimeError('broken')\n", "sitecustomize did not load")

    def test_each_stream_must_be_wrapped(self):
        scrub = (BASE / "logscrub_sitecustomize.py").read_text()
        for stream in ("stdout", "stderr"):
            with self.subTest(stream=stream):
                self.assert_rejected(scrub + f"\ndel sys.{stream}.write\n", f"{stream} wrapper missing")

    def test_each_wrapper_must_redact(self):
        scrub = (BASE / "logscrub_sitecustomize.py").read_text()
        for stream in ("stdout", "stderr"):
            with self.subTest(stream=stream):
                self.assert_rejected(scrub + f"""
def scrubbed(text):
    return type(sys.{stream}).write(sys.{stream}, text)
sys.{stream}.write = scrubbed
""", f"{stream} not redacted")

    def test_factory_must_redact(self):
        scrub = (BASE / "logscrub_sitecustomize.py").read_text()
        self.assert_rejected(scrub + "\n_redact = lambda text: text\n", "message not redacted")

    def test_factory_exception_is_private(self):
        result = run_check("""
import logging
def broken(*args):
    raise ValueError("private text")
logging.setLogRecordFactory(broken)
""")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr, "logcheck: record check failed\n")
        self.assertEqual(result.stdout, "")


def deployment_patches(kustomization):
    for patch in kustomization["patches"]:
        if patch["target"]["kind"] == "Deployment":
            yield yaml.safe_load(patch["patch"])


class Manifests(unittest.TestCase):
    def test_base(self):
        deployment = yaml.safe_load((BASE / "deployment.yaml").read_text())
        spec = deployment["spec"]["template"]["spec"]
        init = spec["initContainers"]
        self.assertEqual([c["name"] for c in init], ["seed-once", "logcheck"])
        check = init[1]
        self.assertEqual(check["image"], spec["containers"][0]["image"])
        self.assertEqual(check["command"], ["/opt/hermes/.venv/bin/python", "/logcheck/logcheck.py"])
        self.assertNotIn("envFrom", check)
        self.assertEqual(check["env"], [{"name": "PYTHONPATH", "value": "/opt/family-ai-py"}])
        self.assertEqual(check["volumeMounts"], [
            {"name": "logscrub", "mountPath": "/opt/family-ai-py", "readOnly": True},
            {"name": "logcheck", "mountPath": "/logcheck", "readOnly": True},
        ])

    def test_v023(self):
        component = yaml.safe_load((V023 / "kustomization.yaml").read_text())
        patch, = deployment_patches(component)
        spec = patch["spec"]["template"]["spec"]
        init = spec["initContainers"]
        self.assertEqual([c["name"] for c in init], ["fix-owner", "seed-once", "logcheck"])
        check = init[2]
        self.assertIn(":v0.23.6@sha256:", check["image"])
        self.assertEqual(check["env"], [{"name": "PYTHONPATH", "$patch": "delete"}])
        mount = {"name": "logscrub", "readOnly": True, "subPath": "sitecustomize.py",
                 "mountPath": "/opt/hermes/.venv/lib/python3.14/site-packages/sitecustomize.py"}
        self.assertIn(mount, check["volumeMounts"])
        self.assertIn(mount, spec["containers"][0]["volumeMounts"])
        for profile in ("profiel-1", "profiel-4", "profiel-test", "profiel-test-kind"):
            with self.subTest(profile=profile):
                config = yaml.safe_load((HERMES / profile / "kustomization.yaml").read_text())
                self.assertIn("../components/logscrub-v023", config["components"])
                images = [op["value"] for patch in deployment_patches(config) if isinstance(patch, list)
                          for op in patch if op["path"] == "/spec/template/spec/containers/0/image"]
                self.assertEqual(images, [check["image"]])


if __name__ == "__main__":
    unittest.main()
