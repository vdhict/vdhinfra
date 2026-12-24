"""Tests for the NFS admission policy (tsk-2026-12-21-137): kubernetes/main/apps/storage/nfs-admission.
Needs kustomize and PyYAML. The CEL expressions are only evaluated when the `celpy` module (cel-python) is installed;
otherwise those tests are skipped and the CEL has NOT been evaluated (the other tests check structure and the allow list).
Run: python3 -m unittest hack/ci/test_nfs_guard.py"""
import importlib.util
import re
import subprocess
import unittest
from pathlib import Path
from unittest import mock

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
    def test_enforced(self):
        docs = build()
        bindings = [d for d in docs if d['kind'] == 'ValidatingAdmissionPolicyBinding']
        policies = [d for d in docs if d['kind'] == 'ValidatingAdmissionPolicy']
        self.assertEqual(sorted(d['spec']['policyName'] for d in bindings),
                         sorted(d['metadata']['name'] for d in policies))
        self.assertEqual(len(policies), 2)
        for d in bindings:
            self.assertEqual(d['spec']['validationActions'], ['Deny'])
        for d in policies:
            self.assertEqual(d['spec']['failurePolicy'], 'Fail')

    def test_allow_list_equals_git_inventory(self):
        docs = {d['metadata']['name']: d for d in build() if d['kind'] == 'ValidatingAdmissionPolicy'}
        workloads, pvs = repo_inventory()
        self.assertEqual(listed(docs['nfs-guard-workloads'], 'allowed'), workloads)
        # a PV without a claimRef in git gets one from the PV controller when it binds, so the bound form is listed too
        bound = {f'minio-nfs|storage|{NFS_SERVER}|/volume1/minio'}
        self.assertEqual(listed(docs['nfs-guard-storage'], 'allowedPvs'), pvs | bound)

    def test_no_namespace_only_entries(self):
        for d in build():
            for v in d.get('spec', {}).get('variables', []):
                if v['name'] in ('allowed', 'allowedPvs'):
                    for entry in re.findall(r"'([^']+)'", v['expression']):
                        self.assertGreaterEqual(entry.count('|'), 2, entry)


def verdict(policy, obj, namespace=''):
    """True when every validation of the policy passes: the expressions from the manifest itself, in order."""
    env = celpy.Environment()
    cel = celpy.json_to_cel
    variables = celpy.celtypes.MapType()
    act = {'object': cel(obj), 'request': cel({'namespace': namespace}), 'variables': variables}

    def evaluate(expr):
        return env.program(env.compile(expr)).evaluate(act)
    for v in policy['spec'].get('variables', []):
        variables[celpy.celtypes.StringType(v['name'])] = evaluate(v['expression'])
    results = []
    for v in policy['spec']['validations']:
        ok = bool(evaluate(v['expression']))
        if not ok and 'messageExpression' in v:
            assert 'nfs-guard' in str(evaluate(v['messageExpression']))
        results.append(ok)
    return all(results)


@unittest.skipIf(celpy is None, 'celpy not installed: CEL not evaluated')
class Cel(unittest.TestCase):
    """Runs the real expressions with cel-python. That is not the API server: its type check is not covered."""

    def setUp(self):
        docs = {d['metadata']['name']: d for d in build() if d['kind'] == 'ValidatingAdmissionPolicy'}
        self.workloads, self.storage = docs['nfs-guard-workloads'], docs['nfs-guard-storage']

    def wrap(self, kind, spec):
        if kind == 'CronJob':
            spec = {'jobTemplate': {'spec': {'template': {'spec': spec}}}}
        elif kind != 'Pod':
            spec = {'template': {'spec': spec}}
        return {'kind': kind, 'metadata': {'name': 'x'}, 'spec': spec}

    def test_workloads(self):
        def nfs(server, path):
            return [{'name': 'a', 'emptyDir': {}}, {'name': 'b', 'nfs': {'server': server, 'path': path}}]
        cases = [
            ('media', nfs(NFS_SERVER, '/volume1/MULTIMEDIA'), True),
            ('home-automation', nfs('nas.vdh.lan', '/volume1/cluster/scrypted'), True),
            ('media', nfs(NFS_SERVER, '/volume1/MULTIMEDIA/MUSIC'), False),  # right path, wrong namespace
            ('media', nfs(NFS_SERVER, '/volume1/MULTIMEDIA/'), False),
            ('media', nfs(NFS_SERVER, '/volume1'), False),
            ('media', nfs('nas.vdh.lan', '/volume1/MULTIMEDIA'), False),  # server under another name
            ('default', nfs(NFS_SERVER, '/volume1/family-photos'), False),
            ('media', [{'name': 'c', 'csi': {'driver': 'nfs.csi.k8s.io'}}], False),
            ('media', [{'name': 'c', 'csi': {'driver': 'secrets-store.csi.k8s.io'}}], True),
            ('default', [{'name': 'c', 'persistentVolumeClaim': {'claimName': 'x'}}], True),
            ('default', [], True),
        ]
        for kind in ('Pod', 'Deployment', 'StatefulSet', 'DaemonSet', 'ReplicaSet', 'ReplicationController', 'Job',
                     'CronJob'):
            for ns, volumes, ok in cases:
                with self.subTest(kind=kind, ns=ns, volumes=volumes):
                    self.assertEqual(verdict(self.workloads, self.wrap(kind, {'volumes': volumes}), ns), ok)
            self.assertTrue(verdict(self.workloads, self.wrap(kind, {'containers': []}), 'default'))

    def test_storage(self):
        def pv(name, spec):
            return {'kind': 'PersistentVolume', 'metadata': {'name': name}, 'spec': spec}

        def nfs(path, ns=None):
            claim = {'claimRef': {'namespace': ns, 'name': 'c'}} if ns else {}
            return {'nfs': {'server': NFS_SERVER, 'path': path}, **claim}

        def sc(provisioner, **kw):
            return {'kind': 'StorageClass', 'metadata': {'name': 's'}, 'provisioner': provisioner, **kw}
        for obj, ok in [
            (pv('minio-nfs', nfs('/volume1/minio')), True),
            (pv('minio-nfs', nfs('/volume1/minio', 'storage')), True),  # after binding
            (pv('minio-nfs', nfs('/volume1/minio', 'default')), False),
            (pv('immich-library-nfs', nfs('/volume1/family-photos', 'photos')), True),
            (pv('immich-library-nfs', nfs('/volume1/family-photos')), False),
            (pv('other', nfs('/volume1/family-photos', 'photos')), False),
            (pv('c', {'csi': {'driver': 'nfs.csi.k8s.io'}}), False),
            (pv('c', {'csi': {'driver': 'rook-ceph.nfs.csi.ceph.com'}}), True),
            (pv('c', {'csi': {'driver': 'rook-ceph.rbd.csi.ceph.com'}}), True),
            (sc('nfs.csi.k8s.io'), False),
            (sc('example.com/x', parameters={'server': 'a'}), False),
            (sc('rook-ceph.nfs.csi.ceph.com', parameters={'clusterID': 'a'}), True),
            (sc('rook-ceph.rbd.csi.ceph.com'), True),
        ]:
            with self.subTest(obj=obj):
                self.assertEqual(verdict(self.storage, obj), ok)


# hack/ops/nfs-guard-count.py, the script that counts the hits before the rule may refuse anything
spec = importlib.util.spec_from_file_location('count', Path(__file__).resolve().parents[1] / 'ops/nfs-guard-count.py')
count = importlib.util.module_from_spec(spec)
spec.loader.exec_module(count)


def series(instance, values, action='audit'):
    return {'metric': {'instance': instance, 'policy': 'nfs-guard-workloads', 'enforcement_action': action},
            'values': [[t, str(v)] for t, v in values]}


KEY = ('a', 'nfs-guard-workloads', 'audit')


class Hits(unittest.TestCase):
    def test_old_value_is_not_a_hit_a_step_up_is(self):
        self.assertEqual(count.hits([series('a', [(50, 18), (150, 18)])], [], 100)[KEY], 0)
        self.assertEqual(count.hits([series('a', [(50, 18), (150, 20)])], [], 100)[KEY], 2)

    def test_new_series_counts_from_its_first_value(self):
        self.assertEqual(count.hits([series('a', [(150, 3), (450, 4)])], [], 100)[KEY], 4)

    def test_restart_counts_the_new_value_in_full(self):
        starts = [series('a', [(50, 10), (450, 400)])]
        self.assertEqual(count.hits([series('a', [(50, 2), (450, 5)])], starts, 100)[KEY], 5)
        self.assertEqual(count.hits([series('a', [(50, 7), (450, 1)])], [], 100)[KEY], 1)


class Verdict(unittest.TestCase):
    def run_main(self, hit_series, up_samples):
        window = 6000
        up = [{'metric': {'instance': i}, 'value': [0, str(n)]} for i, n in up_samples.items()]

        def prom(kind, query, *a):
            if kind == 'query':
                return up
            return hit_series if 'action="audit"' in query else []
        with mock.patch.object(count, 'prom', prom), mock.patch.object(count.time, 'time', lambda: 10000):
            return count.main(['--since', str(10000 - window)])

    def test_exit_codes(self):
        full = {'a': 100, 'b': 100, 'c': 100}
        self.assertEqual(self.run_main([], full), 0)
        self.assertEqual(self.run_main([series('a', [(5000, 1)])], full), 1)
        self.assertEqual(self.run_main([], {'a': 100, 'b': 100}), 2)          # a server missing
        self.assertEqual(self.run_main([], dict(full, c=50)), 2)              # half the window

    def test_no_prometheus_is_never_zero_hits(self):
        def boom(*a):
            raise RuntimeError('refused')
        with mock.patch.object(count, 'prom', boom):
            self.assertEqual(count.main(['--since', '1']), 2)

    def test_no_baseline_is_an_error(self):
        self.assertEqual(count.main(['--since', '0']), 2)
        self.assertLess(count.BASELINE, 2000000000)



if __name__ == '__main__':
    unittest.main()
