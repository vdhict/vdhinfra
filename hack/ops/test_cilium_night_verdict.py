#!/usr/bin/env python3
"""Offline tests for cilium-night-verdict.py: a fake gate with the answers of a cluster whose clock and state we set.

Run: python3 hack/ops/test_cilium_night_verdict.py
"""
import datetime
import importlib.util
import re
import tempfile
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('verdict', HERE / 'cilium-night-verdict.py')
v = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v)

APPS = HERE.parents[1] / 'kubernetes/main/apps'


def manifest_probes():
    """(job, instance) -> seconds between two measurements, read from the Probe manifests."""
    text = '\n---\n'.join((APPS / p).read_text() for p in (
        'observability/blackbox-exporter/app/probe.yaml', 'devtools/forgejo/monitoring/probe.yaml'))
    text = text.replace('${SECRET_DOMAIN}', re.search(r'https://pikvm\.([a-z.]+)/', text)[1])
    out = {}
    for doc in re.split(r'^---$', text, flags=re.M):
        if 'kind: Probe' in doc:
            job = re.search(r'^  jobName: (\S+)$', doc, re.M)[1]
            number, unit = re.search(r'^  interval: (\d+)([sm])$', doc, re.M).groups()
            for target in re.findall(r'^        - (\S+)$', re.search(r'^      static:\n((?:        - .*\n)+)', doc, re.M)[1], re.M):
                out[job, target] = int(number) * {'s': 1, 'm': 60}[unit]
    return out


ALL_PROBES = manifest_probes()
SETUP = next(i for j, i in ALL_PROBES if j == 'blackbox-setup-closed' and 'jellyfin' in i)
FAST = next(i for j, i in ALL_PROBES if j == 'blackbox-esphome-pqc-proxy')
NAMES = [f'node{i}' for i in range(6)]
SERVICES = [('network', 'envoy'), ('home-automation', 'home-assistant')]


def at(clock, day='2026-12-29'):
    return datetime.datetime.fromisoformat(f'{day}T{clock}:00').replace(tzinfo=ZoneInfo('Europe/Amsterdam')).timestamp()


def cond(kind='Ready', status='True', reason='Succeeded'):
    return {'type': kind, 'status': status, 'reason': reason}


class Cluster:
    """Healthy by default. `events` is a list of (time, function) that change it when the clock gets there."""

    def __init__(self, version='1.19.8', clock='02:00', day='2026-12-29'):
        self.now, self.calls, self.events = at(clock, day), [], []
        self.version = dict.fromkeys(NAMES, version)
        self.chart = self.deployed = version
        self.reasons = ['UpgradeSucceeded', 'UpgradeSucceeded']
        self.agent_down, self.crash, self.restarts, self.node_down = set(), set(), set(), set()
        self.old_lease, self.new_lease = set(SERVICES), set()
        self.critical, self.probe_down, self.flux_bad, self.refuse, self.dead = [], False, False, (), False
        self.ceph, self.denied, self.rule, self.policy_ok, self.reach = 0, 0.2, 'x lease_dotted x', True, 6
        self.policies, self.suspended = 1, False
        self.wave = set()  # (kind, namespace, name) not Ready right now
        self.xfrm = {'state_protocol': 1.0, 'no_state': 0.0}
        self.setup_down, self.gone = None, {}  # time the 5 minute probe fell; instance -> time it disappeared

    # time
    def sleep(self, seconds):
        self.now += seconds
        while self.events and self.events[0][0] <= self.now:
            self.events.pop(0)[1]()

    def after(self, seconds, change):
        self.events.append((self.now + seconds, change))
        self.events.sort(key=lambda e: e[0])

    # changes
    def fetch(self, version):
        self.chart = version

    def roll(self, version):
        self.version = dict.fromkeys(NAMES, version)
        self.deployed = version
        self.old_lease, self.new_lease = (set(), set(SERVICES)) if version == '1.20.6' else (set(SERVICES), set())

    def upgrade(self, version, fetched=60, rolled=180):
        self.after(fetched, lambda: self.fetch(version))
        self.after(rolled, lambda: self.roll(version))

    def samples(self, job, instance, window):
        """What Prometheus holds for this probe in the last `window` seconds, oldest first."""
        step, first = ALL_PROBES[job, instance], at('00:00', '2026-12-01')
        t, out = first + ((self.now - window - first) // step + 1) * step, []
        while t <= self.now:
            down = (instance == FAST and self.probe_down) or (instance == SETUP and self.setup_down is not None
                                                                and t >= self.setup_down)
            if t < self.gone.get(instance, self.now + 1):
                out.append(0 if down else 1)
            t += step
        return out

    def probe_rows(self, query):
        """Enough of PromQL for the probe query: *_over_time(probe_success{job..}[Nm]) terms joined by `or`."""
        found = re.findall(r'(max|last)_over_time\(probe_success(?:\{job(!?=)"([^"]+)"\})?\[(\d+)m\]\)', query)
        assert found and len(found) == query.count('probe_success'), query
        rows = {}
        for func, op, job, minutes in found:
            for key in ALL_PROBES:
                if op and (key[0] == job) != (op == '='):
                    continue
                values = self.samples(*key, int(minutes) * 60)
                if values:
                    rows.setdefault(key, max(values) if func == 'max' else values[-1])
        return [({'job': j, 'instance': i}, x) for (j, i), x in rows.items()]

    # the gate
    def ask(self, args):
        self.calls.append(args)
        if self.dead:
            raise v.Unread('exit 1')
        if args[0] == 'get' and args[1] in self.refuse:
            raise v.Refused(args[1])
        return self.get(args) if args[0] == 'get' else self.reading(args)

    def get(self, args):
        kind = args[1]
        if kind == 'nodes':
            return {'items': [{'metadata': {'name': n}, 'status': {'conditions': [
                cond(status='False' if n in self.node_down else 'True')]}} for n in NAMES]}
        if kind == 'ds':
            new = sum(x == self.chart for x in self.version.values())
            return {'metadata': {'generation': 5}, 'status': {
                'observedGeneration': 5, 'desiredNumberScheduled': 6, 'updatedNumberScheduled': new,
                'numberReady': 6 - len(self.agent_down)}}
        if kind == 'pods':
            return {'items': [{
                'metadata': {'name': f'cilium-{n}'},
                'spec': {'nodeName': n, 'containers': [{'image': f'quay.io/cilium/cilium:v{self.version[n]}@sha256:ab'}]},
                'status': {'conditions': [cond(status='False' if n in self.agent_down else 'True')], 'containerStatuses': [
                    {'restartCount': int(n in self.restarts),
                     'state': {'waiting': {'reason': 'CrashLoopBackOff'}} if n in self.crash else {'running': {}}}]},
            } for n in NAMES]}
        if kind == 'deploy':
            return {'items': [{
                'metadata': {'name': n, 'generation': 2},
                'spec': {'replicas': 1, 'template': {'spec': {'containers': [{'image': f'quay.io/cilium/{n}:v{ver}@sha256:ab'}]}}},
                'status': {'observedGeneration': 2, 'readyReplicas': 1, 'updatedReplicas': 1},
            } for n, ver in (('cilium-operator', self.deployed), ('hubble-relay', self.deployed), ('hubble-ui', '0.13.6'),
                             ('coredns', '1.12.0'))]}
        if kind == 'hr':
            good = self.reasons[0] == 'UpgradeSucceeded'
            return {'spec': {'suspend': self.suspended}, 'status': {'conditions': [cond(status=str(good), reason=self.reasons[0]),
                                              cond('Released', str(good), self.reasons[1])],
                               'history': [{'chartVersion': self.deployed, 'status': 'deployed'}]}}
        if kind == 'ocirepository':
            return {'status': {'artifact': {'revision': f'{self.chart}@sha256:ab'}}}
        if kind == 'ks,hr':
            wave = [{'kind': k, 'metadata': {'namespace': ns, 'name': n}, 'status': {'conditions': [cond(status='False')]}}
                    for k, ns, n in self.wave]
            return {'items': wave + [
                {'kind': 'Kustomization', 'metadata': {'namespace': 'flux-system', 'name': 'a'},
                 'status': {'conditions': [cond(status='False' if self.flux_bad else 'True')]}},
                {'kind': 'Kustomization', 'metadata': {'namespace': 'flux-system', 'name': 'off'}, 'spec': {'suspend': True},
                 'status': None}]}
        if kind == 'cnp,ccnp':
            return {'items': [{'metadata': {'namespace': 'n', 'name': 'p'},
                               'status': {'conditions': [cond('Valid', str(self.policy_ok))]}}] * self.policies}
        raise AssertionError(f'reading the gate does not have: {args}')

    def reading(self, args):
        if args == ['alerts']:
            return [{'fingerprint': 'w', 'labels': {'alertname': 'Watchdog', 'severity': 'none'}}] + [
                {'fingerprint': n, 'labels': {'alertname': n, 'severity': 'critical'}} for n in self.critical]
        if args == ['prom', 'rules']:
            return {'data': {'groups': [{'rules': [{'name': n, 'query': self.rule, 'health': 'ok'} for n in (
                'CiliumL2AnnounceLeaseMissing', 'CiliumL2AnnounceLeaseMissingGateway')]}]}}
        assert args[:2] == ['prom', 'query'] and len(args) == 3, args
        q = args[2]
        if 'connectivity_status' in q:
            rows = [({'node': n, 'type': t}, self.reach) for n in NAMES for t in ('node', 'endpoint')]
        elif 'ipsec_keys' in q:
            rows = [({'node': n}, 10) for n in NAMES]
        elif 'xfrm_error' in q:
            rows = [({'node': n, 'error': e}, x) for n in NAMES for e, x in self.xfrm.items()]
        elif 'load_balancer_ingress' in q:
            rows = [({'namespace': a, 'service': b}, 1) for a, b in SERVICES]
        elif 'lease_renew_time' in q:
            rows = [({'lease': f'cilium-l2announce-{a}-{b}'}, 1) for a, b in self.old_lease] + [
                ({'lease': f'cilium-l2announce-{a}.{b}'}, 1) for a, b in self.new_lease]
        elif 'probe_success' in q:
            rows = self.probe_rows(q)
        elif 'ceph_health' in q:
            rows = [({}, self.ceph)]
        elif 'drop_count' in q:
            rows = [({}, self.denied)]
        else:
            raise AssertionError(q)
        return {'status': 'success', 'data': {'result': [{'metric': m, 'value': [0, str(x)]} for m, x in rows]}}


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.log = []

    def night(self, cluster, trial=False):
        return v.Night(v.Reader(cluster.ask), self.dir.name, trial=trial, sleep=cluster.sleep, now=lambda: cluster.now,
                       say=self.log.append)

    def run_it(self, cluster, command, version, want, text='', trial=False):
        code = self.night(cluster, trial).run(command, version)
        last = self.log[-1]
        self.assertTrue(last.startswith(f'UITSLAG: {want} '), last)
        self.assertEqual(code, {'GO': 0, 'STOP': 10, 'TERUG': 20}[want])
        self.assertIn(text, last)

    def ready_for(self, version, **kw):
        """A cluster that has had its GO for this step."""
        if version == '1.19.12':
            c = Cluster(**kw)
        else:
            c = Cluster('1.19.12', clock='02:25', **kw)
            self.night(c).store('na', '1.19.12', {'verdict': 'GO'})
        self.run_it(c, 'vooraf', version, 'GO')
        return c


class Before(Case):
    def test_green_is_go(self):
        self.run_it(Cluster(), 'vooraf', '1.19.12', 'GO', 'merge the step PR to 1.19.12')
        self.assertIn('after the hand checks listed above are green too', self.log[-1])

    def test_every_red_measurement_stops(self):
        changes = {
            'node not Ready': lambda c: c.node_down.add('node1'),
            'agent on node2 not Ready': lambda c: c.agent_down.add('node2'),
            'want 1.19.8': lambda c: c.version.update(node3='1.19.7'),
            'Flux objects': lambda c: setattr(c, 'flux_bad', True),
            'policies not Valid': lambda c: setattr(c, 'policy_ok', False),
            'reaches 5 of 6': lambda c: setattr(c, 'reach', 5),
            'IPsec errors node0 no_state': lambda c: c.xfrm.update(no_state=3),
            'no renewed lease': lambda c: c.old_lease.clear(),
            'two leases renewed': lambda c: c.new_lease.update(SERVICES),
            'probe down': lambda c: setattr(c, 'probe_down', True),
            'critical alert: X': lambda c: c.critical.append('X'),
            'Ceph health 1': lambda c: setattr(c, 'ceph', 1),
            'new lease name yet (B1)': lambda c: setattr(c, 'rule', 'old rule'),
            'chart source holds 1.19.12': lambda c: c.fetch('1.19.12'),
        }
        for text, change in changes.items():
            with self.subTest(text):
                c = Cluster()
                change(c)
                self.run_it(c, 'vooraf', '1.19.12', 'STOP', text.replace('node not', 'node node1 not'))
                self.assertIsNone(self.night(c).load('vooraf', '1.19.12'))

    def test_every_missing_probe_stops(self):
        for job, instance in ALL_PROBES:
            with self.subTest(instance):
                c = Cluster()
                c.gone[instance] = c.now - 3600
                self.run_it(c, 'vooraf', '1.19.12', 'STOP', f'1 of {len(ALL_PROBES)} probes missing: {job} {instance}')
                self.assertIsNone(self.night(c).load('vooraf', '1.19.12'))

    def test_suspended_release_is_red(self):
        c = Cluster()
        c.suspended = True
        self.run_it(c, 'vooraf', '1.19.12', 'STOP', 'HelmRelease cilium is suspended')
        self.assertIsNone(self.night(c).load('vooraf', '1.19.12'))

    def test_waits_for_a_flux_wave(self):
        c = Cluster()
        c.flux_bad = True
        c.after(120, lambda: setattr(c, 'flux_bad', False))
        self.run_it(c, 'vooraf', '1.19.12', 'GO')

    def test_clock(self):
        for clock, day in (('01:59', '2026-12-29'), ('02:16', '2026-12-29'), ('14:00', '2026-12-29'), ('02:05', '2026-12-28')):
            with self.subTest(clock=clock, day=day):
                c = Cluster(clock=clock, day=day)
                self.run_it(c, 'vooraf', '1.19.12', 'STOP')
                self.assertEqual(c.calls, [])

    def test_window_closes_while_waiting(self):
        c = Cluster(clock='02:13')
        c.flux_bad = True
        c.after(180, lambda: setattr(c, 'flux_bad', False))
        self.run_it(c, 'vooraf', '1.19.12', 'STOP', 'outside')

    def test_second_step_needs_go_of_the_first_and_the_clock(self):
        c = Cluster('1.19.12', clock='02:30')
        self.run_it(c, 'vooraf', '1.20.6', 'STOP', 'no GO')
        self.night(c).store('na', '1.19.12', {'verdict': 'TERUG'})
        self.run_it(c, 'vooraf', '1.20.6', 'STOP', 'no GO')
        self.night(c).store('na', '1.19.12', {'verdict': 'GO'})
        self.run_it(c, 'vooraf', '1.20.6', 'GO')
        c.now = at('02:40')
        self.run_it(c, 'vooraf', '1.20.6', 'GO')
        c.now = at('02:41')
        self.run_it(c, 'vooraf', '1.20.6', 'STOP', 'outside')

    def test_refusal_and_silence_are_never_green(self):
        c = Cluster()
        c.refuse = ('cnp,ccnp',)
        self.run_it(c, 'vooraf', '1.19.12', 'STOP', 'refuses')
        c = Cluster()
        c.dead = True
        self.run_it(c, 'vooraf', '1.19.12', 'STOP', 'not readable')


class After(Case):
    def test_both_steps_good(self):
        c = self.ready_for('1.19.12')
        c.upgrade('1.19.12')
        self.run_it(c, 'na', '1.19.12', 'GO', 'green for 6 minutes')
        self.run_it(c, 'vooraf', '1.20.6', 'GO')
        c.upgrade('1.20.6')
        self.run_it(c, 'na', '1.20.6', 'GO', 'green for 10 minutes')
        self.assertIn('after the hand checks listed above are green too', self.log[-1])

    def test_no_baseline(self):
        self.run_it(Cluster(), 'na', '1.19.12', 'STOP', 'no baseline')

    def test_old_baseline(self):
        c = self.ready_for('1.19.12')
        c.now += 3700
        self.run_it(c, 'na', '1.19.12', 'STOP', 'older than an hour')

    def test_failed_precheck_removes_the_old_baseline(self):
        c = self.ready_for('1.19.12')
        c.critical.append('X')
        self.run_it(c, 'vooraf', '1.19.12', 'STOP')
        self.run_it(c, 'na', '1.19.12', 'STOP', 'no baseline')

    def test_not_picked_up(self):
        self.run_it(self.ready_for('1.19.12'), 'na', '1.19.12', 'TERUG', 'did not pick the step up')

    def test_roll_too_slow(self):
        c = self.ready_for('1.19.12')
        c.after(60, lambda: c.fetch('1.19.12'))
        c.after(120, lambda: c.version.update(node0='1.19.12'))
        self.run_it(c, 'na', '1.19.12', 'TERUG', 'roll was not done')

    def test_stop_at_once(self):
        def helm(c):
            c.reasons = ['RollbackSucceeded', 'UpgradeFailed']
        for text, change in (('CrashLoopBackOff', lambda c: c.crash.add('node0')), ('UpgradeFailed', helm),
                             ('two or more nodes', lambda c: c.agent_down.update(('node0', 'node1')))):
            with self.subTest(text):
                c = self.ready_for('1.19.12')
                start = c.now
                c.after(60, lambda c=c: c.fetch('1.19.12'))
                c.after(90, lambda c=c, change=change: change(c))
                self.run_it(c, 'na', '1.19.12', 'TERUG', text)
                self.assertLess(c.now - start, 150)

    def test_one_agent_at_a_time_and_one_odd_poll_are_fine(self):
        c = self.ready_for('1.19.12')
        c.upgrade('1.19.12', rolled=300)
        c.after(100, lambda: c.agent_down.add('node0'))
        c.after(130, lambda: c.agent_down.add('node1'))
        c.after(140, lambda: c.agent_down.clear())
        self.run_it(c, 'na', '1.19.12', 'GO')

    def test_red_after_the_roll(self):
        changes = {
            'no renewed lease': lambda c: c.new_lease.clear(),
            'two leases renewed': lambda c: c.old_lease.update(SERVICES),
            'probe down or gone': lambda c: setattr(c, 'probe_down', True),
            'new critical alert: X': lambda c: c.critical.append('X'),
            '2 Cilium policies, before 1': lambda c: setattr(c, 'policies', 2),
            'policy drops': lambda c: setattr(c, 'denied', 5),
            'Ceph health 1, before 0': lambda c: setattr(c, 'ceph', 1),
            'restarted 1 times': lambda c: c.restarts.add('node4'),
            'reaches 5 of 6': lambda c: setattr(c, 'reach', 5),
            'state_protocol': lambda c: c.xfrm.update(state_protocol=300),
        }
        for text, change in changes.items():
            with self.subTest(text):
                c = self.ready_for('1.20.6')
                c.upgrade('1.20.6')
                c.after(200, lambda c=c, change=change: change(c))
                self.run_it(c, 'na', '1.20.6', 'TERUG', text)

    def test_short_red_restarts_the_quiet_period(self):
        c = self.ready_for('1.19.12')
        c.upgrade('1.19.12')
        c.after(300, lambda: c.critical.append('X'))
        c.after(330, lambda: c.critical.clear())
        start = c.now
        self.run_it(c, 'na', '1.19.12', 'GO')
        self.assertGreaterEqual(c.now - start, 330 + 360)

    def test_cluster_silent(self):
        c = self.ready_for('1.20.6')
        c.after(60, lambda: setattr(c, 'dead', True))
        self.run_it(c, 'na', '1.20.6', 'TERUG', 'not answered for 5 minutes')

    def test_last_moment(self):
        c = self.ready_for('1.20.6')
        c.now = at('02:52')
        c.upgrade('1.20.6')
        c.after(400, lambda: c.critical.append('X'))
        self.run_it(c, 'na', '1.20.6', 'TERUG', 'still red at 03:05')
        self.assertLessEqual(c.now, at('03:06'))

    def test_extra_verdict_after_the_last_moment(self):
        c = self.ready_for('1.20.6')
        c.fetch('1.20.6')
        c.roll('1.20.6')
        c.now = at('03:10')
        c.critical.append('X')
        c.after(60, lambda: c.critical.clear())
        self.run_it(c, 'na', '1.20.6', 'GO')

    def test_refusal_after_the_step_is_for_a_person(self):
        c = self.ready_for('1.19.12')
        c.refuse = ('ds',)
        self.run_it(c, 'na', '1.19.12', 'STOP', 'refuses')


class Back(Case):
    def test_way_back(self):
        c = self.ready_for('1.20.6')
        c.fetch('1.20.6')
        c.roll('1.20.6')
        c.reasons = ['UpgradeFailed', 'UpgradeFailed']
        c.upgrade('1.19.12')
        c.after(180, lambda: setattr(c, 'reasons', ['UpgradeSucceeded'] * 2))
        self.run_it(c, 'terug', '1.20.6', 'STOP', 'the way back worked: 1.19.12')

    def test_way_back_fails(self):
        c = self.ready_for('1.20.6')
        c.fetch('1.20.6')
        c.roll('1.20.6')
        self.run_it(c, 'terug', '1.20.6', 'STOP', 'NOT green')


class Probes(Case):
    """M1: blackbox-setup-closed measures every 5 minutes, the others every minute."""

    def red(self, c):
        return v.judge({'probes': v.Reader(c.ask).probes()}, {}, '1.19.12',
                       {'probes': {f'{j} {i}': 1 for j, i in ALL_PROBES}, 'xfrm': {}, 'leases': {},
                        'policies': {'count': 1}, 'critical': {}, 'ceph': 0, 'denied': 0})

    def seconds_until_red(self, c):
        start = c.now
        while not self.red(c):
            c.sleep(15)
            self.assertLess(c.now - start, 900)
        return c.now - start

    def test_slow_probe_is_never_falsely_gone(self):
        c = Cluster()
        for _ in range(40):
            self.assertEqual(self.red(c), [])
            c.sleep(15)

    def test_fast_probe_is_not_seen_later(self):
        for what in ('down', 'gone'):
            with self.subTest(what):
                c = Cluster()
                if what == 'down':
                    c.probe_down = True
                else:
                    c.gone[FAST] = c.now
                self.assertLessEqual(self.seconds_until_red(c), 120)

    def test_fallen_slow_probe_is_red_at_its_next_measurement(self):
        c = Cluster()
        c.setup_down = c.now + 1
        self.assertLessEqual(self.seconds_until_red(c), 300)


class SlowProbe(Case):
    """L1: a 5 minute probe that falls right after the roll is seen, wherever its measurements fall."""

    def everywhere(self, command, target, want, text):
        for shift in range(0, 300, 15):
            for fell in (1, 10, 20):
                with self.subTest(shift=shift, fell=fell):
                    c = self.ready_for('1.19.12')
                    c.sleep(shift)
                    if command == 'terug':
                        c.fetch('1.19.12')
                        c.roll('1.19.12')
                    c.upgrade(target)
                    c.setup_down = c.now + 180 + fell
                    self.run_it(c, command, '1.19.12', want, text)

    def test_after_the_step(self):
        self.everywhere('na', '1.19.12', 'TERUG', 'probe down or gone: blackbox-setup-closed')

    def test_after_the_way_back(self):
        self.everywhere('terug', '1.19.8', 'STOP', 'NOT green')


class Waves(Case):
    """M2: a commit on main makes Flux objects briefly not Ready."""

    WAVE = {('Kustomization', 'flux-system', 'cert-manager'), ('Kustomization', 'flux-system', 'cilium'),
            ('HelmRelease', 'default', 'app')}

    def waves(self, c, lasting, every, first=200, count=12):
        for i in range(count):
            c.after(first + i * every, lambda: c.wave.update(self.WAVE))
            c.after(first + i * every + lasting, lambda: c.wave.clear())

    def test_short_waves_do_not_reset_the_green_time(self):
        c = self.ready_for('1.19.12')
        c.upgrade('1.19.12')
        start = c.now
        self.waves(c, lasting=90, every=240)
        self.run_it(c, 'na', '1.19.12', 'GO')
        self.assertLess(c.now - start, 180 + 360 + 180)
        self.assertRegex(self.log[-1], 'HelmRelease/default/app [23]x')
        self.assertIn('Kustomization/flux-system/cert-manager', self.log[-1])

    def test_an_object_that_keeps_falling_is_named_first(self):
        c = self.ready_for('1.19.12')
        c.upgrade('1.19.12')
        flapper = ('HelmRelease', 'default', 'flapper')
        self.waves(c, lasting=60, every=600, first=200, count=1)
        for i in range(3):
            c.after(270 + i * 90, lambda: c.wave.add(flapper))
            c.after(300 + i * 90, lambda: c.wave.discard(flapper))
        self.run_it(c, 'na', '1.19.12', 'GO', 'more than 1: HelmRelease/default/flapper 3x, HelmRelease/default/app 1x')
        self.assertIn('flapper 3x', self.night(c).load('na', '1.19.12')['why'])

    def test_the_way_back_names_them_too(self):
        c = self.ready_for('1.19.12')
        c.fetch('1.19.12')
        c.roll('1.19.12')
        c.upgrade('1.19.8')
        self.waves(c, lasting=60, every=600, first=200, count=1)
        self.run_it(c, 'terug', '1.19.12', 'STOP', 'HelmRelease/default/app 1x')
        self.assertIn('green for 6 minutes', self.log[-1])

    def test_nothing_tolerated_nothing_named(self):
        c = self.ready_for('1.19.12')
        c.upgrade('1.19.12')
        self.run_it(c, 'na', '1.19.12', 'GO')
        self.assertNotIn('not Ready in between', self.log[-1])

    def test_no_go_while_objects_are_still_not_ready(self):
        c = self.ready_for('1.19.12')
        c.upgrade('1.19.12')
        self.waves(c, lasting=120, every=600, first=420, count=1)
        start = c.now
        self.run_it(c, 'na', '1.19.12', 'GO')
        self.assertGreaterEqual(c.now - start, 540)

    def test_object_not_ready_longer_than_3_minutes_is_red(self):
        c = self.ready_for('1.19.12')
        c.upgrade('1.19.12')
        fell, seen = c.now + 200, []
        c.after(200, lambda: c.wave.update(self.WAVE))
        start = c.now
        night = self.night(c)
        night.say = lambda text: (self.log.append(text), seen.append((c.now, text)))
        self.assertEqual(night.run('na', '1.19.12'), 20)
        self.assertIn('Flux objects not Ready', self.log[-1])
        # The margin is 3 minutes: not shorter, and at most two polls longer.
        first_red = next(t for t, text in seen if t >= fell and 'red: ' in text and 'Flux objects not Ready' in text)
        self.assertGreaterEqual(first_red - fell, 180)
        self.assertLessEqual(first_red - fell, 180 + 2 * v.POLL)
        # And the end: 6 minutes quiet plus 5 minutes to settle after the roll, no extra margin.
        self.assertLessEqual(c.now - start, 180 + 360 + 300 + v.POLL)

    def test_cilium_itself_gets_no_grace(self):
        c = self.ready_for('1.19.12')
        c.upgrade('1.19.12')
        c.after(300, lambda: c.wave.add(('HelmRelease', 'kube-system', 'cilium')))
        c.after(330, lambda: c.wave.clear())
        start = c.now
        self.run_it(c, 'na', '1.19.12', 'GO')
        self.assertGreaterEqual(c.now - start, 330 + 360)


class Rules(Case):
    def test_expected_probes_are_the_ones_in_the_manifests(self):
        self.assertEqual(sorted(v.PROBES), sorted(f'{j} {i}' for j, i in ALL_PROBES))
        self.assertEqual({j for (j, _), seconds in ALL_PROBES.items() if seconds > 60}, {v.SLOW_PROBES})

    def test_trial_ignores_the_clock_and_never_counts(self):
        c = Cluster(clock='14:00', day='2026-12-23')
        self.run_it(c, 'vooraf', '1.19.12', 'GO', 'PROEF', trial=True)
        c.now = at('02:05')
        self.run_it(c, 'na', '1.19.12', 'STOP', 'no baseline')

    def test_only_reading_verbs(self):
        c = self.ready_for('1.19.12')
        c.upgrade('1.19.12')
        self.run_it(c, 'na', '1.19.12', 'GO')
        self.assertEqual({a[0] for a in c.calls}, {'get', 'prom', 'alerts'})
        source = (HERE / 'cilium-night-verdict.py').read_text()
        self.assertEqual(source.count('subprocess.run('), 1)
        self.assertIn('subprocess.run([str(GATE)] + args', source)

    def test_says_what_was_not_measured(self):
        self.run_it(Cluster(), 'vooraf', '1.19.12', 'GO')
        self.assertTrue(any('loopback rule' in line for line in self.log))


if __name__ == '__main__':
    unittest.main()
