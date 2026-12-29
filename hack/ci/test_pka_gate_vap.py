#!/usr/bin/env python3
"""pka-gate-restart-only (ha-twin/pka-gate-rbac.yaml): static checks always, CEL behaviour when `celpy` (cel-python) is importable.

The CEL policy limits what the gate's ServiceAccount may change with `patch` on the ha-twin Deployment: only the pod template
annotation kubectl.kubernetes.io/restartedAt. Run: python3 hack/ci/test_pka_gate_vap.py  (pip install cel-python pyyaml for the full run)."""
import copy
import os
import sys
import unittest

try:
    import yaml
except ImportError:  # CI image without pyyaml: nothing to parse with
    if os.environ.get('CI'):
        raise  # in CI a missing parser must fail the build, not skip it
    print('SKIP: pyyaml not installed')
    sys.exit(0)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FILE = os.path.join(ROOT, 'kubernetes/main/apps/ha-twin/pka-gate-rbac.yaml')
DOCS = [d for d in yaml.safe_load_all(open(FILE)) if d]
BY_KIND = {d['kind']: d for d in DOCS}
POLICY, BINDING, ROLE = (BY_KIND[k] for k in ('ValidatingAdmissionPolicy', 'ValidatingAdmissionPolicyBinding', 'Role'))
KEY = 'kubectl.kubernetes.io/restartedAt'


def base():
    return {
        'metadata': {'name': 'ha-twin', 'namespace': 'ha-twin', 'labels': {'app': 'ha-twin'}, 'annotations': {'deployment.kubernetes.io/revision': '3'}},
        'spec': {
            'replicas': 1, 'selector': {'matchLabels': {'app': 'ha-twin'}}, 'strategy': {'type': 'Recreate'},
            'revisionHistoryLimit': 10, 'progressDeadlineSeconds': 600,
            'template': {'metadata': {'labels': {'app': 'ha-twin'}, 'annotations': {'x/keep': '1'}},
                         'spec': {'serviceAccountName': 'ha-twin', 'containers': [{'name': 'ha', 'image': 'ha:1', 'command': ['run']}]}},
        },
    }


class Static(unittest.TestCase):
    def test_role_is_one_deployment_get_patch(self):
        self.assertEqual(len(ROLE['rules']), 1)
        rule = ROLE['rules'][0]
        self.assertEqual((rule['resources'], rule['resourceNames'], sorted(rule['verbs'])), (['deployments'], ['ha-twin'], ['get', 'patch']))

    def test_policy_scope(self):
        spec = POLICY['spec']
        self.assertEqual(spec['failurePolicy'], 'Fail')
        rule = spec['matchConstraints']['resourceRules'][0]
        self.assertEqual((rule['resources'], rule['operations']), (['deployments'], ['UPDATE']))
        self.assertIn("system:serviceaccount:ha-twin:pka-gate", spec['matchConditions'][0]['expression'])

    def test_binding_denies_in_ha_twin_only(self):
        spec = BINDING['spec']
        self.assertEqual(spec['policyName'], POLICY['metadata']['name'])
        self.assertEqual(spec['validationActions'], ['Deny'])
        self.assertEqual(spec['matchResources']['namespaceSelector']['matchLabels'], {'kubernetes.io/metadata.name': 'ha-twin'})


try:
    import celpy
except ImportError:
    celpy = None


@unittest.skipIf(celpy is None and not os.environ.get('CI'), 'cel-python not installed: behaviour tested locally, static checks only here')
class Behaviour(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env = celpy.Environment()
        spec = POLICY['spec']
        cls.variables = spec['variables']
        cls.check = spec['validations'][0]['expression']
        cls.env = env

    def allowed(self, old, new):
        env = self.env
        ctx = {'object': celpy.json_to_cel(new), 'oldObject': celpy.json_to_cel(old)}
        variables = {}
        for var in self.variables:
            value = env.program(env.compile(var['expression']))
            variables[var['name']] = value.evaluate({**ctx, 'variables': celpy.json_to_cel(variables)})
        ctx['variables'] = celpy.json_to_cel({k: _plain(v) for k, v in variables.items()})
        return bool(env.program(env.compile(' '.join(self.check.split()))).evaluate(ctx))

    def change(self, fn, before=None):
        old, new = base(), base()
        if before:
            before(old)
        fn(new)
        return self.allowed(old, new)

    def test_restart_annotation_allowed(self):
        self.assertTrue(self.change(lambda d: d['spec']['template']['metadata']['annotations'].update({KEY: '2026-12-29T10:00:00Z'})))

    def test_restart_annotation_replaced_allowed(self):
        old = base()
        old['spec']['template']['metadata']['annotations'][KEY] = 'old'
        new = copy.deepcopy(old)
        new['spec']['template']['metadata']['annotations'][KEY] = 'new'
        self.assertTrue(self.allowed(old, new))

    def test_no_annotations_at_all_allowed(self):
        old = base()
        del old['spec']['template']['metadata']['annotations']
        new = copy.deepcopy(old)
        new['spec']['template']['metadata']['annotations'] = {KEY: 'now'}
        self.assertTrue(self.allowed(old, new))

    def test_no_change_allowed(self):
        self.assertTrue(self.change(lambda d: None))

    def test_image_denied(self):
        self.assertFalse(self.change(lambda d: d['spec']['template']['spec']['containers'][0].update(image='evil:1')))

    def test_command_denied(self):
        self.assertFalse(self.change(lambda d: d['spec']['template']['spec']['containers'][0].update(command=['sh'])))

    def test_service_account_denied(self):
        self.assertFalse(self.change(lambda d: d['spec']['template']['spec'].update(serviceAccountName='ha-twin-reseed')))

    def test_privileged_denied(self):
        self.assertFalse(self.change(lambda d: d['spec']['template']['spec']['containers'][0].update(securityContext={'privileged': True})))

    def test_volume_denied(self):
        self.assertFalse(self.change(lambda d: d['spec']['template']['spec'].update(volumes=[{'name': 'v', 'secret': {'secretName': 's'}}])))

    def test_template_label_denied(self):
        self.assertFalse(self.change(lambda d: d['spec']['template']['metadata']['labels'].update(x='y')))

    def test_deployment_label_denied(self):
        self.assertFalse(self.change(lambda d: d['metadata']['labels'].update(x='y')))

    def test_deployment_annotation_denied(self):
        self.assertFalse(self.change(lambda d: d['metadata']['annotations'].update(x='y')))

    def test_other_template_annotation_changed_denied(self):
        self.assertFalse(self.change(lambda d: d['spec']['template']['metadata']['annotations'].update({'x/keep': '2'})))

    def test_other_template_annotation_added_denied(self):
        self.assertFalse(self.change(lambda d: d['spec']['template']['metadata']['annotations'].update({'x/new': '2'})))

    def test_other_template_annotation_removed_denied(self):
        self.assertFalse(self.change(lambda d: d['spec']['template']['metadata']['annotations'].pop('x/keep')))

    def test_replicas_denied(self):
        self.assertFalse(self.change(lambda d: d['spec'].update(replicas=0)))

    def test_strategy_denied(self):
        self.assertFalse(self.change(lambda d: d['spec'].update(strategy={'type': 'RollingUpdate'})))

    def test_owner_reference_added_denied(self):
        self.assertFalse(self.change(lambda d: d['metadata'].update(ownerReferences=[{'apiVersion': 'v1', 'kind': 'ConfigMap', 'name': 'x', 'uid': 'u'}])))

    def test_finalizer_added_denied(self):
        self.assertFalse(self.change(lambda d: d['metadata'].update(finalizers=['example.com/hold'])))

    def test_finalizer_removed_denied(self):
        def add(d):
            d['metadata']['finalizers'] = ['example.com/hold']
        self.assertFalse(self.change(lambda d: d['metadata'].pop('finalizers', None), before=add))

    def test_template_finalizer_added_denied(self):
        self.assertFalse(self.change(lambda d: d['spec']['template']['metadata'].update(finalizers=['example.com/hold'])))

    def test_template_finalizer_removed_denied(self):
        def add(d):
            d['spec']['template']['metadata']['finalizers'] = ['example.com/hold']
        self.assertFalse(self.change(lambda d: d['spec']['template']['metadata'].pop('finalizers', None), before=add))

    def test_template_owner_reference_added_denied(self):
        self.assertFalse(self.change(lambda d: d['spec']['template']['metadata'].update(ownerReferences=[{'apiVersion': 'v1', 'kind': 'ConfigMap', 'name': 'x', 'uid': 'u'}])))

    def test_template_name_added_denied(self):
        self.assertFalse(self.change(lambda d: d['spec']['template']['metadata'].update(name='fixed')))

    def test_template_generate_name_added_denied(self):
        self.assertFalse(self.change(lambda d: d['spec']['template']['metadata'].update(generateName='x-')))

    def test_paused_added_denied(self):
        self.assertFalse(self.change(lambda d: d['spec'].update(paused=True)))


def _plain(value):
    return value


if __name__ == '__main__':
    unittest.main()
