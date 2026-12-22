#!/usr/bin/env python3
"""Rotate the UniFi mesh key once, at night (tsk-2026-12-21-961).

Never prints a secret: counts, HTTP codes and a redacted error body. The old key stays in memory and is put back
when not every device returns. If the pod dies between the PUT and that check, the old key is gone: git revert only
removes the job. The key serves wireless AP uplinks only and the preflight refuses unless every AP is wired. --dry does GETs only.
Exit 0: not the allowed date (nothing done), rotated, or refused by the controller with nothing changed (see the RESULT line). Exit 1: devices not all up
or rollback needed. Exit 2/3: window or preflight refused, nothing written.
"""
import datetime
import json
import os
import re
import secrets
import ssl
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get('UNIFI_BASE_URL', 'https://172.16.2.1/proxy/network').rstrip('/') + '/api/s/default/'
SECRET_KEY = re.compile(r'(?i)^x_|psk|pass|secret|token|key')
LONG_VALUE = re.compile(r'[A-Fa-f0-9]{16,}|[A-Za-z0-9+/_-]{32,}')
TERMINATION = '/dev/termination-log'
LINES = []


def log(message):
    line = datetime.datetime.now().strftime('%H:%M:%S ') + message
    LINES.append(line)
    print(line, flush=True)
    try:
        with open(TERMINATION, 'w') as handle:  # Kubernetes keeps at most 4096 bytes
            handle.write('\n'.join(LINES)[-4000:])
    except OSError:
        pass


def redact(value, known):
    """An error body without anything that can be a secret; the controller may echo the object back."""
    if isinstance(value, dict):
        return {k: '<redacted>' if SECRET_KEY.search(k) else redact(v, known) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, known) for v in value]
    if isinstance(value, str):
        for secret in filter(None, known):
            value = value.replace(secret, '<redacted>')
        return LONG_VALUE.sub('<redacted>', value)
    return value


def error_text(raw, known):
    """Only the controller's meta block (rc, msg, validationError). The data part and non-JSON bodies can echo
    values that no pattern recognises, so of those only the size is reported."""
    try:
        meta = json.loads(raw)['meta']
    except (ValueError, KeyError, TypeError):
        return f'no meta block, {len(raw)} bytes'
    return json.dumps(redact(meta, known))[:1500]


def put_body(setting, psk):
    return {'_id': setting['_id'], 'x_mesh_psk': psk}


class Unifi:
    def __init__(self, key):
        self.key = key
        self.ctx = ssl._create_unverified_context()  # the controller serves a self-signed certificate

    def call(self, method, path, body=None):
        request = urllib.request.Request(
            BASE + path, method=method, data=None if body is None else json.dumps(body).encode(),
            headers={'X-API-KEY': self.key, 'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(request, context=self.ctx, timeout=30) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()
        except OSError:
            return 0, b''

    def data(self, path):
        code, raw = self.call('GET', path)
        if code != 200:
            return None
        try:
            return json.loads(raw)['data']
        except (ValueError, KeyError, TypeError):
            return None


def state(api):
    devices = api.data('stat/device')
    if devices is None:
        return None
    aps = [d for d in devices if d.get('type') == 'uap']
    return {'aps_not_wired': sum(1 for d in aps if (d.get('uplink') or {}).get('type') != 'wire'),
            'n': len(devices), 'up': sum(1 for d in devices if d.get('state') == 1),
            'wireless_uplink': sum(1 for d in devices if (d.get('uplink') or {}).get('type') == 'wireless')}


def wait_all_up(api, count, timeout=600, pause=15):
    end = time.time() + timeout
    while time.time() < end:
        now = state(api)
        if now and now['n'] == count and now['up'] == count:
            return True
        time.sleep(pause)
    log(f'not all devices up after {timeout}s: {state(api)}')
    return False


def run(api, dry, settle=60):
    base = state(api)
    setting = api.data('rest/setting/connectivity')
    readable = bool(setting and setting[0].get('_id') and setting[0].get('x_mesh_psk'))
    if (not base or not base['n'] or base['up'] != base['n'] or base['wireless_uplink'] or base['aps_not_wired']
            or not readable):
        log(f'ABORT preflight: devices={base} setting_readable={readable}')
        return 3
    old = setting[0]
    body = put_body(old, secrets.token_hex(16))
    path = 'rest/setting/connectivity/' + old['_id']
    known = [old.get('x_mesh_psk'), body['x_mesh_psk'], api.key]
    log(f'preflight devices={base} put_fields={sorted(body)}')
    if dry:
        log('RESULT=DRY no writes')
        return 0

    code, raw = api.call('PUT', path, body)
    log(f'mesh key PUT http={code}')
    accepted = code == 200
    if not accepted:
        log('error body: ' + error_text(raw, known))
    else:
        time.sleep(settle)
    healthy = wait_all_up(api, base['n'])
    after = api.data('rest/setting/connectivity')
    stored = after[0].get('x_mesh_psk') if after else None
    changed = None if stored is None else stored != old['x_mesh_psk']
    rotated = accepted and stored == body['x_mesh_psk']
    # Put the old key back when a device stays away or the stored key is neither the old nor the new one.
    if (not healthy and changed is not False) or (changed and not rotated):
        code, raw = api.call('PUT', path, put_body(old, old['x_mesh_psk']))
        log(f'ROLLBACK http={code}' + ('' if code == 200 else ' error: ' + error_text(raw, known)))
        back = wait_all_up(api, base['n'])
        log('RESULT=' + ('ROLLED_BACK' if code == 200 and back else 'ROLLBACK_FAILED'))
        return 1
    log(f'devices={state(api)} changed={changed}')
    if rotated and healthy:
        log('RESULT=ROTATED')
        return 0
    log('RESULT=NOT_ROTATED' if changed is False else 'RESULT=UNKNOWN')
    return 0 if healthy and changed is False else 1


def main():
    dry = '--dry' in sys.argv[1:]
    now = datetime.datetime.now()
    if not dry and now.strftime('%F') != os.environ.get('ALLOWED_DATE'):
        log('RESULT=SKIPPED not the allowed date, nothing done')
        return 0
    if not dry and not 3 <= now.hour < 5:
        log('ABORT: outside 03:00-05:00')
        return 2
    key = os.environ.get('UNIFI_API_KEY', '').strip()
    if not key:
        log('ABORT: no UNIFI_API_KEY')
        return 3
    return run(Unifi(key), dry)


if __name__ == '__main__':
    sys.exit(main())
