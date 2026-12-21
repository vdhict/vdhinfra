"""Tests for the NFS admission policy (tsk-2026-12-21-137): kubernetes/main/apps/storage/nfs-admission.
Needs kustomize and PyYAML. The CEL expressions are only evaluated when the `celpy` module (cel-python) is installed;
otherwise those tests are skipped and the CEL has NOT been evaluated (the other tests check structure and the allow list).
Run: python3 -m unittest hack/ci/test_nfs_guard.py"""
import re
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
APPS = ROOT / 'kubernetes/main/apps'
POLICY_DIR = APPS / 'storage/nfs-admission/app'
NFS_SERVER = '172.16.2.246'  # cluster-settings NFS_SERVER, what ${NFS_SERVER} becomes
try:
    import celpy
except ImportError:
    celpy = None


def build():
    out = subprocess.run(['kustomize', 'build', str(POLICY_DIR)], check=True, capture_output=True, text=True).stdout
    return [d for d in yaml.safe_load_all(out.replace('${NFS_SERVER}', NFS_SERVER)) if d]


def listed(policy, name):
    """The quoted strings of a policy variable that is a list literal."""
    expr = next(v['expression'] for v in policy['spec']['variables'] if v['name'] == name)
    return set(re.findall(r"'([^']+\|[^']+)'", expr))


def repo_inventory():
    """Every NFS use found in git-tracked manifests: workload keys namespace|server|path and PV keys."""
    workloads, pvs = set(), set()
    for f in APPS.rglob('*.yaml'):
        if f.name.endswith('.sops.yaml') or POLICY_DIR in f.parents:
            continue
        text = f.read_text().replace('${NFS_SERVER}', NFS_SERVER)
        if 'nfs' not in text:
            continue
        for doc in (d for d in yaml.safe_load_all(text) if isinstance(d, dict)):
            if doc.get('kind') == 'PersistentVolume' and 'nfs' in doc.get('spec', {}):
                spec = doc['spec']
                claim = spec.get('claimRef', {}).get('namespace', '-')
                pvs.add(f"{doc['metadata']['name']}|{claim}|{spec['nfs']['server']}|{spec['nfs']['path']}")
            if doc.get('kind') == 'HelmRelease':
                persistence = doc.get('spec', {}).get('values', {}).get('persistence', {})
                for p in persistence.values():
                    if isinstance(p, dict) and p.get('type') == 'nfs':
                        ns = f.relative_to(APPS).parts[0]  # directory = targetNamespace for every app that uses NFS
                        workloads.add(f"{ns}|{p['server']}|{p['path']}")
    return workloads, pvs


class Structure(unittest.TestCase):
    def test_audit_only(self):
        for d in build():
            if d['kind'] == 'ValidatingAdmissionPolicyBinding':
                self.assertEqual(d['spec']['validationActions'], ['Audit', 'Warn'])
            if d['kind'] == 'ValidatingAdmissionPolicy':
                self.assertEqual(d['spec']['failurePolicy'], 'Ignore')

    def test_allow_list_equals_git_inventory(self):
        docs = {d['metadata']['name']: d for d in build() if d['kind'] == 'ValidatingAdmissionPolicy'}
        workloads, pvs = repo_inventory()
        self.assertEqual(listed(docs['nfs-guard-workloads'], 'allowed'), workloads)
        self.assertEqual(listed(docs['nfs-guard-storage'], 'allowedPvs'), pvs)

    def test_no_namespace_only_entries(self):
        for d in build():
            for v in d.get('spec', {}).get('variables', []):
                if v['name'] in ('allowed', 'allowedPvs'):
                    for entry in re.findall(r"'([^']+)'", v['expression']):
                        self.assertGreaterEqual(entry.count('|'), 2, entry)


@unittest.skipIf(celpy is None, 'celpy not installed: CEL not evaluated')
class Cel(unittest.TestCase):
    """Runs refused and allowed manifests through the workload expressions with cel-python (kubernetes functions such
    as startsWith/contains/filter are standard CEL, so the library is enough)."""

    def evaluate(self, expr, activation):
        env = celpy.Environment()
        return env.program(env.compile(expr)).evaluate(celpy.json_to_cel(activation))

    def test_refused_and_allowed_pod(self):
        policy = next(d for d in build() if d['metadata']['name'] == 'nfs-guard-workloads')
        allowed = sorted(listed(policy, 'allowed'))
        refused = "variables.volumes.filter(v, has(v.nfs) && !((request.namespace + '|' + v.nfs.server + '|' + v.nfs.path) in variables.allowed))"

        def run(ns, server, path):
            act = {'request': {'namespace': ns},
                   'variables': {'allowed': allowed, 'volumes': [{'nfs': {'server': server, 'path': path}}]}}
            return len(self.evaluate(refused, act))
        self.assertEqual(run('media', NFS_SERVER, '/volume1/MULTIMEDIA/CalibreBooks'), 0)
        self.assertEqual(run('media', NFS_SERVER, '/volume1/MULTIMEDIA/MUSIC'), 1)  # right path, wrong namespace
        self.assertEqual(run('default', NFS_SERVER, '/volume1/family-photos'), 1)


if __name__ == '__main__':
    unittest.main()
