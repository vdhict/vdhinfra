"""Tests for flux-substitute-check.py on a small fake repo. Needs flux and kustomize, like the check itself.
Run: python3 -m unittest hack/ci/test_flux_substitute_check.py"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECK = Path(__file__).with_name('flux-substitute-check.py')
CM = """apiVersion: v1
kind: ConfigMap
metadata:
  name: {name}
  namespace: demo
{extra}data:
  run.sh: |
    {line}
"""
ANNOTATED = "  annotations:\n    kustomize.toolkit.fluxcd.io/substitute: disabled\n"
KS = """apiVersion: kustomize.toolkit.fluxcd.io/v1
kind: Kustomization
metadata:
  name: child
  namespace: flux-system
{labels}spec:
  path: ./kubernetes/main/apps/demo/child/app
  sourceRef: {{kind: GitRepository, name: {source}}}
{post}"""


class SubstituteCheck(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.put('kubernetes/main/cluster/cluster-settings.yaml', 'data:\n  TIMEZONE: Europe/Amsterdam\n')
        self.put('kubernetes/main/cluster/cluster-secrets.sops.yaml', 'stringData:\n  SECRET_DOMAIN: ENC[x]\nsops: {}\n')
        self.put('kubernetes/main/apps/demo/kustomization.yaml', 'resources: [cm.yaml, child/install.yaml]\n')
        self.put('kubernetes/main/apps/demo/child/app/kustomization.yaml', 'resources: [cm.yaml]\n')
        self.parent('echo hello')
        self.child('echo hello')
        self.install()

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def parent(self, line, extra=''):
        self.put('kubernetes/main/apps/demo/cm.yaml', CM.format(name='direct', line=line, extra=extra))

    def child(self, line, extra=''):
        self.put('kubernetes/main/apps/demo/child/app/cm.yaml', CM.format(name='inner', line=line, extra=extra))

    def install(self, post='', labels='', source='flux-system'):
        self.put('kubernetes/main/apps/demo/child/install.yaml', KS.format(post=post, labels=labels, source=source))

    def run_check(self):
        run = subprocess.run([sys.executable, str(CHECK), str(self.root)], capture_output=True, text=True)
        return run.returncode, run.stdout + run.stderr

    def test_clean(self):
        rc, out = self.run_check()
        self.assertEqual(rc, 0, out)
        self.assertIn('1 app groups and 1 Kustomizations checked', out)

    def test_shell_expansion_directly_under_cluster_apps(self):
        """The case of 2026-12-21 (6bff8aa9)."""
        self.parent('n=${s#seed}')
        rc, out = self.run_check()
        self.assertEqual(rc, 1, out)
        self.assertIn('cluster-apps (demo): ConfigMap demo/direct', out)

    def test_annotation_switches_it_off(self):
        self.parent('n=${s#seed}', ANNOTATED)
        self.child('n=${s#seed}', ANNOTATED)
        self.assertEqual(self.run_check()[0], 0)

    def test_unknown_variable_in_child(self):
        self.child('echo ${NOBODY_KNOWS}')
        rc, out = self.run_check()
        self.assertEqual(rc, 1, out)
        self.assertIn('ConfigMap demo/inner', out)

    def test_known_names_and_defaults_pass(self):
        self.child('echo ${TIMEZONE} ${SECRET_DOMAIN} ${APP} ${SIZE:=1Gi} $${LITERAL}')
        self.install(post='  postBuild: {substitute: {APP: demo}}\n')
        rc, out = self.run_check()
        self.assertEqual(rc, 0, out)

    def test_child_name_is_not_known_in_the_parent(self):
        self.parent('echo ${APP}')
        self.install(post='  postBuild: {substitute: {APP: demo}}\n')
        self.assertEqual(self.run_check()[0], 1)

    def test_tenant_without_postbuild_is_not_substituted(self):
        self.child('n=${s#seed}')
        self.install(labels='  labels: {vdhinfra.io/tenant: mypka}\n')
        self.assertEqual(self.run_check()[0], 0)

    def test_environment_of_the_caller_does_not_help(self):
        self.child('echo ${HOSTNAME_OF_RUNNER}')
        run = subprocess.run([sys.executable, str(CHECK), str(self.root)], capture_output=True, text=True,
                             env={**__import__('os').environ, 'HOSTNAME_OF_RUNNER': 'x'})
        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)

    def test_broken_build_is_not_a_pass(self):
        self.put('kubernetes/main/apps/demo/child/app/kustomization.yaml', 'resources: [gone.yaml]\n')
        self.assertEqual(self.run_check()[0], 2)

    def test_nothing_checked_is_not_a_pass(self):
        self.install(source='elsewhere')
        self.assertEqual(self.run_check()[0], 2)


if __name__ == '__main__':
    unittest.main()
