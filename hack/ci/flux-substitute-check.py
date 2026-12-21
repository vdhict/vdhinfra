#!/usr/bin/env python3
"""Fail when Flux's strict post-build substitution would fail (tsk-2026-12-21-104).

Why: on 2026-12-21 a shell expansion with braces in a ConfigMap, without the annotation
kustomize.toolkit.fluxcd.io/substitute: disabled, put cluster-apps on "post build failed", so no app could deploy.

What it does, per Flux Kustomization, as kustomize-controller does it: render the path with kustomize, drop the objects
that switched substitution off, and run the rest through Flux's own `flux envsubst --strict` with the variable NAMES the
cluster knows (cluster-settings, the key names of cluster-secrets.sops.yaml, spec.postBuild.substitute). Values are
dummies, nothing is decrypted. The root cluster-apps (kubernetes/main/apps) is checked with the global names only.

Needs flux and kustomize on PATH (override: FLUX, KUSTOMIZE) and PyYAML. Usage: flux-substitute-check.py [repo-root]
Exit 0 clean, 1 findings, 2 the check itself could not run.
"""
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

try:
    import yaml
except ImportError as error:  # exit 1 means findings, so never leave with the default code
    print(f'flux-substitute-check: could not check: {error}', file=sys.stderr)
    sys.exit(2)

FLUX, KUSTOMIZE = os.environ.get('FLUX', 'flux'), os.environ.get('KUSTOMIZE', 'kustomize')
APPS = 'kubernetes/main/apps'
SWITCH = 'kustomize.toolkit.fluxcd.io/substitute'
# YAML 1.2 style tags such as "=" crash the safe loader; objects are only read here, never written back.
Loader = getattr(yaml, 'CSafeLoader', yaml.SafeLoader)
Loader.yaml_implicit_resolvers = {k: [r for r in v if r[0] != 'tag:yaml.org,2002:value']
                                  for k, v in Loader.yaml_implicit_resolvers.items()}


class CheckError(Exception):
    pass


def docs(text):
    """Split a rendered stream in (parsed object, its own text)."""
    out = []
    for part in ('\n' + text).split('\n---\n'):
        if part.strip():
            obj = yaml.load(part, Loader=Loader)
            if isinstance(obj, dict):
                out.append((obj, part))
    return out


def label(obj):
    meta = obj.get('metadata') or {}
    return f"{obj.get('kind')} {meta.get('namespace', '-')}/{meta.get('name')}"


def disabled(obj):
    meta = obj.get('metadata') or {}
    return any((meta.get(k) or {}).get(SWITCH) == 'disabled' for k in ('annotations', 'labels'))


def render(path):
    run = subprocess.run([KUSTOMIZE, 'build', '--load-restrictor=LoadRestrictionsNone', str(path)],
                         capture_output=True, text=True)
    if run.returncode:
        raise CheckError(f'kustomize build {path}: {run.stderr.strip()[-400:]}')
    return docs(run.stdout)


def substitute(text, names):
    env = {'PATH': os.environ['PATH'], 'HOME': os.environ.get('HOME', '/tmp'), **{n: 'x' for n in names}}
    run = subprocess.run([FLUX, 'envsubst', '--strict'], input=text, capture_output=True, text=True, env=env)
    return None if run.returncode == 0 else run.stderr.strip().splitlines()[-1]


def findings(where, objects, names):
    live = [(o, t) for o, t in objects if not disabled(o) and '${' in t]
    if not live or substitute('\n---\n'.join(t for _, t in live), names) is None:
        return []
    return [f'{where}: {label(o)}: {err}' for o, t in live if (err := substitute(t, names))]


def global_names(root):
    settings = yaml.load((root / 'kubernetes/main/cluster/cluster-settings.yaml').read_text(), Loader=Loader)
    secrets = yaml.load((root / 'kubernetes/main/cluster/cluster-secrets.sops.yaml').read_text(), Loader=Loader)
    names = set(settings['data']) | set(secrets.get('stringData') or {}) | set(secrets.get('data') or {})
    if not names:
        raise CheckError('no variable names found in cluster-settings and cluster-secrets')
    return names


def check(root):
    base = global_names(root)
    groups = sorted(p.parent for p in (root / APPS).glob('*/kustomization.yaml'))
    if not groups:
        raise CheckError(f'no app groups with a kustomization.yaml under {APPS}')
    found, children = [], []
    with ThreadPoolExecutor(8) as pool:
        for group, objects in zip(groups, pool.map(render, groups)):
            found += findings(f'cluster-apps ({group.name})', objects, base)
            children += [o for o, _ in objects if str(o.get('apiVersion')).startswith('kustomize.toolkit.fluxcd.io/')]

        def child(ks):
            spec, meta = ks['spec'], ks['metadata']
            if (spec.get('sourceRef') or {}).get('name') != 'flux-system':
                return None  # another repository; not ours to render
            post = spec.get('postBuild') or {}
            tenant = (meta.get('labels') or {}).get('vdhinfra.io/tenant') == 'mypka'
            if tenant and not post:
                return []    # gets no substitution at all, see cluster-apps.yaml
            names = set(post.get('substitute') or {}) | (set() if tenant else base)
            path = root / spec['path']
            return findings(f"{meta['name']} ({spec['path']})", render(path), names)

        results = list(pool.map(child, children))
    checked = [r for r in results if r is not None]
    if not checked:
        raise CheckError('no child Kustomization was checked')
    return found + [f for r in checked for f in r], len(groups), len(checked), len(results) - len(checked)


def main(argv):
    try:
        found, groups, checked, skipped = check(Path(argv[0] if argv else '.').resolve())
    except Exception as error:  # noqa: BLE001  a crash must not look like a finding
        print(f'flux-substitute-check: could not check: {type(error).__name__}: {error}', file=sys.stderr)
        return 2
    for line in found:
        print(f'FAIL {line}')
    if found:
        print(f'Shell or template text? Add the annotation {SWITCH}: disabled to the object.')
    print(f'{groups} app groups and {checked} Kustomizations checked, {skipped} from another source skipped, '
          f'{len(found)} findings')
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
