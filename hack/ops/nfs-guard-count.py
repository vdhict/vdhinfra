#!/usr/bin/env python3
"""nfs-guard (tsk-2026-12-21-137): how often did the rule fire since the baseline, per API server?

Reads Prometheus through pka-gate-kube (read only). Counters live in each API server and restart at zero, so the
hits are summed from the history: every step up, the first value of a new series, and the full value after a
restart of that server. A hit between the last scrape and a restart is lost.

    nfs-guard-count.py [--since EPOCH]     exit 0: no hits and complete; 1: hits; 2: cannot tell
"""
import argparse
import json
import os
import subprocess
import sys
import time

# Baseline: 22-12 23:45 Europe/Amsterdam, after the last proof runs of this rule (hits until then are known tests).
BASELINE = 1797979500
SERVERS = 3
STEP = 60          # a coarse step puts a hit from just before the baseline after it
GATE = os.path.expanduser('~/pka-larry-session/bin/pka-gate-kube')
HITS = 'apiserver_validating_admission_policy_check_total{policy=~"nfs-guard.*",enforcement_action="audit"}'
DENY = 'apiserver_validating_admission_policy_check_total{policy=~"nfs-guard.*",enforcement_action="deny"}'


def prom(*args):
    out = subprocess.run([GATE, 'prom', *args], capture_output=True, text=True, timeout=120)
    if out.returncode != 0:
        raise RuntimeError('pka-gate-kube prom: ' + (out.stderr or out.stdout).strip()[:300])
    data = json.loads(out.stdout)
    if data.get('status') != 'success':
        raise RuntimeError('Prometheus: ' + str(data)[:300])
    return data['data']['result']


def hits(series, starts, since):
    """{(instance, policy, action): hits after `since`}. series and starts are Prometheus range results."""
    restarts = {}   # instance -> times of a (re)start
    for s in starts:
        restarts.setdefault(s['metric']['instance'], set()).update(float(v) for _, v in s['values'])
    out = {}
    for s in series:
        m = s['metric']
        key = (m['instance'], m['policy'], m.get('enforcement_action', ''), m.get('error_type', ''))
        last_t = last_v = None
        n = 0
        for t, v in s['values']:
            t, v = float(t), float(v)
            if t <= since:
                last_t, last_v = t, v
                continue
            restarted = last_t is not None and any(last_t < r <= t for r in restarts.get(key[0], ()))
            if last_v is None or restarted or v < last_v:
                n += v
            else:
                n += v - last_v
            last_t, last_v = t, v
        total = out.get(key[:3], 0)
        out[key[:3]] = total + int(n)
    return out


def coverage(counts, window_s, interval_s=60):
    """{instance: share of the window with a scrape}; `counts` is count_over_time(up == 1)."""
    return {r['metric']['instance']: float(r['value'][1]) / (window_s / interval_s) for r in counts}


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument('--since', type=int, default=BASELINE)
    a = p.parse_args(argv)
    now = int(time.time())
    window = now - a.since
    if a.since <= 0 or window <= 0:
        print('CANNOT TELL: give --since, a time in the past')
        return 2
    step = max(STEP, -(-window // 10000 // 60) * 60)   # Prometheus gives at most 11000 points
    try:
        # a whole number of steps, so the last point of the range is now; minutes: the gate takes at most five digits
        span = '%dm' % (-(-(window + 2 * step) // step) * (step // 60))
        series = prom('range', HITS, '--since', span, '--step', '%ds' % step) + \
            prom('range', DENY, '--since', span, '--step', '%ds' % step)
        starts = prom('range', 'process_start_time_seconds{job="apiserver"}', '--since', span, '--step', '%ds' % step)
        # one sample a minute of up==1, so the share does not depend on the scrape interval
        up = prom('query', 'count_over_time((up{job="apiserver"} == 1)[%ds:1m])' % window)
    except (RuntimeError, ValueError, KeyError, OSError, subprocess.SubprocessError) as e:
        print('CANNOT TELL: %s' % e)
        return 2
    cov = coverage(up, window)
    res = hits(series, starts, a.since)
    print('nfs-guard since %s (%.1f days)' % (time.strftime('%d-%m %H:%M', time.localtime(a.since)), window / 86400))
    for inst in sorted(cov):
        mine = {k: v for k, v in res.items() if k[0] == inst}
        print('  %s: scraped %d%%, hits %d %s' % (inst, round(100 * min(cov[inst], 1)), sum(mine.values()),
              ' '.join('%s/%s=%d' % (k[1], k[2], v) for k, v in sorted(mine.items()) if v)))
    total = sum(res.values())
    if total:
        print('HITS: %d. Find the namespace and object before enforcing.' % total)
        return 1
    if len(cov) < SERVERS or min(cov.values()) < 0.95:
        print('CANNOT TELL: not all %d API servers were scraped for the whole window' % SERVERS)
        return 2
    print('NO HITS on %d API servers. Also check that the policy is still in place (nfs-guard-proof.sh audit,'
          ' after this count).' % len(cov))
    return 0


if __name__ == '__main__':
    sys.exit(main())
