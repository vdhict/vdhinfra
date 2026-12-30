#!/usr/bin/env python3
"""tsk-2026-12-23-109: the family chat router's count lines become Alloy counters, synthetic lines only.

    python3 hack/ops/test_gezin_route_metrics.py

The router (family-cloud) reports routes, cloud attempts and judge outcomes. Only the first two
counters carry a profile label. Other lines from family-ai pods must count nothing.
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
    def check_counter(self, name, metric, source, labels, regex_count=1):
        block = blocks()[name]
        self.assertIn('selector = "{namespace=\\"family-ai\\", container=\\"app\\", pod=~\\"hermes-.*\\"}"', block)
        self.assertNotRegex(block, r'action\s*=\s*"drop"')
        self.assertEqual(re.findall(r'^\t\tstage\.(\w+)', block, re.M),
                         ['regex'] * regex_count + ['labels', 'metrics', 'label_drop'])
        self.assertCountEqual(re.findall(r'(\w+)\s*=\s*([^,\s]+)', strings(block, 'labels')),
                              [(label, 'null') for label in labels])
        self.assertCountEqual(re.findall(r'"(\w+)"', strings(block, 'label_drop')), labels)
        field = {k: v.strip('"') for k, v in re.findall(r'^\t{4}(\w+) += (.*)$', block, re.M)}
        self.assertEqual(field['prefix'] + field['name'], metric)
        self.assertIn('metric.counter', block)
        self.assertEqual((field['source'], field['action'], field['max_idle_duration']), (source, 'inc', '168h0m0s'))
        return block

    def check(self, name, metric, label, words):
        block = self.check_counter(name, metric, label, [label, 'route_profile'])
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

    def test_cri_stage_stays_first(self):
        self.assertEqual(re.search(r'loki\.process "kubernetes_pods" \{.*?(stage\.\w+)', config(), re.S)[1],
                         'stage.cri')

    def test_turns(self):
        self.check('gezin_route_turns', 'gezinschat_route_turns_total', 'route_category', CATEGORIES)

    def test_cloud_attempts(self):
        self.check('gezin_cloud_attempts', 'gezinschat_cloud_attempts_total', 'cloud_outcome',
                   ('ok', 'failed', 'refused'))

    def test_judge_turns(self):
        block = self.check_counter('gezin_judge_turns', 'gezinschat_judge_turns_total',
                                   'judge_outcome', ['judge_outcome'], regex_count=2)
        first, second = re.findall(r'stage\.regex \{([^}]*)\}', block)
        self.assertNotIn('source', first)
        self.assertRegex(second, r'source\s*=\s*"judge_result"')
        validate = re.compile(re.search(r'expression = "(.*)"', first)[1])
        extract = re.compile(re.search(r'expression = "(.*)"', second)[1])
        self.assertEqual(list(validate.groupindex), ['judge_result'])
        self.assertEqual(list(extract.groupindex), ['judge_outcome'])

        for key, outcomes in (('judge', ('ok', 'skipped')), ('judge_error', ('timeout', 'http', 'unreadable'))):
            wrong_key = 'judge_error' if key == 'judge' else 'judge'
            for outcome in outcomes:
                for number in range(1, 10):
                    line = f'{key}={outcome} profile=p{number}'
                    result = validate.search(line)
                    self.assertIsNotNone(result, line)
                    self.assertEqual(extract.search(result['judge_result'])['judge_outcome'], outcome, line)
                self.assertIsNone(validate.search(f'{wrong_key}={outcome} profile=p1'))
                self.assertIsNone(validate.search(f'{key}={outcome} profile=unknown'))

        for line in ('synthetic chat text', 'prefix judge=ok profile=p1', 'judge=ok profile=p1 extra',
                     'judge=failed profile=p1', 'judge_error=failed profile=p1', 'judge=ok',
                     'judge=ok profile=p0', 'judge_error=http profile=p10', 'judge=ok profile=1'):
            self.assertIsNone(validate.search(line), line)


if __name__ == '__main__':
    unittest.main()
