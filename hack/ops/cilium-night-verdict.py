#!/usr/bin/env python3
"""Verdict for the Cilium night (tsk-2026-12-21-135; docs/runbooks/cilium-1.20-and-k8s-1.36-nights.md, section 4).

Reads only, through pka-gate-kube (get, prom, alerts). Heph runs it in the attended laptop session of that night and types
every write himself: merging the step PRs, and the way back of section 4.4. Where the runbook is stricter, it wins.

  cilium-night-verdict.py vooraf --to 1.19.12   may the step PR be merged?      GO or STOP; a GO stores the baseline
  cilium-night-verdict.py na     --to 1.19.12   right after the merge: watch    GO, STOP or TERUG
  cilium-night-verdict.py terug  --to 1.19.12   after revert PR and resume      STOP (night over; says healthy or not)
  The same three with --to 1.20.6.
  --proef: daytime rehearsal, no clock and no order check; its result never counts for the night.
  --nacht YYYY-MM-DD: another night than 2026-12-29. --state DIR: where baseline and results are kept.

Last line: `UITSLAG: <GO|STOP|TERUG> <reason>`. Exit 0 GO, 10 STOP, 20 TERUG; anything else means STOP.
  GO     vooraf: merge the step PR now, after the hand checks listed above are green too (the NOT MEASURED list that is
         printed above the UITSLAG). na: the step is good, after the hand checks listed above are green too; run vooraf
         for the next one.
  STOP   merge nothing more. Nothing to undo, or a person has to look.
  TERUG  go back now, by section 4.4 of the runbook. Helm busy or red: let its own rollback finish first. Helm green: roll
         back by hand. After the revert PR and `flux resume`, run `terug`.
`na` can take up to 45 minutes: run it in the background and wait for the UITSLAG line.
"""
import argparse
import datetime
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

GATE = Path.home() / 'pka-larry-session/bin/pka-gate-kube'
NIGHT = '2026-12-29'
NODES = 6
# The quiet time must be longer than the 5 minutes between two measurements of the slowest probes: at exactly 5 minutes a
# probe that falls right after the roll can be missed.
QUIET = 360
# before: version that must run before the step. last: latest local time to start. quiet: seconds all green in a row.
STEPS = {
    '1.19.12': {'before': '1.19.8', 'last': '02:15', 'quiet': QUIET, 'previous': None},
    '1.20.6': {'before': '1.19.12', 'last': '02:40', 'quiet': 600, 'previous': '1.19.12'},
}
FIRST = '02:00'
POLL = 15
PRE_LIMIT = 600       # a Flux wave may be running; wait this long for all green
PICKUP_LIMIT = 600    # merge, deploy branch, Flux: until the new chart is fetched
ROLL_LIMIT = 900      # from the fetched chart to six new agents
SETTLE_LIMIT = 300    # on top of the quiet period
DECIDE = '03:05'      # local; still red then means back now: the postgres16 backup runs at 03:30
BLIND_LIMIT = 300     # no answer from the API at all, after a step
BASELINE_MAX_AGE = 3600
FRESH = 120           # seconds; a lease is renewed every few seconds, measured age under 30
# Probe jobs that measure every 5 minutes (measured 22-12-2026; all others measure every minute or faster). Their last
# value is read over 6 minutes; the others over 2, so that a fallen or vanished one is not seen later.
SLOW_PROBES = 'blackbox-setup-closed'
# Every probe that must be there before a step: job and instance, as in the Probe manifests (a test compares the two). One
# that is missing before the step is not in the baseline either, so nobody would miss it afterwards.
PROBES = (
    'blackbox-esphome-pqc-proxy http://esphome-pqc-proxy.home-automation.svc.cluster.local:8080/',
    'blackbox-forge-http http://forgejo-http.devtools.svc.cluster.local:3000/api/healthz',
    'blackbox-forge-http https://forge.bluejungle.net/api/healthz',
    'blackbox-forge-ssh 172.16.2.248:22',
    'blackbox-lan-hosts 172.16.2.200:22',
    'blackbox-lan-hosts 172.16.2.201:22',
    'blackbox-lan-hosts 172.16.2.246:2049',
    'blackbox-lan-hosts 172.16.2.246:5001',
    'blackbox-music-assistant-pqc-proxy http://music-assistant-pqc-proxy.home-automation.svc.cluster.local:8080/',
    'blackbox-pikvm-https https://pikvm.bluejungle.net/login/',
    'blackbox-pikvm-icmp 172.16.3.115',
    'blackbox-setup-closed http://dispatcharr.dispatcharr.svc.cluster.local:9191/api/accounts/initialize-superuser/',
    'blackbox-setup-closed http://jellyfin.jellyfin.svc.cluster.local:8096/System/Info/Public',
    'blackbox-tcp slzb.vdh.lan:6638',
)
# A commit on main makes a wave of Flux objects not Ready (measured up to 96). After a step such an object only counts
# when it stays not Ready this long. Cilium's own HelmRelease gets no such time.
FLUX_GRACE = 180
CILIUM_RELEASE = 'HelmRelease/kube-system/cilium'
# IPsec errors per second per node that are never red. Measured 20 to 22-12-2026, highest 5 minute rate: 51 for
# state_protocol (packets outside the replay window, bursts in normal use), 0.03 for every other kind.
XFRM_FLOOR = {'state_protocol': 60.0}
XFRM_FLOOR_OTHER = 0.5
DENIED_FLOOR = 1.0    # policy drops per second that are never red (measured day maximum 0.7)
GO, STOP, BACK = 'GO', 'STOP', 'TERUG'
EXIT = {GO: 0, STOP: 10, BACK: 20}
NOT_MEASURED = (
    'pod to pod sweep and a new pod on every worker (needs exec and create); read instead: cilium health between nodes',
    'loopback rule 127.0.0.0/8 on every node, tsk-2026-12-21-505 (needs exec: ip route get 127.0.0.1 mark 0xb00)',
    'cilium-dbg status and encrypt status (needs exec); read instead: IPsec keys and error counters from Prometheus',
    'etcd snapshot before the first step (needs talosctl)',
    'blocks still block, section 4.3 item 8 (needs exec and a throwaway pod)',
    'DNS from a pod with a toFQDNs policy, and the home canary',
    'ARP answer per address on the LAN; read instead: one renewed lease per LoadBalancer service, and the probes',
    'restart of one agent at the end (is a write)',
    'retries: 0 in the HelmRelease (the gate hides its spec): check the diff of the step PR',
)


class Refused(Exception):
    """The gate does not allow this reading: a stop, never a reason for another route."""


class Unread(Exception):
    """No usable answer this time."""


def gate(args):
    try:
        done = subprocess.run([str(GATE)] + args, capture_output=True, text=True, timeout=130)
    except (OSError, subprocess.TimeoutExpired) as why:
        raise Unread(type(why).__name__) from why
    if done.returncode == 2 or 'refused:' in done.stderr:
        raise Refused(' '.join(args[:3]))
    if done.returncode != 0:
        raise Unread(f'exit {done.returncode}')
    try:
        return json.loads(done.stdout)
    except ValueError as why:
        raise Unread('no JSON') from why


def ready(obj):
    return next((c['status'] == 'True' for c in (obj.get('status') or {}).get('conditions') or []
                 if c['type'] == 'Ready'), False)


def tag(image):
    return image.split('@')[0].rpartition(':')[2].lstrip('v')


class Reader:
    """One method per reading; each returns plain data. An empty answer where data must exist is Unread, never green."""

    def __init__(self, ask=gate):
        self.ask = ask

    def items(self, *args):
        found = self.ask(['get'] + list(args) + ['-o', 'json']).get('items')
        if not found:
            raise Unread('empty list')
        return found

    def prom(self, query, empty_ok=False):
        answer = self.ask(['prom', 'query', query])
        if answer.get('status') != 'success':
            raise Unread('query failed')
        rows = [(r['metric'], float(r['value'][1])) for r in answer['data']['result']]
        if not rows and not empty_ok:
            raise Unread('no series')
        return rows

    def nodes(self):
        return {n['metadata']['name']: ready(n) for n in self.items('nodes')}

    def daemonset(self):
        ds = self.ask(['get', 'ds', 'cilium', '-n', 'kube-system', '-o', 'json'])
        st = ds['status']
        return {'current': st.get('observedGeneration') == ds['metadata']['generation'],
                'desired': st.get('desiredNumberScheduled', 0), 'updated': st.get('updatedNumberScheduled', 0),
                'ready': st.get('numberReady', 0)}

    def agents(self):
        out = []
        for pod in self.items('pods', '-n', 'kube-system', '-l', 'k8s-app=cilium'):
            status = pod.get('status') or {}
            boxes = (status.get('initContainerStatuses') or []) + (status.get('containerStatuses') or [])
            out.append({'name': pod['metadata']['name'], 'node': pod['spec'].get('nodeName'),
                        'version': tag(pod['spec']['containers'][0]['image']), 'ready': ready(pod),
                        'restarts': sum(b.get('restartCount', 0) for b in boxes),
                        'crash': any(((b.get('state') or {}).get('waiting') or {}).get('reason') == 'CrashLoopBackOff'
                                     for b in boxes)})
        return out

    def deployments(self):
        out = {}
        for dep in self.items('deploy', '-n', 'kube-system'):
            name = dep['metadata']['name']
            if name in ('cilium-operator', 'hubble-relay', 'hubble-ui'):
                st, want = dep.get('status') or {}, dep['spec'].get('replicas', 1)
                out[name] = {'ok': st.get('observedGeneration') == dep['metadata']['generation'] and
                             st.get('readyReplicas', 0) == st.get('updatedReplicas', 0) == want > 0,
                             'version': tag(dep['spec']['template']['spec']['containers'][0]['image'])}
        return out

    def release(self):
        hr = self.ask(['get', 'hr', 'cilium', '-n', 'kube-system', '-o', 'json'])
        status = hr['status']
        last = (status.get('history') or [{}])[0]
        return {'ready': ready({'status': status}), 'chart': last.get('chartVersion'), 'state': last.get('status'),
                'reasons': [c.get('reason') for c in status.get('conditions') or []],
                'suspended': bool((hr.get('spec') or {}).get('suspend'))}

    def chart(self):
        status = self.ask(['get', 'ocirepository', 'cilium', '-n', 'kube-system', '-o', 'json'])['status']
        return ((status.get('artifact') or {}).get('revision') or '').split('@')[0]

    def flux(self):
        return sorted(f"{i['kind']}/{i['metadata'].get('namespace')}/{i['metadata']['name']}"
                      for i in self.items('ks,hr', '-A')
                      if not (i.get('spec') or {}).get('suspend') and not ready(i))

    def policies(self):
        found = self.items('cnp,ccnp', '-A')
        return {'count': len(found), 'bad': sorted(
            f"{p['metadata'].get('namespace', '')}/{p['metadata']['name']}" for p in found
            if not any(c['type'] == 'Valid' and c['status'] == 'True'
                       for c in (p.get('status') or {}).get('conditions') or []))}

    def health(self):
        rows = self.prom('min by (node, type) (cilium_node_health_connectivity_status{status="reachable"})')
        return {f"{m['node']} {m['type']}": v for m, v in rows}

    def keys(self):
        return {m['node']: v for m, v in self.prom('min by (node) (cilium_ipsec_keys)')}

    def xfrm(self):
        rows = self.prom('sum by (node, error) (rate(cilium_ipsec_xfrm_error[5m]))')
        return {f"{m['node']} {m['error']}": v for m, v in rows}

    def leases(self):
        """LoadBalancer service -> number of renewed leases, old and new name together."""
        services = self.prom('max by (namespace, service) '
                             '(kube_service_status_load_balancer_ingress{job="kube-state-metrics", ip!=""})')
        rows = self.prom('max by (lease) (kube_lease_renew_time{job="kube-state-metrics", namespace="kube-system", '
                         f'lease=~"cilium-l2announce.+"}} > time() - {FRESH})', empty_ok=True)
        held = {m['lease'] for m, _ in rows}
        out = {}
        for m, _ in services:
            old = f"cilium-l2announce-{m['namespace']}-{m['service']}"
            new = f"cilium-l2announce-{m['namespace']}.{m['service']}"
            out[f"{m['namespace']}/{m['service']}"] = {'old': old in held, 'new': new in held}
        return out

    def probes(self):
        rows = self.prom(f'max by (job, instance) (max_over_time(probe_success{{job!="{SLOW_PROBES}"}}[2m]) '
                         f'or last_over_time(probe_success{{job="{SLOW_PROBES}"}}[6m]))')
        return {f"{m.get('job')} {m.get('instance')}": v for m, v in rows}

    def critical(self):
        found = self.ask(['alerts'])
        if not found:
            raise Unread('no alerts at all, not even Watchdog')
        return {a['fingerprint']: a['labels'].get('alertname') for a in found
                if a['labels'].get('severity') == 'critical'}

    def ceph(self):
        return max(v for _, v in self.prom('ceph_health_status'))

    def denied(self):
        return self.prom('sum(rate(cilium_drop_count_total{reason="Policy denied"}[5m])) or vector(0)')[0][1]

    def alert_rule(self):
        """True when Prometheus has loaded the L2 rules that know the new lease name."""
        rules = [r for g in self.ask(['prom', 'rules'])['data']['groups'] for r in g['rules']
                 if r['name'].startswith('CiliumL2AnnounceLeaseMissing')]
        return len(rules) == 2 and all('lease_dotted' in r['query'] and r['health'] == 'ok' for r in rules)

    READINGS = ('nodes', 'daemonset', 'agents', 'deployments', 'release', 'chart', 'flux', 'policies', 'health', 'keys',
                'xfrm', 'leases', 'probes', 'critical', 'ceph', 'denied', 'alert_rule')

    def snapshot(self):
        facts, unread = {}, {}
        for name in self.READINGS:
            try:
                facts[name] = getattr(self, name)()
            except Unread as why:
                unread[name] = str(why)
            except (KeyError, TypeError, ValueError, IndexError, AttributeError) as why:
                unread[name] = f'unexpected answer ({type(why).__name__})'
        return facts, unread


def judge(facts, unread, version, base=None, tolerated=()):
    """Everything that is not green, as text. With a baseline: compared to it; without: absolute (before the step).
    `tolerated`: Flux objects that are not Ready only since shortly."""
    red = [f'not readable: {name} ({why})' for name, why in unread.items()]

    def look(name, test):
        if name in facts:
            red.extend(test(facts[name]))

    look('nodes', lambda n: ([f'{len(n)} nodes, want {NODES}'] if len(n) != NODES else []) +
         [f'node {k} not Ready' for k, ok in n.items() if not ok])
    look('daemonset', lambda d: [] if d['current'] and d['desired'] == d['updated'] == d['ready'] == NODES else
         [f"cilium agents updated {d['updated']}, ready {d['ready']} of {d['desired']}"])
    look('agents', lambda pods: ([f'{len(pods)} agent pods, want {NODES}'] if len(pods) != NODES else []) +
         [f"agent on {p['node']} runs {p['version']}, want {version}" for p in pods if p['version'] != version] +
         [f"agent on {p['node']} not Ready" for p in pods if not p['ready']] +
         ([f"agent on {p['node']} restarted {p['restarts']} times" for p in pods if p['restarts']] if base else []))
    look('deployments', lambda deps: [f'{n} missing' for n in ('cilium-operator', 'hubble-relay', 'hubble-ui')
                                      if n not in deps] +
         [f'{n} not ready' for n, d in deps.items() if not d['ok']] +
         [f"{n} runs {d['version']}, want {version}" for n, d in deps.items()
          if n != 'hubble-ui' and d['version'] != version])
    look('release', lambda r: [] if r['ready'] and r['chart'] == version and r['state'] == 'deployed' else
         [f"HelmRelease cilium: chart {r['chart']} {r['state']}, ready {r['ready']}"])
    look('release', lambda r: ['HelmRelease cilium is suspended'] if r['suspended'] else [])
    look('chart', lambda c: [] if c == version else [f'chart source holds {c or "nothing"}, want {version}'])
    look('flux', lambda all_: [f'{len(bad)} Flux objects not Ready: ' + ', '.join(bad[:4])]
         if (bad := [o for o in all_ if o not in tolerated]) else [])
    look('policies', lambda p: [f"{len(p['bad'])} Cilium policies not Valid: " + ', '.join(p['bad'][:4])] if p['bad'] else [])
    look('health', lambda h: ([f'cilium health reported by {len(h)} of {2 * NODES} views'] if len(h) != 2 * NODES else [])
         + [f'{k}: reaches {v:.0f} of {NODES}' for k, v in h.items() if v < NODES])
    look('keys', lambda k: [] if len(k) == NODES and all(v >= 1 for v in k.values()) else
         [f'IPsec keys in use on {sum(v >= 1 for v in k.values())} of {NODES} nodes'])
    before = (base or {}).get('xfrm', {})
    look('xfrm', lambda x: ([] if len({k.split()[0] for k in x}) == NODES else ['IPsec counters missing for a node']) +
         [f'IPsec errors {k}: {v:.2f} per second' for k, v in x.items() 
          if v > max(XFRM_FLOOR.get(k.split()[-1], XFRM_FLOOR_OTHER), 2 * before.get(k, 0))])
    look('leases', lambda all_: [f'{svc}: {"two leases renewed" if n["old"] else "no renewed lease"}'
                                 for svc, n in all_.items() if n['old'] == n['new']])
    if base:
        look('policies', lambda p: [] if p['count'] == base['policies']['count'] else
             [f"{p['count']} Cilium policies, before {base['policies']['count']}"])
        look('leases', lambda all_: [f'{svc}: no longer a LoadBalancer service with an address'
                                     for svc in base['leases'] if svc not in all_])
        look('probes', lambda p: [f'probe down or gone: {k}' for k, v in base['probes'].items() if v and not p.get(k)])
        look('critical', lambda c: [f'new critical alert: {n}' for f, n in c.items() if f not in base['critical']])
        look('ceph', lambda c: [f'Ceph health {c:.0f}, before {base["ceph"]:.0f}'] if c > base['ceph'] else [])
        look('denied', lambda d: [f'policy drops {d:.2f} per second, before {base["denied"]:.2f}']
             if d > max(DENIED_FLOOR, 2 * base['denied']) else [])
    else:
        look('probes', lambda p: ([f'{len(gone)} of {len(PROBES)} probes missing: ' + ', '.join(gone)]
                                  if (gone := [k for k in PROBES if k not in p]) else []) +
             [f'probe down: {k}' for k, v in p.items() if not v])
        look('critical', lambda c: [f'critical alert: {n}' for n in c.values()])
        look('ceph', lambda c: [f'Ceph health {c:.0f}, want 0'] if c else [])
        look('alert_rule', lambda ok: [] if ok else ['L2 lease alerts do not know the new lease name yet (B1)'])
    return red


def failed(facts, version):
    """Signs that waiting makes no sense: the step is lost."""
    out = [f"agent on {p['node']} in CrashLoopBackOff" for p in facts.get('agents', []) if p['crash']]
    release = facts.get('release')
    if release and facts.get('chart') == version:
        bad = {'UpgradeFailed', 'RollbackSucceeded', 'RollbackFailed', 'RetriesExceeded', 'TestFailed'}
        out += [f'HelmRelease cilium: {r}' for r in dict.fromkeys(release['reasons']) if r in bad]
    return out


def nodes_without_agent(facts):
    if 'agents' not in facts or 'nodes' not in facts:
        return 0
    return len(set(facts['nodes']) - {p['node'] for p in facts['agents'] if p['ready']})


def tolerated_text(times):
    """All of them by name, the most frequent first: one that keeps falling and coming back is for a person to judge."""
    if not times:
        return ''
    return '. Flux objects that were not Ready in between, look at the ones with more than 1: ' + ', '.join(
        f'{name} {n}x' for name, n in sorted(times.items(), key=lambda item: (-item[1], item[0])))


class Night:
    def __init__(self, reader, state, night=NIGHT, trial=False, sleep=time.sleep, now=time.time, say=print):
        self.reader, self.state, self.night, self.trial = reader, Path(state), night, trial
        self.sleep, self.now, self.say = sleep, now, say

    def local(self):
        return datetime.datetime.fromtimestamp(self.now(), ZoneInfo('Europe/Amsterdam'))

    def past_decision(self):
        return f'{self.local():%Y-%m-%d %H:%M}' >= f'{self.night} {DECIDE}'

    def file(self, kind, version):
        return self.state / f"{self.night}{'-proef' if self.trial else ''}-{kind}-{version}.json"

    def load(self, kind, version):
        try:
            return json.loads(self.file(kind, version).read_text())
        except (OSError, ValueError):
            return None

    def store(self, kind, version, data):
        self.state.mkdir(parents=True, exist_ok=True)
        target = self.file(kind, version)
        temp = target.with_suffix('.tmp')
        temp.write_text(json.dumps(data | {'time': self.now()}))
        os.replace(temp, target)

    def look(self, version, base=None, since=None, times=None):
        """`since` (object -> first seen not Ready) switches the grace for Flux waves on; `times` (object -> how often it
        fell and was tolerated) is filled along."""
        facts, unread = self.reader.snapshot()
        young = ()
        if since is not None and 'flux' in facts:
            now = self.now()
            for name in set(since) - set(facts['flux']):
                del since[name]
            for name in set(facts['flux']) - set(since):
                since[name] = now
                if times is not None and name != CILIUM_RELEASE:
                    times[name] = times.get(name, 0) + 1
            young = [o for o in facts['flux'] if now - since[o] < FLUX_GRACE and o != CILIUM_RELEASE]
        red = judge(facts, unread, version, base, young)
        text = 'all green' if not red else f'{len(red)} red: ' + '; '.join(red[:6])
        if young:
            text += f' ({len(young)} Flux objects shortly not Ready, tolerated)'
        self.say(f'{self.local():%H:%M:%S} {text}')
        return facts, unread, red, young

    def closed(self, version):
        """Why the step may not start now, or None."""
        clock = self.local()
        if self.trial:
            return None
        if f'{clock:%Y-%m-%d}' != self.night:
            return f'today is {clock:%Y-%m-%d}, the night is {self.night}'
        if not FIRST <= f'{clock:%H:%M}' <= STEPS[version]['last']:
            return f"{clock:%H:%M} is outside {FIRST} to {STEPS[version]['last']} for this step"
        return None

    def before(self, version):
        step = STEPS[version]
        previous = step['previous']
        # A new pre-check replaces the old baseline, also when it ends in STOP.
        self.file('vooraf', version).unlink(missing_ok=True)
        if previous and not self.trial and (self.load('na', previous) or {}).get('verdict') != GO:
            return STOP, f'the step to {previous} has no GO in this night'
        start = self.now()
        while True:
            why = self.closed(version)
            if why:
                return STOP, why
            facts, _, red, _ = self.look(step['before'])
            why = self.closed(version)  # the reading itself takes time
            if not red and not why:
                self.store('vooraf', version, {'facts': facts})
                return GO, (f'merge the step PR to {version} now, after the hand checks listed above are green too; '
                            f'then run: na --to {version}')
            if why or self.now() - start >= PRE_LIMIT:
                return STOP, 'not green in time, nothing was changed: ' + '; '.join(red[:6] or [why])
            self.sleep(POLL)

    def after(self, version):
        saved = self.load('vooraf', version)
        self.file('na', version).unlink(missing_ok=True)
        if not saved:
            return STOP, 'no baseline: run vooraf first. If the PR is merged already, a person has to look'
        if self.now() - saved['time'] > BASELINE_MAX_AGE:
            return STOP, 'the baseline is older than an hour. If the PR is merged already, a person has to look'
        verdict, why = self.watch(version, saved['facts'], STEPS[version]['quiet'])
        self.store('na', version, {'verdict': verdict, 'why': why})
        return verdict, why

    def back(self, version):
        saved = self.load('vooraf', version)
        if not saved:
            return STOP, 'no baseline, so the way back cannot be judged: a person has to look'
        target = STEPS[version]['before']
        verdict, why = self.watch(target, saved['facts'], QUIET, undo=True)
        if verdict == GO:
            return STOP, f'the way back worked: {why}. The night ends here'
        return STOP, f'the way back is NOT green, a person has to look now: {why}'

    def watch(self, version, base, quiet, undo=False):
        start, fetched, rolled, green, blind, thin = self.now(), None, None, None, None, 0
        late = self.past_decision()  # the extra verdict at the end of the night gets its normal time
        since, times = {}, {}
        while True:
            facts, unread, red, young = self.look(version, base, since, times)
            now = self.now()
            lost = failed(facts, version)
            # After a revert the old failure stays in the conditions until Flux has run again.
            if lost and not undo:
                return BACK, '; '.join(lost)
            # One poll can fall between the old and the new pod of the node that is being replaced.
            thin = thin + 1 if nodes_without_agent(facts) >= 2 else 0
            if thin >= 2 and not undo:
                return BACK, 'two or more nodes without a Ready agent, twice in a row'
            if 'nodes' not in facts:
                blind = blind or now
                if now - blind >= BLIND_LIMIT:
                    return BACK, 'the cluster has not answered for 5 minutes'
            else:
                blind = None
            if fetched is None and facts.get('chart') == version:
                fetched = now
            ds = facts.get('daemonset')
            if rolled is None and fetched is not None and ds and facts.get('agents') and ds['current'] and \
                    ds['ready'] == ds['updated'] == NODES and all(p['version'] == version for p in facts['agents']):
                rolled = now
            green = None if red else green or now
            calm = green is not None and now - green >= quiet
            if calm and not young:  # no GO while an object is still not Ready
                good = '' if undo else '; the step is good after the hand checks listed above are green too'
                return GO, (f'{version} runs on all nodes and everything was green for {quiet // 60} minutes{good}'
                            + tolerated_text(times))
            detail = '; '.join(red[:6]) or 'green, but not long enough'
            if red and not undo and not self.trial and not late and self.past_decision():
                return BACK, f'still red at {DECIDE}, the last moment to decide: {detail}'
            if fetched is None and now - start >= PICKUP_LIMIT:
                return BACK, (f'Flux did not pick the step up in {PICKUP_LIMIT // 60} minutes, '
                              f'and it must not land later: {detail}')
            if fetched is not None and rolled is None and now - fetched >= ROLL_LIMIT:
                return BACK, f'the roll was not done in {ROLL_LIMIT // 60} minutes: {detail}'
            if rolled is not None and now - rolled >= quiet + SETTLE_LIMIT + (FLUX_GRACE if calm else 0):
                return BACK, f'not steadily green after the roll: {detail}'
            self.sleep(POLL)

    def run(self, command, version):
        try:
            verdict, why = {'vooraf': self.before, 'na': self.after, 'terug': self.back}[command](version)
        except Refused as what:
            verdict, why = STOP, f'pka-gate-kube refuses a reading ({what}): judge by hand'
        self.say('NOT MEASURED, the gate does not allow it:')
        for item in NOT_MEASURED:
            self.say(f'  {item}')
        self.say(f"UITSLAG: {verdict} {'(PROEF, does not count) ' if self.trial else ''}{why}")
        return EXIT[verdict]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('vooraf', 'na', 'terug'))
    parser.add_argument('--to', required=True, choices=sorted(STEPS))
    parser.add_argument('--proef', action='store_true')
    parser.add_argument('--nacht', default=NIGHT, type=lambda t: datetime.date.fromisoformat(t).isoformat())
    parser.add_argument('--state', default=Path.home() / '.local/state/cilium-night')
    args = parser.parse_args(argv)
    say = lambda text: print(text, flush=True)  # noqa: E731 (the log is read while it runs)
    return Night(Reader(), args.state, args.nacht, args.proef, say=say).run(args.command, args.to)


if __name__ == '__main__':
    sys.exit(main())
