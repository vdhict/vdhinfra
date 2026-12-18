#!/usr/bin/env python3
"""wq-451 local tests of the 50/80 % budget warnings in cloud_alert.py (family-cloud alert job).

Reuses the fake Kubernetes API + fake Alertmanager harness of chg-2026-11-17-011-test-cloud-guards.py, on a synthetic
ledger dir (fresh mkdtemp). No cluster, no network, no family content. Proves: below 50 % silent; 50 % -> one
FamilyCloudBudget50 warning; same month again -> deduped; 80 % -> one FamilyCloudBudget80; a jump past both -> only the 80
one, 50 marked done; a new ledger month warns again; Alertmanager down -> nothing recorded, retried next run; absent
month.json -> silent; unreadable/invalid month.json -> note only, rc 0, transitions still alerted; never critical; the
night does not change the severity (team route is silent at night); the drill keeps drill=true.
  python3 -I hack/ops/wq-451-test-budget-warnings.py  -> "BUDGET WARNING TESTS n/n passed", rc 0
"""
import importlib.util
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location('c011', os.path.join(HERE, 'chg-2026-11-17-011-test-cloud-guards.py'))
H = importlib.util.module_from_spec(spec)
spec.loader.exec_module(H)
RES = []


def ok(name, cond):
    RES.append(bool(cond)); print(('PASS ' if cond else 'FAIL ') + name)


def names(posted):
    return [a['labels']['alertname'] for a in posted]


def env(usd=None, month='2026-12', mode='prod'):
    d = tempfile.mkdtemp(prefix='wq451-')
    if usd is not None:
        H.write(d, 'month.json', {'month': month, 'usd': usd, 'input_tokens': 1, 'output_tokens': 1})
    m, api, posted = H.alert_env(d, mode, cursor=None if mode == 'drill' else time.time() - 900)
    return d, m, api, posted


def state(m, api):
    return json.loads(api.cms[m.STATE_CM]['state.json'])


def main():
    d, m, api, posted = env(usd=49.4)
    rc, _ = H.alert_run(m)
    ok('49.4 of 99 (< 50 %) -> rc 0, nothing posted', rc == 0 and posted == [])
    H.write(d, 'month.json', {'month': '2026-12', 'usd': 49.5})
    rc, lines = H.alert_run(m)
    ok('49.5 of 99 (= 50 %) -> ONE FamilyCloudBudget50, severity warning, team component',
       rc == 0 and names(posted) == ['FamilyCloudBudget50'] and posted[0]['labels']['severity'] == 'warning'
       and posted[0]['labels']['component'] == 'aiops-family-cloud' and posted[0]['labels']['pct'] == '50')
    ok('changelog line carries pct + month, no person', any(x.get('changelog', {}).get('labels', {}).get('pct') == '50'
       and x['changelog']['labels'].get('month') == '2026-12' for x in lines) and 'person' not in json.dumps(lines))
    H.write(d, 'month.json', {'month': '2026-12', 'usd': 70.0})
    rc, _ = H.alert_run(m)
    ok('same month 70 USD -> deduped, still 1 posted', rc == 0 and len(posted) == 1)
    H.write(d, 'month.json', {'month': '2026-12', 'usd': 79.2})
    rc, _ = H.alert_run(m)
    ok('79.2 of 99 (= 80 %) -> ONE FamilyCloudBudget80', rc == 0 and names(posted) == ['FamilyCloudBudget50', 'FamilyCloudBudget80'])
    rc, _ = H.alert_run(m)
    H.write(d, 'month.json', {'month': '2026-12', 'usd': 99.0})
    rc2, _ = H.alert_run(m)
    ok('repeat runs + 100 % the same month -> nothing new (no 3rd warning)', rc == 0 and rc2 == 0 and len(posted) == 2)
    H.write(d, 'month.json', {'month': '2027-01', 'usd': 60.0})
    rc, _ = H.alert_run(m)
    ok('new ledger month at 60 % -> warns again (Budget50 for 2027-01)', rc == 0 and names(posted)[-1] == 'FamilyCloudBudget50'
       and posted[-1]['labels']['month'] == '2027-01')

    d, m, api, posted = env(usd=85.0)
    rc, _ = H.alert_run(m)
    ok('jump straight to 85 % -> only FamilyCloudBudget80; 50 and 80 both recorded',
       rc == 0 and names(posted) == ['FamilyCloudBudget80'] and set(state(m, api)['budget_warned']) == {'2026-12|50', '2026-12|80'})
    rc, _ = H.alert_run(m)
    ok('next run -> no Budget50 afterwards', rc == 0 and len(posted) == 1)

    d, m, api, posted = env(usd=60.0)
    m.AM_UP = False
    try:
        rc, _ = H.alert_run(m)
    except RuntimeError:   # main() raises; the __main__ wrapper turns it into exit 1
        rc = 1
    ok('Alertmanager down -> raises (job exit 1), nothing recorded', rc == 1 and posted == [] and 'budget_warned' not in state(m, api))
    m.AM_UP = True
    rc, _ = H.alert_run(m)
    ok('Alertmanager back -> Budget50 posted now', rc == 0 and names(posted) == ['FamilyCloudBudget50'])

    d, m, api, posted = env()
    rc, _ = H.alert_run(m)
    ok('no month.json -> rc 0, silent', rc == 0 and posted == [])

    for bad in ('{not json', json.dumps({'month': '2026-12', 'usd': 'lots'}), json.dumps({'month': 'x', 'usd': 60}),
                '{"month": "2026-12", "usd": NaN}',
                json.dumps({'month': '2026-12', 'usd': True})):
        d, m, api, posted = env()
        H.write(d, 'month.json', bad)
        H.write(d, 'cloud-transitions.jsonl', json.dumps({'ts': time.time() - 60, 'to': 'on', 'kind': 'probe'}) + '\n')
        rc, lines = H.alert_run(m)
        notes = lines[-1]['family_cloud_alert']['notes']
        ok(f'invalid month.json {bad[:24]!r} -> rc 0, note ledger_unreadable, no budget alert, transition still alerted',
           rc == 0 and names(posted) == ['FamilyCloudOn'] and any(n.get('budget') == 'ledger_unreadable' for n in notes))

    d, m, api, posted = env(usd=90.0)
    m.daytime = lambda now: False
    rc, _ = H.alert_run(m)
    ok('at night -> still severity warning (never critical), posted to the silent team route',
       rc == 0 and names(posted) == ['FamilyCloudBudget80'] and posted[0]['labels']['severity'] == 'warning')

    d = tempfile.mkdtemp(prefix='wq451-drill-')
    os.environ['DRILL_SEED'] = json.dumps({'month.json': {'month': '2026-12', 'usd': 50.0}})
    m, api, posted = H.alert_env(d, 'drill')
    rc, _ = H.alert_run(m)
    os.environ.pop('DRILL_SEED', None)
    ok('DRILL seed 50 USD -> DrillFamilyCloudBudget50, drill=true, warning', rc == 0 and names(posted) == ['DrillFamilyCloudBudget50']
       and posted[0]['labels']['drill'] == 'true' and posted[0]['labels']['severity'] == 'warning')

    n, good = len(RES), sum(RES)
    print('BUDGET WARNING TESTS %d/%d passed' % (good, n))
    return 0 if good == n else 1


if __name__ == '__main__':
    sys.exit(main())
