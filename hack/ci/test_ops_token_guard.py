"""Tests for the devtenant-ops-token-guard admission policy (tsk-2026-12-21-139).
Runs the expressions from the manifest itself with cel-python; skipped when `celpy` is not installed. That is not the
API server: its type check and cost budget are not covered.
Run: python3 -m unittest hack/ci/test_ops_token_guard.py"""
import copy
import unittest
from pathlib import Path

import yaml

try:
    import celpy
except ImportError:
    celpy = None

POLICY = Path(__file__).resolve().parents[2] / 'kubernetes/main/apps/devtenant/admission/app/ops-token-guard.yaml'
SA = 'system:serviceaccount:'
GC = SA + 'kube-system:generic-garbage-collector'
TOKENS = ('devtenant-ops-write-token', 'atlas-devtenant-build-key')


def job(secret=TOKENS[0], deleted=False, finalizers=()):
    meta = {'name': 'x', 'finalizers': list(finalizers)}
    if deleted:
        meta['deletionTimestamp'] = '2026-12-21T00:00:00Z'
    pod = {'containers': [{'name': 'c', 'image': 'a'}],
           'volumes': [{'name': 'v', 'secret': {'secretName': secret}}]}
    return {'kind': 'Job', 'metadata': meta, 'spec': {'template': {'spec': pod}}}


def pod(**kw):
    j = job(**kw)
    return {'kind': 'Pod', 'metadata': j['metadata'], 'spec': j['spec']['template']['spec']}


def cronjob(**kw):
    j = job(**kw)
    return {'kind': 'CronJob', 'metadata': j['metadata'], 'spec': {'jobTemplate': {'spec': j['spec']}}}


@unittest.skipIf(celpy is None, 'celpy not installed: CEL not evaluated')
class Guard(unittest.TestCase):
    def setUp(self):
        docs = [d for d in yaml.safe_load_all(POLICY.read_text()) if d]
        self.spec = next(d for d in docs if d['kind'] == 'ValidatingAdmissionPolicy')['spec']

    def allowed(self, user, new, old=None):
        env, cel = celpy.Environment(), celpy.json_to_cel
        variables = celpy.celtypes.MapType()
        act = {'object': cel(new), 'oldObject': cel(old), 'variables': variables,
               'request': cel({'operation': 'CREATE' if old is None else 'UPDATE', 'userInfo': {'username': user}})}

        def ev(expr):
            return env.program(env.compile(expr)).evaluate(act)
        if not all(bool(ev(c['expression'])) for c in self.spec['matchConditions']):
            return True  # the policy does not apply to this request
        for v in self.spec['variables']:
            variables[celpy.celtypes.StringType(v['name'])] = ev(v['expression'])
        return all(bool(ev(v['expression'])) for v in self.spec['validations'])

    def test_collector_may_finish_a_delete(self):
        for make in (job, pod, cronjob):
            for token in TOKENS:
                with self.subTest(kind=make.__name__, token=token):
                    old = make(secret=token, deleted=True, finalizers=['foregroundDeletion'])
                    self.assertTrue(self.allowed(GC, make(secret=token, deleted=True), old))

    def test_collector_gets_nothing_else(self):
        for make in (job, pod, cronjob):
            with self.subTest(kind=make.__name__):
                self.assertFalse(self.allowed(GC, make()))  # create
                self.assertFalse(self.allowed(GC, make(deleted=True)))  # create that claims to be deleted
                self.assertFalse(self.allowed(GC, make(), make()))  # update of a live object
                self.assertFalse(self.allowed(GC, make(deleted=True), make()))  # only the new object claims a delete
                other = make(secret='harmless', deleted=True)
                self.assertFalse(self.allowed(GC, make(deleted=True), other))  # adds the reference while deleting
                changed = make(deleted=True)
                self.containers(changed)[0]['image'] = 'b'
                self.assertFalse(self.allowed(GC, changed, make(deleted=True)))  # same secret, other image

    @staticmethod
    def containers(obj):
        spec = obj['spec']
        spec = spec.get('jobTemplate', {}).get('spec', spec)
        return spec.get('template', {}).get('spec', spec)['containers']

    def test_every_way_to_reference_the_secret(self):
        n = TOKENS[1]
        env = {'env': [{'name': 'A', 'valueFrom': {'secretKeyRef': {'name': n, 'key': 'k'}}}]}
        env_from = {'envFrom': [{'secretRef': {'name': n}}]}
        c = {'name': 'c', 'image': 'a'}
        specs = {
            'env': {'containers': [{**c, **env}]},
            'envFrom': {'containers': [{**c, **env_from}]},
            'initContainers': {'containers': [c], 'initContainers': [{**c, **env}]},
            'projected': {'containers': [c], 'volumes': [
                {'name': 'v', 'projected': {'sources': [{'secret': {'name': n}}]}}]},
            'csi': {'containers': [c], 'volumes': [
                {'name': 'v', 'csi': {'driver': 'd', 'nodePublishSecretRef': {'name': n}}}]},
            'imagePullSecrets': {'containers': [c], 'imagePullSecrets': [{'name': n}]},
        }
        for how, spec in specs.items():
            new = {'kind': 'Pod', 'metadata': {'name': 'x'}, 'spec': spec}
            gone = {**new, 'metadata': {'name': 'x', 'deletionTimestamp': '2026-12-21T00:00:00Z'}}
            with self.subTest(how=how):
                self.assertFalse(self.allowed(SA + 'devtenant-build:mack-dev', new))
                self.assertFalse(self.allowed(GC, new))
                self.assertTrue(self.allowed(GC, gone, gone))

    def test_others_stay_denied_on_an_object_being_deleted(self):
        for user in (SA + 'devtenant-build:mack-dev', SA + 'kube-system:generic-garbage-collector2',
                     SA + 'devtenant-build:generic-garbage-collector', SA + 'kube-system:ttl-after-finished-controller'):
            with self.subTest(user=user):
                old = job(deleted=True, finalizers=['foregroundDeletion'])
                self.assertFalse(self.allowed(user, job(deleted=True), copy.deepcopy(old)))
                self.assertFalse(self.allowed(user, job()))

    def test_what_already_worked(self):
        for user in (SA + 'kube-system:cronjob-controller', SA + 'kube-system:job-controller',
                     SA + 'flux-system:kustomize-controller', 'admin'):
            self.assertTrue(self.allowed(user, job()))
        self.assertTrue(self.allowed(SA + 'devtenant-build:mack-dev', job(secret='harmless')))


if __name__ == '__main__':
    unittest.main()
