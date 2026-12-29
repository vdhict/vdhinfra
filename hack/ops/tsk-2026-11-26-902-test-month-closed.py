#!/usr/bin/env python3
"""Month-close tests with a synthetic ledger, fake ConfigMap and fake Alertmanager.
Run with python3 -I hack/ops/tsk-2026-11-26-902-test-month-closed.py
"""
import datetime as dt
import importlib.util
import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('c011', Path(__file__).with_name('chg-2026-11-17-011-test-cloud-guards.py'))
H = importlib.util.module_from_spec(spec)
spec.loader.exec_module(H)
MIDNIGHT = dt.datetime(2027, 1, 1, tzinfo=dt.timezone.utc).timestamp()
OLD, NEW = '2026-12', '2027-01'


class MonthClosed(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.ledger = Path(directory.name) / 'month.json'
        self.m, self.api, self.posted = H.alert_env(directory.name)
        self.m.BUDGET_USD = 99

    def write(self, month, usd):
        H.write(self.ledger.parent, 'month.json', {'month': month, 'usd': usd, 'person': 'private-name',
                                                  'person_usd': {'private-name': 1.23456}})

    def state(self):
        return json.loads(self.api.cms[self.m.STATE_CM]['state.json'])

    def tick(self, seconds):
        self.m.time = types.SimpleNamespace(time=lambda: MIDNIGHT + seconds)
        rc, lines = H.alert_run(self.m)
        self.assertEqual(rc, 0)
        output = json.dumps([lines, self.posted, self.state()])
        for private in ('person', 'private-name', '1.23456'):
            self.assertNotIn(private, output)
        return lines

    def check_close(self, amount):
        self.assertEqual(len(self.posted), 1)
        item = self.posted[0]
        self.assertEqual(item['labels']['alertname'], 'FamilyCloudMonthClosed')
        self.assertEqual(item['labels']['severity'], 'warning')
        self.assertEqual(item['labels']['month'], OLD)
        self.assertEqual(item['annotations']['summary'],
                         f'family-cloud month 2026-12: ledger USD {amount} at the last reading. '
                         'Compare with the provider console for the same month (ledger lower than console: sev3 and refund off).')

    def test_utc_boundary_last_reading_and_stale_file(self):
        self.write(OLD, 24)
        self.tick(-301)  # Already January in Amsterdam.
        self.assertEqual(self.state()['ledger_seen'], {'month': OLD, 'usd': 24.0})
        self.tick(-1)
        self.assertEqual(self.posted, [])
        self.write(OLD, 21.5)
        lines = self.tick(0)
        self.check_close('21.50')
        self.assertEqual(lines[0]['changelog']['labels']['month'], OLD)
        self.assertNotIn('ledger_seen', self.state())
        self.tick(300)
        self.tick(600)
        self.check_close('21.50')
        self.assertNotIn('ledger_seen', self.state())

    def test_refund_then_reset(self):
        self.write(OLD, 30)
        self.tick(-600)
        self.write(OLD, 12.34)
        self.tick(-300)
        self.assertEqual(self.state()['ledger_seen'], {'month': OLD, 'usd': 12.34})
        self.write(NEW, 0)
        self.tick(0)
        self.tick(300)
        self.check_close('12.34')
        self.assertEqual(self.state()['ledger_seen'], {'month': NEW, 'usd': 0.0})

    def test_absent(self):
        self.write(OLD, 3)
        self.tick(-300)
        self.ledger.unlink()
        self.tick(0)
        self.tick(300)
        self.check_close('3.00')

    def test_unreadable(self):
        self.write(OLD, 4)
        self.tick(-300)
        self.ledger.unlink()
        self.ledger.mkdir()
        lines = self.tick(0)
        self.check_close('4.00')
        self.assertEqual(lines[-1]['family_cloud_alert']['notes'][0]['budget'], 'ledger_unreadable')

    def test_refused_then_retried(self):
        self.write(OLD, 17.25)
        self.tick(-300)
        before = self.state()
        self.write(NEW, 2)
        with patch.object(self.m, 'post', return_value=False) as refused:
            with self.assertRaisesRegex(RuntimeError, 'no Alertmanager replica accepted'):
                self.tick(0)
        self.assertEqual(self.state(), before)
        self.assertEqual(self.posted, [])
        self.tick(300)
        self.check_close('17.25')
        self.assertEqual(refused.call_args.args[0][0]['annotations'], self.posted[0]['annotations'])
        self.assertEqual(self.state()['ledger_seen'], {'month': NEW, 'usd': 2.0})

    def test_no_backfill_on_first_run(self):
        self.write(OLD, 5)
        for seconds in (0, 300, 600):
            self.tick(seconds)
            self.assertNotIn('ledger_seen', self.state())
        self.assertEqual(self.posted, [])


if __name__ == '__main__':
    unittest.main()
