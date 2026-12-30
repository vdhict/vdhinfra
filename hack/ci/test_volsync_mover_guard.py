#!/usr/bin/env python3
"""mypka VolSync mover guard (mypka/boundary/app/volsync-mover-guard.yaml) and the mypka-volsync bucket Job
(storage/minio-mypka-bucket). Static checks always, CEL behaviour when `celpy` (cel-python) is importable.
Run: python3 hack/ci/test_volsync_mover_guard.py  (pip install cel-python pyyaml for the full run)."""
import os
import sys
import unittest

try:
    import yaml
except ImportError:
    if os.environ.get('CI'):
        raise
    print('SKIP: pyyaml not installed')
    sys.exit(0)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
GUARD = os.path.join(ROOT, 'kubernetes/main/apps/mypka/boundary/app/volsync-mover-guard.yaml')
BUCKET = os.path.join(ROOT, 'kubernetes/main/apps/storage/minio-mypka-bucket/app')
DOCS = [d for d in yaml.safe_load_all(open(GUARD)) if d]
POLICIES = {d['metadata']['name']: d for d in DOCS if d['kind'] == 'ValidatingAdmissionPolicy'}
BINDINGS = {d['metadata']['name']: d for d in DOCS if d['kind'] == 'ValidatingAdmissionPolicyBinding'}
VOLSYNC = 'system:serviceaccount:storage:volsync'
JOBCTL = 'system:serviceaccount:kube-system:job-controller'
TENANT = 'system:serviceaccount:mypka:ortho'
ROLE = 'vdhinfra.io/role'


class Static(unittest.TestCase):
    def test_both_policies_bound_deny_in_mypka_only(self):
        self.assertEqual(sorted(POLICIES), ['mypka-volsync-mover-jobs', 'mypka-volsync-mover-pods'])
        for name, binding in BINDINGS.items():
            self.assertEqual(binding['spec']['policyName'], name)
            self.assertEqual(binding['spec']['validationActions'], ['Deny'])
            self.assertEqual(binding['spec']['matchResources']['namespaceSelector']['matchLabels'], {'kubernetes.io/metadata.name': 'mypka'})
            self.assertEqual(POLICIES[name]['spec']['failurePolicy'], 'Fail')

    def test_only_create(self):
        for policy in POLICIES.values():
            self.assertEqual(policy['spec']['matchConstraints']['resourceRules'][0]['operations'], ['CREATE'])

    def test_bucket_script_keeps_current_versions(self):
        script = open(os.path.join(BUCKET, 'bucket.sh')).read()
        self.assertIn('version enable', script)
        self.assertIn('--noncurrent-expire-days', script)
        self.assertIn('DAYS=14', script)
        self.assertNotIn('--expire-days', script.replace('--noncurrent-expire-days', ''))
        self.assertNotIn('set -x', script)

    def test_bucket_job_reads_root_key_by_key(self):
        job = yaml.safe_load(open(os.path.join(BUCKET, 'job.yaml')))
        env = job['spec']['template']['spec']['containers'][0]['env']
        refs = [e['valueFrom']['secretKeyRef'] for e in env if 'valueFrom' in e]
        self.assertEqual(sorted(r['key'] for r in refs), ['MINIO_ROOT_PASSWORD', 'MINIO_ROOT_USER'])
        self.assertEqual({r['name'] for r in refs}, {'minio-secret'})
        self.assertNotIn('envFrom', job['spec']['template']['spec']['containers'][0])


try:
    import celpy
except ImportError:
    celpy = None


def pod(labels=None, secret_vol=None, env_from=None, secret_key_ref=None, init_env_from=None):
    spec = {'containers': [{'name': 'm', 'image': 'x'}]}
    if secret_vol:
        spec['volumes'] = [{'name': 'v', 'secret': {'secretName': secret_vol}}]
    if env_from:
        spec['containers'][0]['envFrom'] = [{'secretRef': {'name': env_from}}]
    if secret_key_ref:
        spec['containers'][0]['env'] = [{'name': 'K', 'valueFrom': {'secretKeyRef': {'name': secret_key_ref, 'key': 'k'}}}]
    if init_env_from:
        spec['initContainers'] = [{'name': 'i', 'image': 'x', 'envFrom': [{'secretRef': {'name': init_env_from}}]}]
    return {'metadata': {'name': 'p', 'labels': labels or {}}, 'spec': spec}


def job(**kw):
    p = pod(**kw)
    return {'metadata': {'name': 'j'}, 'spec': {'template': p}}


@unittest.skipIf(celpy is None and not os.environ.get('CI'), 'cel-python not installed: static checks only')
class Behaviour(unittest.TestCase):
    def allowed(self, policy, obj, user, groups=()):
        env = celpy.Environment()
        spec = POLICIES[policy]['spec']
        request = {'userInfo': {'username': user, 'groups': list(groups)}}
        ctx = {'object': celpy.json_to_cel(obj), 'request': celpy.json_to_cel(request)}
        variables = {}
        for var in spec['variables']:
            value = env.program(env.compile(' '.join(var['expression'].split()))).evaluate({**ctx, 'variables': celpy.json_to_cel(variables)})
            variables[var['name']] = value
            variables = {k: (bool(v) if isinstance(v, celpy.celtypes.BoolType) else v) for k, v in variables.items()}
        ctx['variables'] = celpy.json_to_cel({k: (bool(v) if isinstance(v, celpy.celtypes.BoolType) else [dict(c) for c in v] if isinstance(v, list) else v) for k, v in variables.items()})
        return bool(env.program(env.compile(' '.join(spec['validations'][0]['expression'].split()))).evaluate(ctx))

    P, J = 'mypka-volsync-mover-pods', 'mypka-volsync-mover-jobs'

    def test_plain_tenant_pod_allowed(self):
        self.assertTrue(self.allowed(self.P, pod(), TENANT))
        self.assertTrue(self.allowed(self.J, job(), TENANT))

    def test_mover_pod_from_job_controller_allowed(self):
        self.assertTrue(self.allowed(self.P, pod({ROLE: 'tenant-volsync-mover'}, env_from='ortho-volsync-secret'), JOBCTL))

    def test_tenant_claiming_label_denied(self):
        self.assertFalse(self.allowed(self.P, pod({ROLE: 'tenant-volsync-mover'}), TENANT))

    def test_tenant_deployment_with_label_denied(self):
        self.assertFalse(self.allowed(self.P, pod({ROLE: 'tenant-volsync-mover'}), 'system:serviceaccount:kube-system:replicaset-controller'))

    def test_mounting_backup_secret_without_label_denied(self):
        for kw in ({'secret_vol': 'ortho-volsync-secret'}, {'env_from': 'ortho-volsync-secret'},
                   {'secret_key_ref': 'ortho-volsync-secret'}, {'init_env_from': 'ortho-volsync-secret'}):
            self.assertFalse(self.allowed(self.P, pod(**kw), TENANT), kw)
            self.assertFalse(self.allowed(self.P, pod(**kw), JOBCTL), kw)

    def test_other_secrets_allowed(self):
        self.assertTrue(self.allowed(self.P, pod(secret_vol='ortho-tls', env_from='ortho-env'), TENANT))

    def test_admin_exempt(self):
        self.assertTrue(self.allowed(self.P, pod(secret_vol='ortho-volsync-secret'), 'sander', ['system:masters']))

    def test_job_only_from_volsync(self):
        mover = job(labels={ROLE: 'tenant-volsync-mover'}, env_from='ortho-volsync-secret')
        self.assertTrue(self.allowed(self.J, mover, VOLSYNC))
        self.assertFalse(self.allowed(self.J, mover, TENANT))
        self.assertFalse(self.allowed(self.J, job(env_from='ortho-volsync-secret'), TENANT))
        self.assertFalse(self.allowed(self.J, job(labels={ROLE: 'tenant-volsync-mover'}), 'system:serviceaccount:kube-system:cronjob-controller'))


if __name__ == '__main__':
    unittest.main()
