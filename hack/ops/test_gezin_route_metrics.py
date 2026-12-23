#!/usr/bin/env python3
"""tsk-2026-12-23-109: the family chat router's count lines become promtail counters, synthetic lines only.

    python3 hack/ops/test_gezin_route_metrics.py

The router (family-cloud) writes 'count=<category> profile=pN' and 'cloud_attempt=<outcome> profile=pN'. The counters
may carry only those fixed words as added labels; any other line of a family-ai pod must count nothing.
"""
import re
import unittest
from pathlib import Path

import yaml

HR = Path(__file__).resolve().parents[2] / 'kubernetes/main/apps/observability/promtail/app/helmrelease.yaml'
CATEGORIES = ('cloud', 'local:crisis', 'local:niveau1', 'local:te_lang', 'local:cloud_off', 'local:sticky',
              'local:private', 'local:personeel', 'local:other')


def stages():
    values = yaml.safe_load(HR.read_text())['spec']['values']
    return values['config'].get('snippets', {}).get('pipelineStages', [])


class RouteMetrics(unittest.TestCase):
    def matches(self):
        return {s['match']['pipeline_name']: s['match'] for s in stages() if 'match' in s}

    def block(self, name):
        match = self.matches()[name]
        self.assertEqual(match['selector'], '{namespace="family-ai", container="app", pod=~"hermes-.*"}')
        self.assertNotIn('action', match)  # never drops a line
        by = {next(iter(s)): next(iter(s.values())) for s in match['stages']}
        return by, [next(iter(s)) for s in match['stages']]

    def check(self, name, metric, label, words):
        by, order = self.block(name)
        self.assertEqual(order, ['regex', 'labels', 'metrics', 'labeldrop'])
        rx = re.compile(by['regex']['expression'])
        self.assertEqual(sorted(rx.groupindex), sorted([label, 'route_profile']))
        for word in words:
            for person in ('p1', 'p4', 'unknown'):
                m = rx.search(f'{name_prefix(label)}={word} profile={person}')
                self.assertEqual((m[label], m['route_profile']), (word, person))
        for line in ('synthetic chat text', f'synthetic {name_prefix(label)}={words[0]} profile=p1',
                     f'{name_prefix(label)}={words[0]} profile=p1 and more', f'{name_prefix(label)}=name profile=p1',
                     f'{name_prefix(label)}={words[0]} profile=name'):
            self.assertIsNone(rx.search(line), line)
        self.assertEqual(sorted(by['labels']), sorted([label, 'route_profile']))
        self.assertEqual(sorted(by['labeldrop']), sorted([label, 'route_profile']))  # Loki streams stay as they are
        (key, counter), = by['metrics'].items()
        self.assertEqual((counter['prefix'] + key, counter['type']), (metric, 'Counter'))
        self.assertEqual(counter['source'], label)
        self.assertEqual(counter['config'], {'action': 'inc'})
        self.assertEqual(counter['max_idle_duration'], '168h')

    def test_default_cri_stage_stays_first(self):
        self.assertEqual(stages()[0], {'cri': {}})

    def test_turns(self):
        self.check('gezin_route_turns', 'gezinschat_route_turns_total', 'route_category', CATEGORIES)

    def test_cloud_attempts(self):
        self.check('gezin_cloud_attempts', 'gezinschat_cloud_attempts_total', 'cloud_outcome',
                   ('ok', 'failed', 'refused'))


def name_prefix(label):
    return 'count' if label == 'route_category' else 'cloud_attempt'


if __name__ == '__main__':
    unittest.main()
