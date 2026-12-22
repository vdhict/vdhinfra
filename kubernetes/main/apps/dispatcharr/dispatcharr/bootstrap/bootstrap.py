#!/usr/bin/env python3
"""dispatcharr-bootstrap (chg-2026-10-25-006): configure Dispatcharr via its API.

Idempotent: every step reads first and writes only what differs. Endpoints
were read from the Dispatcharr v0.33.0 source, not guessed:

  1. admin       GET/POST /api/accounts/initialize-superuser/
                 (apps/accounts/api_views.py initialize_superuser; POST is
                 accepted only while no user_level>=10 exists, from a
                 private-range client; this pod is 10.42.x)
  2. login       POST /api/accounts/token/ -> JWT "access" (Bearer)
  3. network     CoreSettings key "network_access" via /api/core/settings/
                 value {UI, STREAMS, XC_API, M3U_EPG: "cidr,cidr"}
                 (core/models.py NETWORK_ACCESS_KEY, dispatcharr/utils.py
                 network_access_allowed)
  4. provider    only when PROVIDER_SERVER_URL is set, else
                 "provider: not configured" and exit 0:
                 /api/m3u/accounts/  account_type "XC", max_streams 1
                   (the account's max_streams is synced to its default
                   profile, which enforces the connection pool)
                 /api/epg/sources/   source_type "xmltv",
                   url <server>/xmltv.php?username=..&password=..

  5. buffering   (tsk-2026-12-21-961) CoreSettings "proxy_settings" (a generous
                 buffer for the TS proxy) and "stream_settings".default_stream_profile
                 = the locked "Proxy" StreamProfile (the buffering proxy, not
                 Redirect). Endpoints as read from v0.35.0 core/serializers.py
                 (ProxySettingsSerializer bounds) and core/models.py.
  6. viewer      user VIEWER_USERNAME (user_level 0) with custom property
                 xc_password = VIEWER_PASSWORD: the Xtream login for TiViMate
                 (apps/accounts/xc_auth.py compares that property).
  7. groups      (tsk-2026-10-25-008) which live groups of the provider account
                 are loaded: CHANNEL_GROUPS, one rule per line, "regex" or
                 "start=regex" on the group name, first match wins; start is the
                 first channel number (the order on the TV). ".*" = all.
                 PATCH /api/m3u/accounts/{id}/group-settings/ (v0.35.0), then
                 POST /api/m3u/refresh/{id}/: the refresh removes the streams of
                 disabled groups and their auto-created channels.

LOGGING RULE: only step names, HTTP status codes, counts and booleans. Never
a URL, username, password, token or response body. Exceptions are reported
by class name only (their messages can contain the URL).
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("DISPATCHARR_URL", "http://dispatcharr.dispatcharr.svc.cluster.local:9191").rstrip("/")
ACCESS_KEYS = ("UI", "STREAMS", "XC_API", "M3U_EPG")
ACCOUNT_NAME = "provider"
EPG_NAME = "provider"
# Generous buffer for TiViMate behind Dispatcharr (bounds: ProxySettingsSerializer).
# new_client_behind_seconds = "New Client Buffer": a client starts this far behind live.
PROXY_WANTED = {
    "new_client_behind_seconds": 20,
    "init_min_buffer_seconds": 8,
    "init_buffer_max_wait_seconds": 12,
    "redis_chunk_ttl": 180,
    "channel_shutdown_delay": 5,
    "connection_timeout": 15,
    "stream_startup_timeout": 15,
    "max_retries": 5,
    "stream_retry_timeout": 5,
}
PROXY_DEFAULTS = {
    "buffering_timeout": 15, "buffering_speed": 1.0, "advanced_stream_analysis": True,
    "redis_chunk_ttl": 60, "channel_shutdown_delay": 0, "channel_init_grace_period": 60,
    "channel_client_wait_period": 5, "new_client_behind_seconds": 6,
    "init_min_buffer_seconds": 2, "init_buffer_max_wait_seconds": 3, "stream_startup_timeout": 8,
    "connection_timeout": 10, "validate_redirect_urls": True, "max_retries": 3, "stream_retry_timeout": 3,
}
STREAM_DEFAULTS = {
    "default_user_agent": None, "default_stream_profile": None, "m3u_hash_key": "",
    "default_output_format": "mpegts", "hdhr_output_profile_id": None,
    "hdhr_output_format": "mpegts", "hdhr_tuner_count": 0,
}


class StepError(Exception):
    """A step failed. The message is a step name, never a value."""


def log(step, **fields):
    out = []
    for key, value in fields.items():
        if isinstance(value, (bool, int)) or value is None:
            out.append(f"{key}={value}")
        elif isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,40}", value):
            out.append(f"{key}={value}")
        else:
            out.append(f"{key}=<redacted>")
    print(f"[dispatcharr-bootstrap] {step} " + " ".join(out), flush=True)


def env(name, required=True):
    value = os.environ.get(name, "")
    if required and not value:
        raise StepError(f"missing-env-{name}")
    return value


def api(method, path, body=None, token=None, timeout=60):
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw, status = response.read(), response.status
    except urllib.error.HTTPError as err:
        return err.code, None
    except Exception as err:  # noqa: BLE001 - class name only
        raise StepError(f"api-{type(err).__name__}") from None
    if not raw:
        return status, None
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, None


def as_list(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("results"), list):
        return data["results"]
    return []


def wait_ready():
    deadline = time.time() + 900
    last = 0
    while time.time() < deadline:
        try:
            last, data = api("GET", "/api/core/version/", timeout=10)
            if last == 200 and isinstance(data, dict):
                log("wait", status=last, ready=True)
                return
        except StepError:
            last = 0
        time.sleep(10)
    log("wait", status=last, ready=False)
    raise StepError("wait")


def step_admin(user, password):
    status, data = api("GET", "/api/accounts/initialize-superuser/")
    exists = isinstance(data, dict) and data.get("superuser_exists") is True
    log("1.admin-state", status=status, exists=exists)
    if status != 200:
        raise StepError("1.admin-state")
    if exists:
        return
    status, data = api("POST", "/api/accounts/initialize-superuser/", {"username": user, "password": password})
    created = isinstance(data, dict) and data.get("superuser_exists") is True
    log("1.admin-create", status=status, created=created)
    if status != 200 or not created:
        raise StepError("1.admin-create")


def step_login(user, password):
    status, data = api("POST", "/api/accounts/token/", {"username": user, "password": password})
    token = data.get("access") if isinstance(data, dict) else None
    log("2.login", status=status, token=bool(token))
    if status != 200 or not token:
        # A pre-existing admin that is not ours lands here: fail, never reset.
        raise StepError("2.login")
    return token


def step_network(token, cidrs):
    status, data = api("GET", "/api/core/settings/", token=token)
    rows = [r for r in as_list(data) if isinstance(r, dict) and r.get("key") == "network_access"]
    log("3.network-read", status=status, rows=len(rows))
    if status != 200 or len(rows) > 1:
        raise StepError("3.network-read")
    desired = ",".join(cidrs)
    if rows:
        row = rows[0]
        value = row.get("value") if isinstance(row.get("value"), dict) else {}
        if all(value.get(k) == desired for k in ACCESS_KEYS):
            log("3.network", action="unchanged")
        else:
            value = dict(value)
            value.update({k: desired for k in ACCESS_KEYS})
            status, _ = api("PATCH", f"/api/core/settings/{row['id']}/", {"value": value}, token=token)
            log("3.network", action="updated", status=status)
            if status != 200:
                raise StepError("3.network")
    else:
        status, _ = api("POST", "/api/core/settings/", {
            "key": "network_access", "name": "Network Access",
            "value": {k: desired for k in ACCESS_KEYS}}, token=token)
        log("3.network", action="created", status=status)
        if status not in (200, 201):
            raise StepError("3.network")
    status, data = api("GET", "/api/core/settings/", token=token)
    rows = [r for r in as_list(data) if isinstance(r, dict) and r.get("key") == "network_access"]
    value = rows[0].get("value") if rows and isinstance(rows[0].get("value"), dict) else {}
    ok = all(value.get(k) == desired for k in ACCESS_KEYS)
    log("3.network-readback", status=status, ok=ok, keys=sum(1 for k in ACCESS_KEYS if value.get(k) == desired))
    if not ok:
        raise StepError("3.network-readback")
    # This pod is in-cluster (10.42.x): it must still be allowed on the UI
    # list after the change, or the lists were wrong.
    status, _ = api("GET", "/api/core/settings/", token=token)
    log("3.self-still-allowed", status=status, ok=status == 200)
    if status != 200:
        raise StepError("3.self-still-allowed")


def upsert(token, path, name, desired, compare_keys, step):
    status, data = api("GET", path, token=token)
    rows = [r for r in as_list(data) if isinstance(r, dict) and r.get("name") == name]
    log(f"{step}-existing", status=status, count=len(rows))
    if status != 200 or len(rows) > 1:
        raise StepError(f"{step}-read")
    if rows:
        row = rows[0]
        if all(row.get(k) == desired[k] for k in compare_keys):
            log(step, action="unchanged")
            return row.get("id")
        status, _ = api("PATCH", f"{path}{row['id']}/", desired, token=token, timeout=120)
        log(step, action="updated", status=status)
        if status != 200:
            raise StepError(step)
        return row.get("id")
    status, created = api("POST", path, desired, token=token, timeout=120)
    log(step, action="created", status=status)
    if status not in (200, 201) or not isinstance(created, dict):
        raise StepError(step)
    return created.get("id")


def step_provider(token):
    server = env("PROVIDER_SERVER_URL", required=False).strip().rstrip("/")
    if not server:
        log("provider: not configured", skipped=True)
        return False
    if not re.fullmatch(r"https?://[^\s/?#@]+(/[^\s?#]*)?", server):
        log("4.provider-server-url", valid=False)
        raise StepError("4.provider-server-url")
    user = env("PROVIDER_USERNAME")
    password = env("PROVIDER_PASSWORD")
    max_streams = int(env("PROVIDER_MAX_STREAMS"))
    account = {
        "name": ACCOUNT_NAME,
        "account_type": "XC",
        "server_url": server,
        "username": user,
        "password": password,
        "max_streams": max_streams,
        "is_active": True,
        # Hours between automatic list refreshes, 0 = off. A partial answer of
        # the provider makes auto sync delete the other channels (seen 22-12).
        "refresh_interval": int(os.environ.get("PROVIDER_REFRESH_HOURS", "").strip() or 24),
    }
    # password is returned to admins (M3UAccountSerializer.to_representation),
    # so the comparison sees a changed password too.
    acc_id = upsert(token, "/api/m3u/accounts/", ACCOUNT_NAME, account,
                    ["account_type", "server_url", "username", "password", "max_streams", "is_active", "refresh_interval"],
                    "4.m3u-account")
    status, data = api("GET", f"/api/m3u/accounts/{acc_id}/", token=token)
    profiles = (data or {}).get("profiles") or [] if isinstance(data, dict) else []
    default = [p for p in profiles if isinstance(p, dict) and p.get("is_default")]
    log("4.m3u-account-readback", status=status,
        xc=isinstance(data, dict) and data.get("account_type") == "XC",
        max_streams_ok=isinstance(data, dict) and data.get("max_streams") == max_streams,
        default_profile_max_ok=bool(default) and default[0].get("max_streams") == max_streams)
    if status != 200 or not isinstance(data, dict) or data.get("max_streams") != max_streams:
        raise StepError("4.m3u-account-readback")

    epg_url = (f"{server}/xmltv.php?username={urllib.parse.quote(user, safe='')}"
               f"&password={urllib.parse.quote(password, safe='')}")
    epg = {"name": EPG_NAME, "source_type": "xmltv", "url": epg_url, "is_active": True, "refresh_interval": 24}
    upsert(token, "/api/epg/sources/", EPG_NAME, epg, ["source_type", "url", "is_active", "refresh_interval"], "4.epg-source")
    return True


def setting_row(token, key):
    status, data = api("GET", "/api/core/settings/", token=token)
    rows = [r for r in as_list(data) if isinstance(r, dict) and r.get("key") == key]
    if status != 200 or len(rows) > 1:
        raise StepError(f"5.read-{key}")
    return rows[0] if rows else None


def put_setting(token, key, name, defaults, wanted, step):
    """Merge `wanted` over the stored value (or the defaults when no row yet); read back."""
    row = setting_row(token, key)
    current = dict(row["value"]) if row and isinstance(row.get("value"), dict) else dict(defaults)
    desired = dict(current)
    desired.update(wanted)
    if row and current == desired:
        log(step, action="unchanged")
    elif row:
        status, _ = api("PATCH", f"/api/core/settings/{row['id']}/", {"value": desired}, token=token)
        log(step, action="updated", status=status)
        if status != 200:
            raise StepError(step)
    else:
        status, _ = api("POST", "/api/core/settings/", {"key": key, "name": name, "value": desired}, token=token)
        log(step, action="created", status=status)
        if status not in (200, 201):
            raise StepError(step)
    row = setting_row(token, key)
    value = row.get("value") if row and isinstance(row.get("value"), dict) else {}
    ok = all(value.get(k) == v for k, v in wanted.items())
    log(f"{step}-readback", ok=ok, keys=sum(1 for k, v in wanted.items() if value.get(k) == v))
    if not ok:
        raise StepError(f"{step}-readback")


def step_buffering(token):
    status, data = api("GET", "/api/core/streamprofiles/", token=token)
    proxies = [p for p in as_list(data) if isinstance(p, dict) and p.get("name") == "Proxy" and p.get("locked")]
    log("5.proxy-profile", status=status, count=len(proxies))
    if status != 200 or len(proxies) != 1:
        raise StepError("5.proxy-profile")
    put_setting(token, "proxy_settings", "Proxy Settings", PROXY_DEFAULTS, PROXY_WANTED, "5.proxy-settings")
    put_setting(token, "stream_settings", "Stream Settings", STREAM_DEFAULTS,
                {"default_stream_profile": proxies[0]["id"]}, "5.default-profile")


def step_viewer(token):
    user = env("VIEWER_USERNAME")
    password = env("VIEWER_PASSWORD")
    if not re.fullmatch(r"[A-Za-z0-9._@-]{1,150}", user) or not re.fullmatch(r"[A-Za-z0-9._@-]{16,128}", password):
        raise StepError("6.viewer-format")
    status, data = api("GET", "/api/accounts/users/", token=token)
    rows = [r for r in as_list(data) if isinstance(r, dict) and r.get("username") == user]
    log("6.viewer-existing", status=status, count=len(rows))
    if status != 200 or len(rows) > 1:
        raise StepError("6.viewer-read")
    if not rows:
        status, _ = api("POST", "/api/accounts/users/", {
            "username": user, "password": password, "user_level": 0,
            "custom_properties": {"xc_password": password}}, token=token)
        log("6.viewer", action="created", status=status)
        if status not in (200, 201):
            raise StepError("6.viewer")
    else:
        props = dict(rows[0].get("custom_properties") or {})
        if props.get("xc_password") == password and rows[0].get("user_level") == 0:
            log("6.viewer", action="unchanged")
        else:
            props["xc_password"] = password
            status, _ = api("PATCH", f"/api/accounts/users/{rows[0]['id']}/",
                            {"user_level": 0, "custom_properties": props}, token=token)
            log("6.viewer", action="updated", status=status)
            if status != 200:
                raise StepError("6.viewer")
    status, data = api("GET", "/api/accounts/users/", token=token)
    ok = any(isinstance(r, dict) and r.get("username") == user and (r.get("custom_properties") or {}).get("xc_password") == password
             for r in as_list(data))
    log("6.viewer-readback", status=status, ok=ok)
    if not ok:
        raise StepError("6.viewer-readback")


def group_rules(spec):
    rules = []
    for line in (line.strip() for line in spec.splitlines()):
        if not line:
            continue
        start, sep, pattern = line.partition("=")
        number = int(start) if sep and start.isdigit() else None
        rules.append((number, re.compile(pattern if number is not None else line)))
    return rules


def step_groups(token, spec):
    """Enable exactly the groups matching pattern. Every other property of a relation is sent back unchanged:
    the endpoint overwrites them all, and custom_properties holds the provider's category id (xc_id)."""
    rules = group_rules(spec)
    if not rules:
        log("7.groups", skipped=True)
        return
    status, accounts = api("GET", "/api/m3u/accounts/", token=token)
    ids = [a["id"] for a in as_list(accounts) if a.get("name") == ACCOUNT_NAME]
    if status != 200 or len(ids) != 1:
        raise StepError("7.groups-account")
    status, account = api("GET", f"/api/m3u/accounts/{ids[0]}/", token=token)
    status2, groups = api("GET", "/api/channels/groups/", token=token)
    if status != 200 or status2 != 200:
        raise StepError("7.groups-read")
    names = {g["id"]: g["name"] for g in as_list(groups)}
    relations = account.get("channel_groups") or []
    keep = {}  # group id -> first channel number, or None
    for r in relations:
        name = names.get(r["channel_group"], "")
        rule = next((rule for rule in rules if rule[1].search(name)), None)
        if rule:
            keep[r["channel_group"]] = rule[0]
    if not keep:  # a typo must never empty the whole list
        log("7.groups", matched=0, of=len(relations))
        raise StepError("7.groups-nothing-matches")
    changes = []
    for r in relations:
        on = r["channel_group"] in keep
        start = keep.get(r["channel_group"])
        if start is None:
            start = r.get("auto_sync_channel_start")
        if bool(r.get("enabled")) == on and (not on or (r.get("auto_channel_sync")
                                                        and r.get("auto_sync_channel_start") == start)):
            continue
        changes.append({
            "channel_group": r["channel_group"],
            "enabled": on,
            "auto_channel_sync": on,
            "auto_sync_channel_start": start,
            "auto_sync_channel_end": r.get("auto_sync_channel_end"),
            "custom_properties": r.get("custom_properties") or {},
        })
    log("7.groups", relations=len(relations), wanted=len(keep), changes=len(changes))
    if not changes:
        return
    status, _ = api("PATCH", f"/api/m3u/accounts/{ids[0]}/group-settings/",
                    {"group_settings": changes}, token=token, timeout=180)
    log("7.groups-set", status=status)
    if status != 200:
        raise StepError("7.groups-set")
    # a restricted list must not grow by itself when the provider adds a group
    status, _ = api("PATCH", f"/api/m3u/accounts/{ids[0]}/",
                    {"auto_enable_new_groups_live": len(keep) == len(relations)}, token=token)
    log("7.groups-new", status=status)
    if status != 200:
        raise StepError("7.groups-new")
    status, _ = api("POST", f"/api/m3u/refresh/{ids[0]}/", {}, token=token)
    log("7.groups-refresh", status=status)
    if status not in (200, 202):
        raise StepError("7.groups-refresh")


def main():
    user = env("DISPATCHARR_ADMIN_USER")
    password = env("DISPATCHARR_ADMIN_PASS")
    cidrs = [c.strip() for c in env("NETWORK_CIDRS").split(",") if c.strip()]
    for cidr in cidrs:
        if not re.fullmatch(r"[0-9.]+/[0-9]{1,2}", cidr):
            raise StepError("network-cidrs-format")
    log("inputs", admin_pass_len=len(password), cidrs=len(cidrs),
        provider_configured=bool(os.environ.get("PROVIDER_SERVER_URL", "").strip()))
    wait_ready()
    step_admin(user, password)
    token = step_login(user, password)
    step_network(token, cidrs)
    configured = step_provider(token)
    step_buffering(token)
    step_viewer(token)
    if configured:
        step_groups(token, os.environ.get("CHANNEL_GROUPS", "").strip())
    log("done", ok=True, provider_configured=configured)


if __name__ == "__main__":
    try:
        main()
    except StepError as err:
        log("FAILED", failed_step=str(err)[:40])
        sys.exit(1)
    except BaseException as err:  # noqa: BLE001 - class name only, no message, no traceback
        log("FAILED", error=type(err).__name__)
        sys.exit(1)
