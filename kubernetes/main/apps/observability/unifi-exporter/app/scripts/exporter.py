#!/usr/bin/env python3
"""Minimal UniFi exporter — exposes WAN throughput, gateway uptime,
and per-AP health metrics (uptime, client counts, firmware, uplink speed).

Polls these endpoints:
  /stat/health  — WAN throughput + gateway uptime (lightweight, unchanged)
  /stat/device  — per-AP metrics (type==uap) + gateway model/firmware (type udm/ugw/uxg)
  /stat/sysinfo — controller (Network app) version, every SYSINFO_EVERY polls (wq-263)
Only named fields are read from each answer; responses are never logged
(stat/device carries device secrets).

Kindness to the UDM:
  - default 60s interval (same as before)
  - exponential backoff up to 10m on consecutive failures
  - AP failures are non-fatal: WAN metrics still serve if /stat/device errors
  - 5s jitter so restarts don't synchronize
  - NO full client-list polling, NO /stat/event, NO /stat/anomalies
  - watched clients (WATCH_CLIENTS, wq-196): one stat/sta/<mac> GET per
    watched MAC per poll (~3 KB each, vs ~277 KB for the full list)
"""
import http.server
import json
import os
import random
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request

BASE_URL = os.environ.get("UNIFI_BASE_URL", "https://172.16.2.1/proxy/network").rstrip("/")
SITE = os.environ.get("UNIFI_SITE", "default")
API_KEY = os.environ["UNIFI_API_KEY"]
INTERVAL = int(os.environ.get("POLL_INTERVAL", "60"))
LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "9100"))
TIMEOUT = int(os.environ.get("HTTP_TIMEOUT", "10"))
# wq-196: "mac,expected_essid,alias;mac,expected_essid,alias" (aliases only, never hostnames).
WATCH_CLIENTS = os.environ.get("WATCH_CLIENTS", "")
# wq-263: stat/sysinfo only every N polls (~10 min at 60 s); the version changes rarely.
SYSINFO_EVERY = max(1, int(os.environ.get("SYSINFO_EVERY", "10")))
# stat/device types that are the gateway (UDM family, USG, UXG).
GATEWAY_TYPES = ("udm", "ugw", "uxg")

# Map UniFi radio band codes to human-readable labels.
RADIO_MAP = {"ng": "2g", "na": "5g", "6e": "6g"}

_state = {
    "wan_text": "# exporter starting\nunifi_exporter_up 0\n",
    "ap_text": "",
    "watch_text": "",
    "version_text": "",
}
_lock = threading.Lock()


def _ssl_ctx() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def render_wan(rx_bps: int, tx_bps: int, uptime_s: int, ok: bool) -> str:
    now = int(time.time())
    return (
        "# HELP unifi_wan_rx_bytes_per_second Current WAN receive (download) rate in bytes per second.\n"
        "# TYPE unifi_wan_rx_bytes_per_second gauge\n"
        f"unifi_wan_rx_bytes_per_second {rx_bps}\n"
        "# HELP unifi_wan_tx_bytes_per_second Current WAN transmit (upload) rate in bytes per second.\n"
        "# TYPE unifi_wan_tx_bytes_per_second gauge\n"
        f"unifi_wan_tx_bytes_per_second {tx_bps}\n"
        "# HELP unifi_gateway_uptime_seconds UDM gateway uptime in seconds since boot.\n"
        "# TYPE unifi_gateway_uptime_seconds gauge\n"
        f"unifi_gateway_uptime_seconds {uptime_s}\n"
        "# HELP unifi_exporter_up Whether the last UDM poll succeeded (1) or failed (0).\n"
        "# TYPE unifi_exporter_up gauge\n"
        f"unifi_exporter_up {1 if ok else 0}\n"
        "# HELP unifi_exporter_last_poll_timestamp_seconds Unix timestamp of the most recent successful poll.\n"
        "# TYPE unifi_exporter_last_poll_timestamp_seconds gauge\n"
        f"unifi_exporter_last_poll_timestamp_seconds {now if ok else 0}\n"
    )


def render_ap_metrics(devices: list) -> str:
    """Render per-AP metric lines from /stat/device data (uap type only)."""
    if not devices:
        return ""

    lines = []

    # unifi_ap_uptime_seconds
    lines.append("# HELP unifi_ap_uptime_seconds AP uptime in seconds since last boot.")
    lines.append("# TYPE unifi_ap_uptime_seconds gauge")
    for d in devices:
        hostname = _esc(d.get("name") or d.get("hostname") or d.get("mac", "unknown"))
        mac = _esc(d.get("mac", ""))
        model = _esc(d.get("model", ""))
        uptime = int(d.get("uptime") or 0)
        lines.append(
            f'unifi_ap_uptime_seconds{{hostname="{hostname}",mac="{mac}",model="{model}"}} {uptime}'
        )

    # unifi_ap_clients (per-radio client count)
    lines.append("# HELP unifi_ap_clients Number of associated clients per AP radio.")
    lines.append("# TYPE unifi_ap_clients gauge")
    for d in devices:
        hostname = _esc(d.get("name") or d.get("hostname") or d.get("mac", "unknown"))
        radio_stats = d.get("radio_table_stats") or []
        for rs in radio_stats:
            radio_code = rs.get("radio", "")
            radio_label = RADIO_MAP.get(radio_code, radio_code)
            num_sta = int(rs.get("num_sta") or 0)
            lines.append(
                f'unifi_ap_clients{{hostname="{hostname}",radio="{radio_label}"}} {num_sta}'
            )

    # unifi_ap_firmware_info (info pattern — always 1)
    lines.append(
        "# HELP unifi_ap_firmware_info AP firmware version info (always 1, use labels for version)."
    )
    lines.append("# TYPE unifi_ap_firmware_info gauge")
    for d in devices:
        hostname = _esc(d.get("name") or d.get("hostname") or d.get("mac", "unknown"))
        mac = _esc(d.get("mac", ""))
        version = _esc(d.get("version") or "unknown")
        lines.append(
            f'unifi_ap_firmware_info{{hostname="{hostname}",mac="{mac}",version="{version}"}} 1'
        )

    # unifi_ap_uplink_speed_mbps
    lines.append(
        "# HELP unifi_ap_uplink_speed_mbps AP uplink port negotiated speed in Mbps (0 if unknown)."
    )
    lines.append("# TYPE unifi_ap_uplink_speed_mbps gauge")
    for d in devices:
        hostname = _esc(d.get("name") or d.get("hostname") or d.get("mac", "unknown"))
        uplink = d.get("uplink") or {}
        speed = int(uplink.get("speed") or 0)
        lines.append(f'unifi_ap_uplink_speed_mbps{{hostname="{hostname}"}} {speed}')

    # unifi_ap_temperature_celsius (optional — only if field present)
    temps = [
        (d.get("name") or d.get("hostname") or d.get("mac", "unknown"), d["temperature"])
        for d in devices
        if d.get("temperature") is not None
    ]
    if temps:
        lines.append(
            "# HELP unifi_ap_temperature_celsius AP board temperature in degrees Celsius."
        )
        lines.append("# TYPE unifi_ap_temperature_celsius gauge")
        for hostname_raw, temp in temps:
            hostname = _esc(hostname_raw)
            lines.append(f'unifi_ap_temperature_celsius{{hostname="{hostname}"}} {float(temp)}')

    # ── per-radio health + AP load (tsk-2026-12-07-103: AP03 wifi0 hung in INIT) ──
    # unifi_ap_radio_running: 1 if radio_table_stats state is RUN with a channel, else 0.
    # unifi_ap_radio_vaps: SSIDs configured on that radio (vap_table), so a radio that
    # SHOULD serve clients can be told apart from an unused one.
    lines.append(
        "# HELP unifi_ap_radio_running Radio is in state RUN with a channel (1) or not, e.g. INIT/channel null (0)."
    )
    lines.append("# TYPE unifi_ap_radio_running gauge")
    vap_lines = [
        "# HELP unifi_ap_radio_vaps Number of SSIDs (VAPs) configured on this radio.",
        "# TYPE unifi_ap_radio_vaps gauge",
    ]
    for d in devices:
        hostname = _esc(d.get("name") or d.get("hostname") or d.get("mac", "unknown"))
        vaps = d.get("vap_table") or []
        for rs in d.get("radio_table_stats") or []:
            radio_code = rs.get("radio", "")
            radio_label = RADIO_MAP.get(radio_code, radio_code)
            running = 1 if (rs.get("state") == "RUN" and rs.get("channel") not in (None, "", 0)) else 0
            nvap = sum(1 for v in vaps if v.get("radio") == radio_code)
            lines.append(f'unifi_ap_radio_running{{hostname="{hostname}",radio="{radio_label}"}} {running}')
            vap_lines.append(f'unifi_ap_radio_vaps{{hostname="{hostname}",radio="{radio_label}"}} {nvap}')
    lines.extend(vap_lines)

    loads = []
    for d in devices:
        try:
            loads.append((d.get("name") or d.get("hostname") or d.get("mac", "unknown"),
                          float((d.get("sys_stats") or {}).get("loadavg_1"))))
        except (TypeError, ValueError):
            pass
    if loads:
        lines.append("# HELP unifi_ap_load1 AP 1-minute load average (sys_stats.loadavg_1).")
        lines.append("# TYPE unifi_ap_load1 gauge")
        for hostname_raw, load in loads:
            lines.append(f'unifi_ap_load1{{hostname="{_esc(hostname_raw)}"}} {load}')

    lines.append("")
    return "\n".join(lines)


def render_versions(controller_version, gateway) -> str:
    """wq-263: info metrics (always 1). controller_version: str or None;
    gateway: (model, version) or None. Missing parts are simply not emitted."""
    lines = []
    if controller_version:
        lines += [
            "# HELP unifi_controller_version_info UniFi Network application version (stat/sysinfo), always 1.",
            "# TYPE unifi_controller_version_info gauge",
            f'unifi_controller_version_info{{version="{_esc(controller_version)}"}} 1',
        ]
    if gateway:
        model, version = gateway
        lines += [
            "# HELP unifi_gateway_version_info Gateway model and firmware (stat/device), always 1.",
            "# TYPE unifi_gateway_version_info gauge",
            f'unifi_gateway_version_info{{model="{_esc(model)}",version="{_esc(version)}"}} 1',
        ]
    return "\n".join(lines + [""]) if lines else ""


def pick_gateway(devices: list):
    """(model, version) of the first gateway in a stat/device list, or None."""
    for d in devices:
        if d.get("type") in GATEWAY_TYPES and d.get("version"):
            return (d.get("model") or "unknown", d.get("version"))
    return None


def fetch_controller_version():
    """GET stat/sysinfo; only data[0].version is read."""
    req = urllib.request.Request(
        f"{BASE_URL}/api/s/{SITE}/stat/sysinfo",
        headers={"X-API-KEY": API_KEY, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, context=_ssl_ctx(), timeout=TIMEOUT) as resp:
        body = resp.read()
    data = json.loads(body).get("data") or []
    version = (data[0] or {}).get("version") if data else None
    if not version:
        raise ValueError("stat/sysinfo answered without data[0].version")
    return str(version)


def parse_watch(spec: str) -> list:
    """Parse WATCH_CLIENTS into [(mac, expected_essid, alias)]; malformed entries are skipped."""
    out = []
    for entry in spec.split(";"):
        parts = [p.strip() for p in entry.split(",")]
        if len(parts) == 3 and all(parts):
            out.append((parts[0].lower(), parts[1], parts[2]))
    return out


def render_watch(results: list) -> str:
    """results: [(mac, expected, alias, sta_or_None)]. sta None = not associated.

    Emits connected (associated to any SSID) and on_expected_ssid; the alert is
    connected==1 and on_expected_ssid==0, so a powered-off client never fires.
    """
    if not results:
        return ""
    lines = [
        "# HELP unifi_watched_client_connected Watched client is associated to any SSID (1) or not (0).",
        "# TYPE unifi_watched_client_connected gauge",
    ]
    on_lines = [
        "# HELP unifi_watched_client_on_expected_ssid Watched client is associated to its expected SSID (1) or not (0).",
        "# TYPE unifi_watched_client_on_expected_ssid gauge",
    ]
    info_lines = [
        "# HELP unifi_watched_client_info Current SSID and network of a connected watched client (always 1).",
        "# TYPE unifi_watched_client_info gauge",
    ]
    for mac, expected, alias, sta in results:
        essid = (sta or {}).get("essid") or ""
        connected = 1 if essid else 0
        on_expected = 1 if essid == expected else 0
        base = f'mac="{_esc(mac)}",alias="{_esc(alias)}",expected_essid="{_esc(expected)}"'
        lines.append(f"unifi_watched_client_connected{{{base}}} {connected}")
        on_lines.append(f"unifi_watched_client_on_expected_ssid{{{base}}} {on_expected}")
        if connected:
            network = (sta or {}).get("network") or ""
            info_lines.append(
                f'unifi_watched_client_info{{{base},essid="{_esc(essid)}",network="{_esc(network)}"}} 1'
            )
    return "\n".join(lines + on_lines + info_lines + [""])


def is_unknown_station(body: bytes) -> bool:
    try:
        return (json.loads(body).get("meta") or {}).get("msg") == "api.err.UnknownStation"
    except (ValueError, AttributeError):
        return False


def fetch_sta(mac: str):
    """GET stat/sta/<mac>: the live station record, or None when not associated.

    Measured on Network 11.1.61: a MAC that is not associated answers HTTP 400
    {"meta":{"rc":"error","msg":"api.err.UnknownStation"}}. That is "not
    connected", not a poll failure; every other error still raises.
    """
    req = urllib.request.Request(
        f"{BASE_URL}/api/s/{SITE}/stat/sta/{mac}",
        headers={"X-API-KEY": API_KEY, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, context=_ssl_ctx(), timeout=TIMEOUT) as resp:
            body = resp.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 400 and is_unknown_station(exc.read()):
            return None
        raise
    payload = json.loads(body)
    if (payload.get("meta") or {}).get("rc") != "ok" or "data" not in payload:
        raise ValueError("stat/sta/<mac> answered without rc=ok/data")
    data = payload.get("data") or []
    return data[0] if data else None


def _esc(value: str) -> str:
    """Escape label values for Prometheus text format."""
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def fetch_wan():
    """Poll /stat/health for WAN throughput and gateway uptime."""
    req = urllib.request.Request(
        f"{BASE_URL}/api/s/{SITE}/stat/health",
        headers={"X-API-KEY": API_KEY, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, context=_ssl_ctx(), timeout=TIMEOUT) as resp:
        body = resp.read()
    payload = json.loads(body)
    data = payload.get("data") or []
    wan = next((s for s in data if s.get("subsystem") == "wan"), {}) or {}
    www = next((s for s in data if s.get("subsystem") == "www"), {}) or {}
    rx = int(wan.get("rx_bytes-r") or www.get("rx_bytes-r") or 0)
    tx = int(wan.get("tx_bytes-r") or www.get("tx_bytes-r") or 0)
    gw_stats = wan.get("gw_system-stats") or {}
    uptime = int(gw_stats.get("uptime") or 0)
    return rx, tx, uptime


def fetch_devices() -> list:
    """Poll /stat/device and return all device entries (callers filter by type)."""
    req = urllib.request.Request(
        f"{BASE_URL}/api/s/{SITE}/stat/device",
        headers={"X-API-KEY": API_KEY, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, context=_ssl_ctx(), timeout=TIMEOUT) as resp:
        body = resp.read()
    payload = json.loads(body)
    return payload.get("data") or []


def poll_loop():
    backoff = INTERVAL
    last_good_wan = None
    polls = 0
    controller_version = None
    gateway = None
    while True:
        # ── WAN / health poll ─────────────────────────────────────────────────
        wan_ok = False
        try:
            rx, tx, uptime = fetch_wan()
            # wq-263: stat/health sometimes answers without gw_system-stats (uptime 0
            # while the gateway is up; seen 2026-12-05 01:10Z). Keep the last good
            # uptime so a missing field never looks like a reboot.
            if uptime <= 0 and last_good_wan:
                uptime = last_good_wan[2]
            wan_ok = True
            last_good_wan = (rx, tx, uptime)
            backoff = INTERVAL
        except (urllib.error.URLError, urllib.error.HTTPError,
                json.JSONDecodeError, KeyError, ValueError, OSError) as exc:
            print(f"wan poll failed: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            rx, tx, uptime = last_good_wan if last_good_wan else (0, 0, 0)
            backoff = min(backoff * 2, 600)

        # ── AP / device poll (non-fatal — WAN still serves on AP failure) ─────
        ap_text = ""
        try:
            all_devices = fetch_devices()
            devices = [d for d in all_devices if d.get("type") == "uap"]
            gateway = pick_gateway(all_devices) or gateway
            ap_text = render_ap_metrics(devices)
            print(
                f"ap poll ok: {len(devices)} UAPs",
                file=sys.stderr,
                flush=True,
            )
        except (urllib.error.URLError, urllib.error.HTTPError,
                json.JSONDecodeError, KeyError, ValueError, OSError) as exc:
            print(f"ap poll failed: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            # Keep last ap_text if we had one, else leave empty.
            with _lock:
                ap_text = _state.get("ap_text", "")

        # ── watched clients (non-fatal; on error the series are dropped, not stale) ──
        watch_text = ""
        watched = parse_watch(WATCH_CLIENTS)
        if watched:
            try:
                results = [(m, e, a, fetch_sta(m)) for m, e, a in watched]
                watch_text = render_watch(results)
            except (urllib.error.URLError, urllib.error.HTTPError,
                    json.JSONDecodeError, KeyError, ValueError, OSError) as exc:
                print(f"watch poll failed: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)

        # ── controller version (non-fatal; last good value is kept) ──────────
        if polls % SYSINFO_EVERY == 0:
            try:
                controller_version = fetch_controller_version()
            except (urllib.error.URLError, urllib.error.HTTPError,
                    json.JSONDecodeError, KeyError, ValueError, OSError) as exc:
                print(f"sysinfo poll failed: {type(exc).__name__}", file=sys.stderr, flush=True)
        polls += 1
        version_text = render_versions(controller_version, gateway)

        with _lock:
            _state["wan_text"] = render_wan(rx, tx, uptime, ok=wan_ok)
            _state["version_text"] = version_text
            _state["ap_text"] = ap_text
            _state["watch_text"] = watch_text

        time.sleep(backoff + random.uniform(0, 5))


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path not in ("/", "/metrics"):
            self.send_error(404)
            return
        with _lock:
            body = (_state["wan_text"] + _state["ap_text"] + _state["watch_text"]
                    + _state["version_text"]).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args, **kwargs):  # silence access logs
        pass


def main():
    threading.Thread(target=poll_loop, daemon=True).start()
    print(f"unifi-exporter listening on :{LISTEN_PORT} (poll={INTERVAL}s)", flush=True)
    http.server.ThreadingHTTPServer(("", LISTEN_PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
