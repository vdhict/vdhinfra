#!/usr/bin/env python3
"""tsk-2026-12-23-109: the family chat router's count lines become Alloy counters, synthetic lines only.

    python3 hack/ops/test_gezin_route_metrics.py

The router (family-cloud) writes 'count=<category> profile=pN' and 'cloud_attempt=<outcome> profile=pN'. The counters
may carry only those fixed words as added labels; any other line of a family-ai pod must count nothing.
"""
import re
import unittest
from pathlib import Path

import yaml

HR = Path(__file__).resolve().parents[2] / 'kubernetes/main/apps/observability/alloy/app/helmrelease.yaml'
CATEGORIES = ('cloud', 'local:crisis', 'local:niveau1', 'local:te_lang', 'local:cloud_off', 'local:sticky',
              'local:private', 'local:personeel', 'local:other')


def config():
    return yaml.safe_load(HR.read_text())['spec']['values']['alloy']['configMap']['content']


def blocks():
    found = re.findall(r'^\tstage\.match \{\n(.*?)^\t\}\n', config(), re.M | re.S)
    return {re.search(r'pipeline_name = "(\w+)"', b)[1]: b for b in found}


def strings(block, stage):
    return re.search(rf'stage\.{stage} \{{.*?values = [\[{{](.*?)[\]}}]\n', block, re.S)[1]


class RouteMetrics(unittest.TestCase):
    def check(self, name, metric, label, words):
        block = blocks()[name]
        self.assertIn('selector = "{namespace=\\"family-ai\\", container=\\"app\\", pod=~\\"hermes-.*\\"}"', block)
        self.assertNotIn('action = "drop"', block)  # never drops a line
        self.assertEqual(re.findall(r'^\t\tstage\.(\w+)', block, re.M), ['regex', 'labels', 'metrics', 'label_drop'])
        rx = re.compile(re.search(r'expression = "(.*)"\n', block)[1])
        self.assertEqual(sorted(rx.groupindex), sorted([label, 'route_profile']))
        key = 'count' if label == 'route_category' else 'cloud_attempt'
        for word in words:
            for person in ('p1', 'p4', 'unknown'):
                m = rx.search(f'{key}={word} profile={person}')
                self.assertEqual((m[label], m['route_profile']), (word, person))
        for line in ('synthetic chat text', f'synthetic {key}={words[0]} profile=p1',
                     f'{key}={words[0]} profile=p1 and more', f'{key}=name profile=p1',
                     f'{key}={words[0]} profile=name'):
            self.assertIsNone(rx.search(line), line)
        self.assertEqual(sorted(re.findall(r'(\w+) += null', strings(block, 'labels'))),
                         sorted([label, 'route_profile']))
        self.assertEqual(sorted(re.findall(r'"(\w+)"', strings(block, 'label_drop'))),
                         sorted([label, 'route_profile']))  # Loki streams stay as they are
        field = {k: v.strip('"') for k, v in re.findall(r'^\t{4}(\w+) += (.*)$', block, re.M)}
        self.assertEqual(field['prefix'] + field['name'], metric)
        self.assertIn('metric.counter', block)
        self.assertEqual((field['source'], field['action'], field['max_idle_duration']), (label, 'inc', '168h0m0s'))

    def test_cri_stage_stays_first(self):
        self.assertEqual(re.search(r'loki\.process "kubernetes_pods" \{.*?(stage\.\w+)', config(), re.S)[1],
                         'stage.cri')

    def test_turns(self):
        self.check('gezin_route_turns', 'gezinschat_route_turns_total', 'route_category', CATEGORIES)

    def test_cloud_attempts(self):
        self.check('gezin_cloud_attempts', 'gezinschat_cloud_attempts_total', 'cloud_outcome',
                   ('ok', 'failed', 'refused'))


if __name__ == '__main__':
    unittest.main()
