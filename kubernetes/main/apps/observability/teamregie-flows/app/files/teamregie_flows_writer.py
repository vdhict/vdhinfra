#!/usr/bin/env python3
"""teamregie-flows writer (chg-2026-10-30-003, wq-145; design docs/design/teamregie-metrics-proxy.md, option C).

One fixed Prometheus query -> validated JSON -> ConfigMap mypka/teamregie-flows (data.flows.json only).
stdlib only. Exit codes:
  0  written, OR Prometheus unreachable / error (logged, nothing written: no KubeJobFailed for an outage)
  1  contract violation, or the target ConfigMap is not ours (Argus C3), or the API refuses: a real defect

Contract (enforced here, refuse-to-write on any violation):
  - exactly one request: GET /api/v1/query?query=QUERY (QUERY excludes scraped look-alikes, Argus C5)
  - names: the 7 RECORDS below; label keys subset of {__name__, cronjob, host}; cronjob records carry
    exactly cronjob, host records exactly host
  - label values ^[a-z0-9-]{1,63}$; host additionally in ALLOWED_HOSTS (Argus C6)
  - at most MAX_SERIES series and MAX_BYTES bytes of JSON
  - the ConfigMap must carry vdhinfra.io/boundary=platform and have no ownerReferences (Argus C3);
    written by PUT carrying the resourceVersion that was read. Never create, never server-side apply.
"""
import json
import math
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

QUERY = '{__name__=~"teamregie:.+",job="",instance=""}'

CRONJOB_RECORDS = frozenset({
    "teamregie:cronjob_last_success_timestamp_seconds",
    "teamregie:cronjob_last_schedule_timestamp_seconds",
    "teamregie:cronjob_suspended",
    "teamregie:cronjob_last_failed_job_timestamp_seconds",
})
HOST_RECORDS = frozenset({
    "teamregie:wires_heartbeat_last_run_timestamp_seconds",
    "teamregie:wires_heartbeat_checked",
    "teamregie:wires_heartbeat_stale",
})
RECORDS = CRONJOB_RECORDS | HOST_RECORDS
LABEL_VALUE_RE = re.compile(r"^[a-z0-9-]{1,63}$")
MAX_SERIES = 64
MAX_BYTES = 16384

CM_NAMESPACE = "mypka"
CM_NAME = "teamregie-flows"
CM_KEY = "flows.json"
BOUNDARY_LABEL = "vdhinfra.io/boundary"


class ContractError(Exception):
    """Prometheus answered, but the answer breaks the contract: exit 1, write nothing."""


class TargetError(Exception):
    """The ConfigMap is missing, not ours, or the API refused: exit 1, write nothing."""


class PromUnavailable(Exception):
    """Prometheus unreachable or answered with an error: exit 0, write nothing."""


def log(msg):
    print("teamregie-flows-writer: " + msg, flush=True)


def allowed_hosts():
    raw = os.environ.get("ALLOWED_HOSTS", "")
    hosts = frozenset(h.strip() for h in raw.split(",") if h.strip())
    if not hosts:
        raise ContractError("ALLOWED_HOSTS is empty")
    return hosts


def prom_query(base_url, timeout=15):
    url = base_url.rstrip("/") + "/api/v1/query?" + urllib.parse.urlencode({"query": QUERY})
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            body = r.read(1024 * 1024 + 1)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise PromUnavailable(type(e).__name__)
    if len(body) > 1024 * 1024:
        raise ContractError("Prometheus response larger than 1 MiB")
    try:
        doc = json.loads(body)
    except ValueError:
        raise PromUnavailable("non-JSON answer")
    if doc.get("status") != "success":
        raise PromUnavailable("status " + str(doc.get("status")))
    return doc


def build_document(prom_doc, hosts, now=None):
    data = prom_doc.get("data")
    if not isinstance(data, dict) or data.get("resultType") != "vector":
        raise ContractError("resultType is not vector")
    result = data.get("result")
    if not isinstance(result, list):
        raise ContractError("result is not a list")
    if len(result) > MAX_SERIES:
        raise ContractError("%d series > %d" % (len(result), MAX_SERIES))
    series = []
    for item in result:
        metric = item.get("metric") if isinstance(item, dict) else None
        if not isinstance(metric, dict):
            raise ContractError("series without metric")
        name = metric.get("__name__")
        if name not in RECORDS:
            raise ContractError("unexpected name")
        keys = set(metric) - {"__name__"}
        want = {"cronjob"} if name in CRONJOB_RECORDS else {"host"}
        if keys != want:
            raise ContractError("unexpected label set on %s" % name)
        labels = {}
        for k in sorted(keys):
            v = metric[k]
            if not isinstance(v, str) or not LABEL_VALUE_RE.match(v):
                raise ContractError("label value of %s fails the pattern" % k)
            if k == "host" and v not in hosts:
                raise ContractError("host not in ALLOWED_HOSTS")
            labels[k] = v
        value = item.get("value")
        if not (isinstance(value, list) and len(value) == 2):
            raise ContractError("malformed value")
        try:
            num = float(value[1])
        except (TypeError, ValueError):
            raise ContractError("non-numeric value")
        if not math.isfinite(num):
            raise ContractError("non-finite value")
        series.append({"name": name, "labels": labels, "value": num})
    series.sort(key=lambda s: (s["name"], sorted(s["labels"].items())))
    doc = {"generated_at": int(now if now is not None else time.time()), "series": series}
    text = json.dumps(doc, separators=(",", ":"), sort_keys=True)
    if len(text.encode()) > MAX_BYTES:
        raise ContractError("document larger than %d bytes" % MAX_BYTES)
    return text


class KubeClient:
    """Minimal API client on the projected SA token (Argus C4). No list, no create, no SSA."""

    def __init__(self, token_path, ca_path, host=None, port=None):
        self.token_path = token_path
        host = host or os.environ["KUBERNETES_SERVICE_HOST"]
        port = port or os.environ.get("KUBERNETES_SERVICE_PORT", "443")
        if ":" in host:
            host = "[" + host + "]"
        self.base = "https://%s:%s" % (host, port)
        self.ctx = ssl.create_default_context(cafile=ca_path)

    def _req(self, method, path, body=None):
        with open(self.token_path) as f:
            token = f.read().strip()
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Authorization", "Bearer " + token)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, context=self.ctx, timeout=15) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise TargetError("%s %s -> HTTP %d" % (method, path, e.code))
        except (urllib.error.URLError, OSError) as e:
            raise TargetError("%s %s -> %s" % (method, path, type(e).__name__))

    def get_cm(self, ns, name):
        return self._req("GET", "/api/v1/namespaces/%s/configmaps/%s" % (ns, name))

    def put_cm(self, ns, name, obj):
        return self._req("PUT", "/api/v1/namespaces/%s/configmaps/%s" % (ns, name), obj)


def check_target(cm):
    meta = cm.get("metadata") or {}
    if meta.get("name") != CM_NAME or meta.get("namespace") != CM_NAMESPACE:
        raise TargetError("unexpected object")
    if (meta.get("labels") or {}).get(BOUNDARY_LABEL) != "platform":
        raise TargetError("target lacks %s=platform: refusing" % BOUNDARY_LABEL)
    if meta.get("ownerReferences"):
        raise TargetError("target has ownerReferences: refusing")
    if not meta.get("resourceVersion"):
        raise TargetError("target has no resourceVersion")


def run(prom_fetch, kube, hosts, now=None):
    """Returns the exit code. Nothing is written unless every check passes."""
    try:
        prom_doc = prom_fetch()
    except PromUnavailable as e:
        log("prometheus unavailable (%s); nothing written" % e)
        return 0
    try:
        text = build_document(prom_doc, hosts, now)
    except ContractError as e:
        log("CONTRACT VIOLATION: %s; nothing written" % e)
        return 1
    try:
        cm = kube.get_cm(CM_NAMESPACE, CM_NAME)
        check_target(cm)
        rv = cm["metadata"]["resourceVersion"]
        cm["data"] = {CM_KEY: text}
        cm.pop("binaryData", None)
        kube.put_cm(CM_NAMESPACE, CM_NAME, cm)
    except TargetError as e:
        log("TARGET REFUSED: %s; nothing written" % e)
        return 1
    log("wrote %d series, %d bytes, read resourceVersion %s" % (len(json.loads(text)["series"]), len(text), rv))
    return 0


def main():
    try:
        hosts = allowed_hosts()
    except ContractError as e:
        log("CONFIG: %s" % e)
        return 1
    prom_url = os.environ["PROM_URL"]
    kube = KubeClient(os.environ["TOKEN_PATH"], os.environ["CA_PATH"])
    return run(lambda: prom_query(prom_url), kube, hosts)


if __name__ == "__main__":
    sys.exit(main())
