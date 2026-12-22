#!/usr/bin/env python3
"""Post-merge check for Renovate, slice 1: LOOK ONLY (tsk-2026-11-20-933, docs/design/renovate-postmerge-guard.md).

Given a merge commit (or a merged PR) this answers one question: does everything Flux deploys from that change run?
  1. Which Flux Kustomizations render a file the merge changed (kustomization.yaml references are followed, so a
     shared component hits every app that uses it), and which HelmReleases do they own.
  2. Wait, bounded, until each is Ready AT that commit or a later one. Ready on an older commit is not good enough,
     and neither is a HelmRelease that is Ready on the previous chart.
  3. Their Deployments, StatefulSets and DaemonSets are fully rolled out, and all of it holds for --settle seconds.
  4. The home canary: Home Assistant scrape up (Prometheus), Zigbee devices publishing (Loki, the z2m-watchdog
     filter), Flux source Ready.

Verdict and exit code: ok = 0, not_ok = 1 (measured, and wrong), not_measured = 2. Not measured is never ok.
It changes nothing: `kubectl get` and `git fetch` only. No revert, no merge, no alert.

Limits: an app whose only workload is a CronJob is judged on its newest finished Job; a version that has not run
yet is listed as skipped (previous run succeeded) or gives not_measured. Images are compared, not scripts or config. Databases run by an operator count only through their Kustomization's own wait/health checks. A
suspended Kustomization or HelmRelease does not apply the change, so it is listed as skipped.

Usage: postmerge_check.py (--sha SHA | --pr N) [--since SHA | --since-hours H] [--renovate-only] [--repo DIR] [--timeout 900] [--settle 180] [--interval 30]
Env: PROM_URL, LOKI_URL (empty = that canary is not measured). Needs git, kubectl and PyYAML.
"""
import argparse
import io
import json
import os
import posixpath
import re
import subprocess
import sys
import tarfile
import time
import urllib.parse
import urllib.request

try:
    import yaml
except ImportError as error:  # the default exit code 1 would read as "measured, and wrong"
    print(f"RENOVATE_POSTMERGE verdict=not_measured reason=no-pyyaml ({error})")
    sys.exit(2)

OK, PENDING, FAILED, UNKNOWN, SKIPPED = "ok", "pending", "failed", "unknown", "skipped"
EXIT = {"ok": 0, "not_ok": 1, "not_measured": 2}
WATCH = ("kubernetes", "infrastructure", ".sourceignore")  # same list as flux-deploy-promote.yaml
ROOT = ("flux-system", "kubernetes/main/cluster")          # the FluxInstance sync; everything else hangs below it
SOURCE = "flux-system"
# Squash commit titles Renovate writes (:semanticCommits plus the scopes in .renovaterc.json5). A team commit that
# happens to match is checked too, which is harmless.
RENOVATE_SUBJECT = re.compile(r"^(fix|chore|feat|ci|build)\((container|helm|mise|github-release|github-action|deps)\)!?: ")
GITHUB_REPO = "vdhict/vdhinfra"
KINDS = ("kustomizations.kustomize.toolkit.fluxcd.io,helmreleases.helm.toolkit.fluxcd.io,"
         "ocirepositories.source.toolkit.fluxcd.io,gitrepositories.source.toolkit.fluxcd.io,"
         "deployments.apps,statefulsets.apps,daemonsets.apps,cronjobs.batch,jobs.batch")
WORKLOADS = ("Deployment", "StatefulSet", "DaemonSet")
PATH_KEYS = ("resources", "components", "bases", "crds", "patches", "patchesStrategicMerge", "patchesJson6902",
             "configMapGenerator", "secretGenerator", "replacements", "configurations", "transformers", "generators",
             "validators", "helmCharts", "openapi")
KFILES = ("kustomization.yaml", "kustomization.yml", "Kustomization")
MIN_SETTLE = 180  # seconds; the [3m] in the two canary queries below. Change both together.
Q_HA = 'min(min_over_time(up{namespace="home-automation",service="home-assistant"}[3m]))'
Q_Z2M = ('sum(count_over_time({namespace="home-automation", app="zigbee2mqtt"} '
         "|~ `topic .zigbee2mqtt/0x[0-9a-f]+', payload` [3m]))")

Loader = type("Loader", (getattr(yaml, "CSafeLoader", yaml.SafeLoader),), {})
# YAML 1.2 style tags such as "=" crash the safe loader; objects are only read here.
Loader.yaml_implicit_resolvers = {k: [r for r in v if r[0] != "tag:yaml.org,2002:value"]
                                  for k, v in Loader.yaml_implicit_resolvers.items()}


class NotMeasured(Exception):
    """The check itself could not look. Never a verdict about the change."""


# ------------------------------------------------------------------ git

class Repo:
    def __init__(self, path):
        self.path, self._anc = path, {}

    def git(self, *args, check=True):
        try:
            run = subprocess.run(["git", "-C", self.path, *args], capture_output=True, timeout=300)
        except (OSError, subprocess.SubprocessError) as e:
            raise NotMeasured(f"git {args[0]}: {type(e).__name__}") from e
        if check and run.returncode:
            raise NotMeasured(f"git {args[0]} exit {run.returncode}")
        return run

    def has(self, sha):
        return self.git("cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode == 0

    def resolve(self, sha):
        if not self.has(sha):
            self.git("fetch", "-q", "origin")
        return self.git("rev-parse", "--verify", f"{sha}^{{commit}}").stdout.decode().strip()

    def changed(self, sha, base=None):
        """Files changed since `base`; default the first parent (right for squash and for merge commits)."""
        out = self.git("diff", "--name-only", "--no-renames", "-z", base or f"{sha}^1", sha).stdout.decode()
        return {f for f in out.split("\0") if f}

    def renovate_merges(self, base, sha):
        """Renovate merge commits in base..sha on the first-parent line, newest first."""
        out = self.git("log", "--first-parent", "-z", "--format=%H%x09%s", f"{base}..{sha}").stdout.decode()
        rows = (line.split("\t", 1) for line in out.split("\0") if line)
        return [commit for commit, subject in rows if RENOVATE_SUBJECT.match(subject)]

    def base_before(self, sha, hours):
        """Newest commit on the first-parent line of `sha` that is older than `hours`: the start of a stateless window."""
        out = self.git("rev-list", "-1", "--first-parent", f"--before={int(time.time() - hours * 3600)}", sha)
        base = out.stdout.decode().strip()
        if not base:
            raise NotMeasured(f"no commit older than {hours:g}h in the clone, the window start is unknown")
        return base

    def is_ancestor(self, base, sha):
        return self.git("merge-base", "--is-ancestor", base, sha, check=False).returncode == 0

    def tree(self, rev):
        top = self.git("ls-tree", "--name-only", rev).stdout.decode().split()
        paths = [p for p in WATCH if p in top]
        if not paths:
            return {}
        tar = tarfile.open(fileobj=io.BytesIO(self.git("archive", "--format=tar", rev, *paths).stdout))
        return {m.name: tar.extractfile(m).read() for m in tar if m.isfile()}

    def contains(self, applied, sha):
        """Is `sha` part of what is applied? None = unknown commit, so we cannot tell."""
        if applied not in self._anc:
            if not self.has(applied):
                self.git("fetch", "-q", "origin", check=False)
            if not self.has(applied):
                return None  # not remembered: the next poll tries again
            code = self.git("merge-base", "--is-ancestor", sha, applied, check=False).returncode
            if code not in (0, 1):
                return None
            self._anc[applied] = code == 0
        return self._anc[applied]


# ------------------------------------------------------------------ which Kustomizations render a file

def strings(value, skip=("name", "namespace", "literals", "patch", "target", "options")):
    if isinstance(value, str):
        yield value
        if "=" in value:
            yield value.split("=", 1)[1]  # configMapGenerator files: key=path
    elif isinstance(value, dict):
        for k, v in value.items():
            if k not in skip:
                yield from strings(v, skip)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v, skip)


def rendered_files(tree, start):
    """Every file that goes into a Flux build of `start`, components and generator files included."""
    dirs = {posixpath.dirname(f) for f in tree}
    dirs |= {"/".join(d.split("/")[:i]) for d in dirs for i in range(1, d.count("/") + 1)}
    files, seen, todo = set(), set(), [posixpath.normpath(start)]
    while todo:
        d = todo.pop()
        if d in seen:
            continue
        seen.add(d)
        own = next((f"{d}/{k}" for k in KFILES if f"{d}/{k}" in tree), None)
        if own:
            files.add(own)
            doc = yaml.load(tree[own], Loader=Loader) or {}
            for text in (s for k in PATH_KEYS for s in strings(doc.get(k))):
                if "\n" in text or "://" in text:
                    continue
                target = posixpath.normpath(posixpath.join(d, text))
                if target in tree:
                    files.add(target)
                elif target in dirs:
                    todo.append(target)
            continue
        # No kustomization.yaml: Flux generates one, from the YAML here and every sub directory.
        for f in tree:
            if f.startswith(d + "/") and f.count("/") == d.count("/") + 1 and f.endswith((".yaml", ".yml")):
                files.add(f)
        todo += [s for s in dirs if s.startswith(d + "/") and s.count("/") == d.count("/") + 1]
    return files


def flux_graph(tree):
    """{Kustomization name: {files, defined_in, ours}} for everything reachable from the Flux sync."""
    graph = {ROOT[0]: {"files": rendered_files(tree, ROOT[1]), "defined_in": None, "ours": True,
                       "namespace": "flux-system"}}
    todo = [ROOT[0]]
    while todo:
        for f in sorted(graph[todo.pop()]["files"]):
            # configMap files are rendered too and may name the API (this script does): only YAML holds manifests
            if not f.endswith((".yaml", ".yml")) or b"kustomize.toolkit.fluxcd.io/" not in tree[f]:
                continue
            for doc in yaml.load_all(tree[f], Loader=Loader):
                if not isinstance(doc, dict) or doc.get("kind") != "Kustomization" or \
                        not str(doc.get("apiVersion")).startswith("kustomize.toolkit.fluxcd.io/"):
                    continue
                name, spec = doc["metadata"]["name"], doc.get("spec") or {}
                if name in graph:
                    continue
                ref = spec.get("sourceRef") or {}
                ours = ref.get("kind") == "GitRepository" and ref.get("name") == SOURCE
                graph[name] = {"files": rendered_files(tree, spec.get("path") or ".") if ours else set(),
                               "defined_in": f, "ours": ours,
                               # most are applied into flux-system by cluster-apps; some name their own namespace
                               "namespace": doc["metadata"].get("namespace") or "flux-system"}
                todo.append(name)
    return graph


def touched(new, old, changed):
    """(names to check, names that must be gone, watched files no Kustomization renders)."""
    hit, rendered = set(), set()
    for graph in (new, old):  # old too: a deleted file is only in the old tree
        for name, node in graph.items():
            both = changed & (node["files"] | {node["defined_in"]})
            rendered |= both
            if both:
                hit.add(name)
    if ROOT[0] in hit:  # cluster-settings, defaults for all children, Helm repositories: everything can change
        hit |= set(new)
    loose = sorted(f for f in changed - rendered
                   if f.split("/")[0] in WATCH and not f.endswith(".md"))
    return hit & set(new), hit - set(new), loose


# ------------------------------------------------------------------ live state, pure functions

def cond(obj, kind):
    return next((c for c in (obj.get("status") or {}).get("conditions") or [] if c.get("type") == kind), {})


def flux_ready(obj):
    """Ready for the CURRENT spec. Only the reason is reported, never the message (this output is logged)."""
    if obj["metadata"].get("generation") != (obj.get("status") or {}).get("observedGeneration"):
        return PENDING, "new spec not handled yet"
    if cond(obj, "Stalled").get("status") == "True":
        return FAILED, f"stalled: {cond(obj, 'Stalled').get('reason')}"
    ready = cond(obj, "Ready")
    if ready.get("status") == "True":
        return OK, "Ready"
    return PENDING, f"Ready={ready.get('status', 'absent')} {ready.get('reason', '')}".strip()


def ks_state(obj, ours, contains):
    if obj is None:
        return PENDING, "not in the cluster"
    if (obj.get("spec") or {}).get("suspend"):
        return SKIPPED, "suspended, the change is not applied"
    state, why = flux_ready(obj)
    if not ours:
        return state, why
    revision = (obj.get("status") or {}).get("lastAppliedRevision") or ""
    sha = re.search(r"sha1:([0-9a-f]{40})$", revision)
    has = contains(sha.group(1)) if sha else False
    if has is None:
        return UNKNOWN, f"applied commit {sha.group(1)[:8]} is not in the repo"
    if not has and state != FAILED:
        return PENDING, f"{why}, but on old revision {sha.group(1)[:8] if sha else 'none'}"
    return state, why


def hr_state(obj, oci):
    if obj is None:
        return PENDING, "not in the cluster"
    spec, status, ns = obj.get("spec") or {}, obj.get("status") or {}, obj["metadata"]["namespace"]
    if spec.get("suspend"):
        return SKIPPED, "suspended, the change is not applied"
    state, why = flux_ready(obj)
    ref = spec.get("chartRef") or {}
    if state != OK or ref.get("kind") != "OCIRepository":
        return state, why
    # A new chart tag changes the OCIRepository, not the HelmRelease: compare what was fetched with what was tried.
    source = oci.get((ref.get("namespace") or ns, ref["name"]))
    if source is None:
        return PENDING, "chart source not in the cluster"
    state, why = flux_ready(source)
    if state != OK:
        return state, f"chart source: {why}"
    fetched = ((source.get("status") or {}).get("artifact") or {}).get("revision", "").rpartition("@")[2]
    tried = status.get("lastAttemptedRevisionDigest")
    if not fetched or not tried:
        return UNKNOWN, "chart digest not reported, cannot tell which chart runs"
    return (OK, "Ready") if fetched == tried else (PENDING, "Ready, but on the previous chart")


def workload_state(obj):
    spec, st, kind = obj.get("spec") or {}, obj.get("status") or {}, obj["kind"]
    if (st.get("observedGeneration") or 0) < obj["metadata"].get("generation", 0):
        return PENDING, "new spec not handled yet"
    if kind == "DaemonSet":
        want = st.get("desiredNumberScheduled", 0)
        have = min(st.get("numberAvailable", 0), st.get("updatedNumberScheduled", 0))
    else:
        want = spec.get("replicas", 1)
        have = min(st.get("availableReplicas", 0), st.get("updatedReplicas", 0))
        if kind == "Deployment" and st.get("replicas", 0) > want:
            return PENDING, "old pods still there"
    return (OK if have >= want else PENDING), f"{have}/{want} updated and available"


def images(pod_spec):
    return sorted(c.get("image", "") for k in ("initContainers", "containers") for c in pod_spec.get(k) or [])


def cronjob_state(cronjob, jobs):
    """A CronJob-only app is judged on its newest finished Job, as far as that Job says something about this version."""
    if cronjob is None:
        return PENDING, "not in the cluster"
    spec, meta = cronjob.get("spec") or {}, cronjob["metadata"]
    if spec.get("suspend"):
        return SKIPPED, "suspended, the change is not applied"
    finished = []
    for job in jobs:
        owned = job["metadata"].get("namespace") == meta.get("namespace") and any(
            o.get("kind") == "CronJob" and o.get("name") == meta["name"]
            for o in job["metadata"].get("ownerReferences") or [])
        done = [c for c in (job.get("status") or {}).get("conditions") or []
                if c.get("type") in ("Complete", "Failed") and c.get("status") == "True"]
        if owned and done:
            finished.append((job["metadata"].get("creationTimestamp", ""), done[0]["type"] == "Complete", job))
    if not finished:
        return UNKNOWN, "no finished Job to read"
    _, good, job = max(finished, key=lambda f: f[0])
    want = images(((spec.get("jobTemplate") or {}).get("spec") or {}).get("template", {}).get("spec") or {})
    current = images((job["spec"].get("template") or {}).get("spec") or {}) == want
    if current:
        return (OK, "last Job with this version succeeded") if good else (FAILED, "last Job with this version failed")
    if good:  # reported, not judged: the new version has not had its turn; if it fails there, KubeJobFailed tells
        return SKIPPED, "new version has not run yet, the last run of the previous one succeeded"
    return UNKNOWN, "new version has not run yet and the previous run failed"


def evaluate(items, names, gone, graph, contains, gone_ns=None):
    """One look at the cluster: {object: (state, why)} for everything the merge touched."""
    by = {}
    for o in items:
        by[(o["kind"], o["metadata"].get("namespace"), o["metadata"]["name"])] = o
    oci = {(k[1], k[2]): o for k, o in by.items() if k[0] == "OCIRepository"}
    out = {}
    for name in sorted(gone):
        there = by.get(("Kustomization", (gone_ns or {}).get(name, "flux-system"), name))
        out[f"Kustomization/{name}"] = (PENDING, "removed in Git, still there") if there else (OK, "removed")
    for name in sorted(names):
        ks = by.get(("Kustomization", graph[name]["namespace"], name))
        state = out[f"Kustomization/{name}"] = ks_state(ks, graph[name]["ours"], contains)
        if state[0] != OK:
            continue  # its inventory still describes the old revision
        entries = [e["id"].split("_") for e in ((ks["status"].get("inventory") or {}).get("entries") or [])]
        own = {(e[-1], e[0], "_".join(e[1:-2])) for e in entries if len(e) >= 4}
        if entries and not own:  # lines exist but none can be read: we cannot tell what it owns
            out[f"Kustomization/{name}"] = (UNKNOWN, "inventory lines present but none readable")
            continue
        parts = {k for k in own if k[0] in WORKLOADS + ("CronJob",)}
        for kind, ns, hr in sorted(k for k in own if k[0] == "HelmRelease"):
            state = out[f"HelmRelease/{ns}/{hr}"] = hr_state(by.get((kind, ns, hr)), oci)
            if state[0] == OK:
                parts |= {k for k, o in by.items() if k[0] in WORKLOADS + ("CronJob",)
                          and (o["metadata"].get("labels") or {}).get("helm.toolkit.fluxcd.io/name") == hr
                          and o["metadata"]["labels"].get("helm.toolkit.fluxcd.io/namespace") == ns}
        for key in sorted(k for k in parts if k[0] in WORKLOADS):
            out["/".join(key)] = workload_state(by[key]) if key in by else (PENDING, "not in the cluster")
        if parts and all(k[0] == "CronJob" for k in parts):
            jobs = [o for o in items if o["kind"] == "Job"]
            for key in sorted(parts):
                out["/".join(key)] = cronjob_state(by.get(key), jobs)
    return out


# ------------------------------------------------------------------ reading the outside world

def kube_items():
    # No --request-timeout: with any such override kubectl drops the in-cluster config and calls localhost:8080
    # (measured in the pod, 2026-12-22). The subprocess timeout below bounds the call.
    cmd = ["kubectl", "get", KINDS, "-A", "-o", "json"]
    try:
        run = subprocess.run(cmd, capture_output=True, timeout=90)
        if run.returncode:
            raise NotMeasured(f"kubectl get exit {run.returncode}")
        return json.loads(run.stdout)["items"]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as e:
        raise NotMeasured(f"kubectl get: {type(e).__name__}") from e


def http_json(url):
    request = urllib.request.Request(url, headers={"User-Agent": "renovate-postmerge-check"})
    with urllib.request.urlopen(request, timeout=20) as answer:
        return json.load(answer)


def query(base, path, expr, enough, fetch):
    """One instant query, Prometheus or Loki (same answer format). No series = not measured, not zero."""
    if not base:
        return UNKNOWN, "no address configured"
    try:
        result = fetch(f"{base}{path}?{urllib.parse.urlencode({'query': expr})}")["data"]["result"]
        value = float(result[0]["value"][1]) if result else None
    except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
        return UNKNOWN, f"query failed: {type(e).__name__}"
    if value is None:
        return UNKNOWN, "no data"
    return (OK if value >= enough else PENDING), f"value {value:g}, needs {enough:g}"


def canary(items, prom, loki, fetch=http_json):
    source = next((o for o in items if o["kind"] == "GitRepository" and o["metadata"]["name"] == SOURCE), None)
    return {"canary/home-assistant": query(prom, "/api/v1/query", Q_HA, 1, fetch),
            "canary/zigbee2mqtt": query(loki, "/loki/api/v1/query", Q_Z2M, 1, fetch),
            "canary/flux-source": flux_ready(source) if source else (UNKNOWN, "GitRepository not found")}


def pr_sha(number, fetch=http_json):
    try:
        pr = fetch(f"https://api.github.com/repos/{GITHUB_REPO}/pulls/{number}")
    except (OSError, ValueError) as e:
        raise NotMeasured(f"GitHub API: {type(e).__name__}") from e
    if not pr.get("merged"):
        raise NotMeasured(f"PR {number} is not merged")
    return pr["merge_commit_sha"]


# ------------------------------------------------------------------ the bounded wait

def watch(look, look_canary, timeout, settle, interval, clock=time.monotonic, sleep=time.sleep):
    """Poll until everything is ok for `settle` seconds and the canary is ok, or time is up.

    look() -> (states, items) or NotMeasured. Returns (verdict, reason, states).
    """
    end, green_since = clock() + timeout, None
    while True:
        states, error, unstable = {}, None, False
        try:
            states, items = look()
        except NotMeasured as e:
            error = str(e)
        bad = [k for k, (s, _) in states.items() if s == FAILED]
        if bad:
            return "not_ok", f"failed for good: {', '.join(bad)}", states
        waiting = [k for k, (s, _) in states.items() if s == PENDING]
        blind = [k for k, (s, _) in states.items() if s == UNKNOWN]
        if error or waiting or blind:
            green_since = None
        else:
            green_since = clock() if green_since is None else green_since
            unstable = clock() - green_since < settle
            if not unstable:
                states = {**states, **look_canary(items)}
                waiting = [k for k, (s, _) in states.items() if s in (PENDING, FAILED)]
                blind = [k for k, (s, _) in states.items() if s == UNKNOWN]
                if not waiting and not blind:
                    if states and any(k.startswith("Kustomization/") for k in states) and \
                            all(s == SKIPPED for k, (s, _) in states.items() if k.startswith("Kustomization/")):
                        return "not_measured", "everything it touches is suspended", states
                    return "ok", "all Ready at the merged revision, workloads and canary ok", states
        if clock() + interval > end:
            if error:
                return "not_measured", f"cluster not readable: {error}", states
            if waiting:
                return "not_ok", f"not good within {timeout:g}s: {', '.join(waiting)}", states
            if blind:
                return "not_measured", f"could not measure: {', '.join(blind)}", states
            return "not_measured", f"good, but for less than {settle:g}s when time was up", states
        sleep(interval)


def scope(repo, sha, base, renovate_only):
    """(graph at sha, names, gone, {gone: namespace}, loose, newest commit that must be applied)."""
    new = flux_graph(repo.tree(sha))
    if renovate_only:  # each Renovate merge against its own parent, the team's other commits are not judged
        merges = repo.renovate_merges(base, sha)
        steps = [(c, f"{c}^1") for c in merges]
        need = merges[0] if merges else base
    else:
        steps, need = [(sha, base)], sha
    hit, lost, loose, gone_ns = set(), set(), set(), {}
    for head, start in steps:
        after = new if head == sha else flux_graph(repo.tree(head))
        before = flux_graph(repo.tree(start or f"{head}^1"))
        names, gone, missed = touched(after, before, repo.changed(head, start))
        hit |= names
        lost |= gone
        loose |= set(missed)
        gone_ns.update({n: before[n]["namespace"] for n in gone})
    return new, hit & set(new), (lost | hit) - set(new), gone_ns, sorted(loose), need


def check(sha, repo, timeout, settle, interval, prom, loki, get_items=kube_items, fetch=http_json, base=None,
          renovate_only=False, **timing):
    """`base` None = the merge against its first parent. Otherwise the whole range base..sha is checked."""
    if settle < MIN_SETTLE:  # the canary queries look back [3m]; a shorter settle would hide a dip inside the window
        raise NotMeasured(f"settle {settle:g}s is below the canary window of {MIN_SETTLE}s")
    if base and not repo.is_ancestor(base, sha):
        raise NotMeasured("the base commit is not an ancestor of the checked commit")
    if renovate_only and not base:
        raise NotMeasured("renovate-only needs a window (--since or --since-hours)")
    new, names, gone, gone_ns, loose, need = scope(repo, sha, base, renovate_only)

    def look():
        items = get_items()
        return evaluate(items, names, gone, new, lambda applied: repo.contains(applied, need), gone_ns), items

    verdict, reason, states = watch(look, lambda items: canary(items, prom, loki, fetch),
                                    timeout, settle, interval, **timing)
    if verdict == "ok" and loose:
        verdict, reason = "not_measured", f"{len(loose)} changed file(s) that no Flux Kustomization renders"
    if verdict == "ok" and not names and not gone:
        reason = "nothing that Flux renders changed; canary ok"
    skipped = sum(s == SKIPPED for s, _ in states.values())
    if verdict == "ok" and skipped:
        reason = f"{reason}; {skipped} not proven, see skipped"
    return {"verdict": verdict, "reason": reason, "kustomizations": len(names) + len(gone), "not_rendered": loose,
            "skipped": sorted(k for k, (s, _) in states.items() if s == SKIPPED),
            "objects": {k: {"state": s, "why": w} for k, (s, w) in states.items()}}


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--sha")
    which.add_argument("--pr", type=int)
    parser.add_argument("--repo", default=".")
    parser.add_argument("--timeout", type=float, default=900)
    parser.add_argument("--settle", type=float, default=180)
    parser.add_argument("--interval", type=float, default=30)
    # Without one of these, a branch name (a moving head) is never ok: its newest commit alone may hide an earlier merge.
    parser.add_argument("--since", help="check the whole range SINCE..sha (SINCE = the last checked commit)")
    parser.add_argument("--since-hours", type=float,
                        help="stateless window: start at the newest commit older than this (use more than the schedule gap)")
    parser.add_argument("--renovate-only", action="store_true",
                        help="in the window, check only what Renovate merge commits touched")
    parser.add_argument("--list", action="store_true", help="only print which Kustomizations the merge touches")
    args = parser.parse_args(argv)
    sha = args.sha or f"PR-{args.pr}"
    try:
        repo = Repo(args.repo)
        moving = bool(args.sha) and not re.fullmatch(r"[0-9a-f]{40}", args.sha)
        sha = repo.resolve(args.sha or pr_sha(args.pr))
        base = repo.resolve(args.since) if args.since else \
            repo.base_before(sha, args.since_hours) if args.since_hours else None
        if args.list:
            if args.renovate_only and not base:
                raise NotMeasured("renovate-only needs a window (--since or --since-hours)")
            _, names, gone, _, loose, _ = scope(repo, sha, base, args.renovate_only)
            print(json.dumps({"touched": sorted(names), "removed": sorted(gone), "not_rendered": loose}, indent=1))
            return 0
        if moving and not base:
            raise NotMeasured("a branch name needs --since or --since-hours, else an earlier merge goes unchecked")
        result = check(sha, repo, args.timeout, args.settle, args.interval,
                       os.environ.get("PROM_URL", ""), os.environ.get("LOKI_URL", ""), base=base,
                       renovate_only=args.renovate_only)
    except Exception as e:  # noqa: BLE001  a crash must never read as a verdict about the change
        reason = str(e) if isinstance(e, NotMeasured) else f"the check crashed: {type(e).__name__}"
        result = {"verdict": "not_measured", "reason": reason, "objects": {}}
    for name, o in result["objects"].items():
        if o["state"] != OK:
            print(f"{o['state'].upper()} {name}: {o['why']}")
    print(f"RENOVATE_POSTMERGE verdict={result['verdict']} sha={sha[:12]} | "
          f"{json.dumps({k: v for k, v in result.items() if k != 'objects'})}")
    return EXIT[result["verdict"]]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
