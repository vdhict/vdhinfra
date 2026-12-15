#!/usr/bin/env python3
"""Zigbee2MQTT silent-radio watchdog (wq-393, chg-2026-12-15-006).

Failure mode (24-11 and 10-12, root cause in the change record): the radio
chip behind the SLZB stops carrying Zigbee traffic while the TCP socket to the
SLZB stays open. Z2M sees no socket error, so it never reconnects; only a Z2M
restart (fresh socket, fresh coordinator init) brings the network back.

Signal, every 5 min (CronJob health-z2m-watchdog):
  silent   = fewer than SILENCE_LINES device publishes in the last 15 min,
             AND in the 15 min window that ended 5 min ago (same as `for: 5m`)
  tcp_up   = blackbox probe to the SLZB green for the whole last 15 min
  alive    = Z2M itself still logs its bridge/health line (every 10 min), so
             the pod and the log pipeline (promtail -> Loki) work
  ready    = the Deployment has >= 1 Ready replica

Restart only when silent AND tcp_up AND alive AND ready, at most
MAX_RESTARTS_24H per rolling 24 h. TCP down = an SLZB problem a Z2M restart
cannot fix; not alive or not ready = a different fault (triage
ha_bridge_restart / crashloop_restart). Any query that fails = no action.

Verdict: VERIFY_AFTER_MIN after a restart the 15 min window no longer holds
the start-up burst; enough device lines = restart_ok, still silent =
restart_failed (streak + 1). A streak of 2 is the escalation line the Loki
rule Zigbee2MQTTWatchdogRestartFailedTwice turns into a card + day ntfy.

State lives in annotations on the Deployment itself, written in the SAME merge
patch as the restart, so rate limit and restart can never disagree. No PVC.

RBAC (rbac.yaml, SA z2m-watchdog): get+patch on deployments/zigbee2mqtt in
home-automation, get on configmap observability/aiops-mode. Nothing else.

Switches: ConfigMap observability/aiops-mode, `mode` and
`runbook.z2m_watchdog` (aan | alleen-melden | uit; the stricter wins; missing
ConfigMap = alleen-melden). DRY_RUN=true in the env forces alleen-melden.

Every run prints exactly one line (the Loki rules match on its prefix):
  Z2M_WATCHDOG event=<event> restarted=<true|false> streak=<n> n24h=<n> | {json}
event: healthy | wait_verify | restart | restart_ok | restart_failed |
       rate_limited | restart_dry | restart_error | skip | off
(a run that reaches a verdict AND restarts again logs the verdict as event and
restarted=true).
and a real restart also prints one AIOPS_CHANGE line (ops change-event shape,
same as triage.py). Device names never appear; only counts.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

NS = os.environ.get("Z2M_NAMESPACE", "home-automation")
DEPLOY = os.environ.get("Z2M_DEPLOYMENT", "zigbee2mqtt")
LOKI_URL = os.environ.get("LOKI_URL", "http://loki.observability.svc.cluster.local:3100")
PROM_URL = os.environ.get("PROM_URL", "http://prometheus-operated.observability.svc.cluster.local:9090")
MODE_CM_NS = os.environ.get("AIOPS_MODE_NAMESPACE", "observability")
MODE_CM_NAME = os.environ.get("AIOPS_MODE_CONFIGMAP", "aiops-mode")
DRY_RUN_ENV = os.environ.get("DRY_RUN", "false").lower() == "true"

SILENCE_LINES = int(os.environ.get("Z2M_SILENCE_LINES", "20"))
MAX_RESTARTS_24H = int(os.environ.get("Z2M_MAX_RESTARTS_24H", "2"))
VERIFY_AFTER_MIN = int(os.environ.get("Z2M_VERIFY_AFTER_MINUTES", "20"))

# Same selector and device-line filter as the Loki rule Zigbee2MQTTNoDeviceMessages.
# The closing quote right after the IEEE excludes `<ieee>/availability` publishes,
# which Z2M keeps sending while the radio is dead (measured 10-12).
Z2M_STREAM = '{namespace="%s", app="%s"}' % (NS, DEPLOY)
DEVICE_FILTER = "|~ `topic .zigbee2mqtt/0x[0-9a-f]+', payload`"
HEALTH_FILTER = "|= `topic 'zigbee2mqtt/bridge/health'`"
Q_DEVICE_NOW = f"sum(count_over_time({Z2M_STREAM} {DEVICE_FILTER} [15m]))"
Q_DEVICE_PREV = f"sum(count_over_time({Z2M_STREAM} {DEVICE_FILTER} [15m] offset 5m))"
Q_HEALTH = f"sum(count_over_time({Z2M_STREAM} {HEALTH_FILTER} [15m]))"
Q_TCP = 'min(min_over_time(probe_success{target_friendly="slzb-06"}[15m]))'

ANN = "z2m-watchdog/"
A_RESTARTS = ANN + "restarts"        # comma-separated ISO timestamps, last 24 h
A_PENDING = ANN + "pending"          # ISO timestamp of a restart awaiting its verdict, or ""
A_STREAK = ANN + "failed-streak"     # consecutive failed restarts
MODES = ("uit", "alleen-melden", "aan")


def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(s: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat((s or "").replace("Z", "+00:00")) if s else None
    except ValueError:
        return None


# ---------------------------------------------------------------- pure decision

def decide(obs: dict, state: dict, now: datetime, mode: str) -> dict:
    """Pure function. obs: device_now, device_prev, health, tcp (None = query failed),
    ready (int). state: restarts (list[datetime]), pending (datetime|None), streak (int).
    Returns {"event", "restart": bool, "state": new_state, "why"}."""
    restarts = [t for t in state.get("restarts", []) if now - t < timedelta(hours=24)]
    pending = state.get("pending")
    streak = int(state.get("streak", 0))
    new = {"restarts": restarts, "pending": pending, "streak": streak}

    def out(event, why="", restart=False):
        return {"event": event, "restart": restart, "state": new, "why": why}

    if mode == "uit":
        return out("off", "aiops-mode uit")
    if obs.get("device_now") is None or obs.get("device_prev") is None:
        return out("skip", "loki query failed")

    silent = obs["device_now"] < SILENCE_LINES and obs["device_prev"] < SILENCE_LINES
    healthy_now = obs["device_now"] >= SILENCE_LINES

    # 1. verdict on our own last restart
    verdict = None
    if pending is not None:
        if now - pending < timedelta(minutes=VERIFY_AFTER_MIN):
            return out("wait_verify", f"restart at {iso(pending)}, verdict after {VERIFY_AFTER_MIN} min")
        new["pending"] = None
        if healthy_now:
            new["streak"] = 0
            verdict = "restart_ok"
        else:
            new["streak"] = streak + 1
            verdict = "restart_failed"
    elif healthy_now and streak:
        new["streak"] = 0            # "in a row": a healthy run breaks the streak

    if not silent:
        return out(verdict or "healthy")

    # 2. silent: guards (each a different fault, never a reason to bounce Z2M)
    def held(event, why):
        # a verdict reached in this run is never swallowed: report it, then why we hold
        return out(verdict or event, why if verdict is None else f"{why}; then {event}")

    if obs.get("ready", 0) < 1:
        return held("skip", "no Ready replica (pod fault, not this watchdog)")
    if obs.get("health") is None or obs.get("tcp") is None:
        return held("skip", "loki/prometheus query failed")
    if obs["health"] < 1:
        return held("skip", "no bridge/health line in 15 min (Z2M or log pipeline down)")
    if obs["tcp"] < 1:
        return held("skip", "coordinator TCP probe not green for 15 min (SLZB fault)")
    if len(restarts) >= MAX_RESTARTS_24H:
        return held("rate_limited", f"{len(restarts)} restarts in 24 h (max {MAX_RESTARTS_24H})")
    if mode != "aan":
        return held("restart_dry", f"would restart ({mode})")

    new["restarts"] = restarts + [now]
    new["pending"] = now
    return {"event": verdict or "restart", "restart": True, "state": new,
            "why": "" if verdict is None else "restart after failed verdict"}


# ---------------------------------------------------------------- IO

def run(cmd: list[str], timeout: int = 30) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        return 124, "", str(e)


def http_json(url: str, params: dict) -> dict | None:
    try:
        with urllib.request.urlopen(url + "?" + urllib.parse.urlencode(params), timeout=20) as r:
            return json.loads(r.read())
    except Exception:  # noqa: BLE001
        return None


def scalar(resp: dict | None, empty_is_zero: bool) -> float | None:
    """Instant vector -> float. Loki returns an EMPTY vector when no line matched,
    which for a line count means 0; for the probe it means no data (None)."""
    if not resp or resp.get("status") != "success":
        return None
    res = (resp.get("data") or {}).get("result") or []
    if not res:
        return 0.0 if empty_is_zero else None
    try:
        return float(res[0]["value"][1])
    except (KeyError, IndexError, ValueError, TypeError):
        return None


def loki(q: str, now: datetime) -> float | None:
    return scalar(http_json(LOKI_URL + "/loki/api/v1/query",
                            {"query": q, "time": str(int(now.timestamp()))}), empty_is_zero=True)


def prom(q: str) -> float | None:
    return scalar(http_json(PROM_URL + "/api/v1/query", {"query": q}), empty_is_zero=False)


def load_mode() -> tuple[str, str]:
    rc, out, _ = run(["kubectl", "-n", MODE_CM_NS, "get", "configmap", MODE_CM_NAME, "-o", "json"])
    data, src = {}, f"configmap {MODE_CM_NS}/{MODE_CM_NAME}"
    if rc == 0:
        try:
            data = json.loads(out).get("data") or {}
        except ValueError:
            src += " unparseable"
    else:
        src += f" unreadable rc={rc}"

    def norm(v, d):
        v = (v or "").strip().lower()
        return v if v in MODES else d

    g = norm(data.get("mode"), "alleen-melden")
    m = MODES[min(MODES.index(g), MODES.index(norm(data.get("runbook.z2m_watchdog"), "aan")))]
    if DRY_RUN_ENV:
        m = MODES[min(MODES.index(m), MODES.index("alleen-melden"))]
        src += " + DRY_RUN env"
    return m, src


def load_deploy() -> tuple[dict | None, int]:
    rc, out, _ = run(["kubectl", "-n", NS, "get", "deployment", DEPLOY, "-o", "json"])
    if rc != 0:
        return None, 0
    try:
        d = json.loads(out)
    except ValueError:
        return None, 0
    ann = (d.get("metadata") or {}).get("annotations") or {}
    state = {
        "restarts": [t for t in (parse(s) for s in (ann.get(A_RESTARTS) or "").split(",")) if t],
        "pending": parse(ann.get(A_PENDING)),
        "streak": int(ann.get(A_STREAK) or 0) if (ann.get(A_STREAK) or "0").isdigit() else 0,
    }
    return state, int((d.get("status") or {}).get("readyReplicas") or 0)


def state_ann(s: dict) -> dict:
    return {A_RESTARTS: ",".join(iso(t) for t in s["restarts"]),
            A_PENDING: iso(s["pending"]) if s["pending"] else "",
            A_STREAK: str(s["streak"])}


def main() -> int:
    simulate = "--simulate-silence" in sys.argv[1:]
    now = now_utc()
    mode, src = load_mode()
    if simulate:  # test hook: forces silence AND report-only, never acts
        mode = MODES[min(MODES.index(mode), MODES.index("alleen-melden"))]
        src += " + --simulate-silence"
    state, ready = load_deploy()
    if state is None:
        print(f"Z2M_WATCHDOG event=skip restarted=false streak=0 n24h=0 | "
              f"{json.dumps({'why': 'deployment unreadable', 'mode': mode})}", flush=True)
        return 0

    obs = {"ready": ready}
    if mode != "uit":
        obs.update(device_now=loki(Q_DEVICE_NOW, now), device_prev=loki(Q_DEVICE_PREV, now),
                   health=loki(Q_HEALTH, now), tcp=prom(Q_TCP))
        if simulate:
            obs.update(device_now=0.0, device_prev=0.0)
    d = decide(obs, state, now, mode)

    rc_txt = None
    old_ann, new_ann = state_ann({**state, "restarts": [t for t in state["restarts"]
                                                       if now - t < timedelta(hours=24)]}), state_ann(d["state"])
    patch: dict = {}
    if d["restart"]:
        patch = {"metadata": {"annotations": new_ann},
                 "spec": {"template": {"metadata": {"annotations": {
                     "kubectl.kubernetes.io/restartedAt": iso(now)}}}}}
    elif new_ann != old_ann and mode == "aan":
        patch = {"metadata": {"annotations": new_ann}}       # verdict / streak bookkeeping
    if patch:
        rc, _, err = run(["kubectl", "-n", NS, "patch", "deployment", DEPLOY,
                          "--type", "merge", "-p", json.dumps(patch)])
        rc_txt = "ok" if rc == 0 else f"error rc={rc}: {err.strip()[:200]}"
        if d["restart"] and rc != 0:
            d["event"] = "restart_error"

    s = d["state"]
    detail = {"why": d["why"], "mode": mode, "mode_source": src, "obs": obs, "patch": rc_txt,
              "pending": iso(s["pending"]) if s["pending"] else None,
              "restarts_24h": [iso(t) for t in s["restarts"]]}
    restarted = "true" if (d["restart"] and rc_txt == "ok") else "false"
    print(f"Z2M_WATCHDOG event={d['event']} restarted={restarted} streak={s['streak']} "
          f"n24h={len(s['restarts'])} | "
          f"{json.dumps(detail, sort_keys=True, default=str)}", flush=True)

    if d["restart"]:
        line = {"ts": iso(now), "actor": "aiops-z2m-watchdog",
                "chg": f"aiops-z2m-{now.strftime('%Y%m%dT%H%M%SZ')}", "event": "executed",
                "risk": "low", "resource": f"{NS}/Deployment/{DEPLOY}",
                "payload": {"runbook": "z2m_watchdog", "reason": "radio silent, coordinator TCP up",
                            "command": f"kubectl -n {NS} patch deployment {DEPLOY} (restartedAt)",
                            "outcome": rc_txt, "count_24h": len(s["restarts"]), "obs": obs}}
        print("AIOPS_CHANGE " + json.dumps(line, sort_keys=True, default=str), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
