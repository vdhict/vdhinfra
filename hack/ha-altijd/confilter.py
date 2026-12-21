#!/usr/bin/env python3
"""Config filter for the slim Home Assistant (card tsk-2026-12-21-122).

Reads a tar of main's /config and writes the reduced tar for the slim HA in the VM.
Same shape as hack/ha-twin/sanitize.py and it reuses that file's helpers, but the goal
is the opposite in one place: the twin must reach no device, the slim HA must. So
the credentials of the local devices on the allowlist stay; everything else goes.
The output therefore holds real keys: it is written with mode 600 and the caller
keeps it off every shared place.

Allowlist, unknown is dropped (not disabled):
  * .storage: exact names; config entries by domain; devices and entities only when
    their config entry survives (YAML entities without an entry stay).
  * configuration.yaml and packages: top-level blocks by integration name; platform
    lists (sensor:, light: and so on) per item by platform.
  * custom_components: only the directories in CUSTOM_KEEP.
  * recorder: always SQLite, whatever main uses. secrets.yaml: only keys still in use.
  * automations, scripts, scenes: by id from a list file, no list means none.

FAIL CLOSED (exit 3, nothing written) when a Postgres address or a dropped secret
is still found in the output, or when a needed file is missing or unreadable.

Usage: confilter.py IN.tar OUT.tar [KEEP.json]
  KEEP.json: {"automations": [ids], "scripts": [names], "scenes": [ids]}
Prints counts and integration names only, never values.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import sys
import tarfile

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location(
    "ha_twin_sanitize", os.path.join(HERE, "..", "ha-twin", "sanitize.py"))
twin = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(twin)

SQLITE_URL = twin.SQLITE_URL

# Local devices and helpers of the design. "cloud" is Nabu Casa, the one cloud exception.
# mqtt, zwave_js are build step 7 and are left out until then.
ENTRY_KEEP = {
    "hue", "homewizard", "mobile_app", "cloud",
    "template", "filter", "statistics", "switch_as_x", "group", "min_max",
    "threshold", "derivative", "sun", "input_boolean",
}
# Needed for the same login and names: the twin drops these, slim keeps them.
STORAGE_KEEP = (twin.STORAGE_ALLOW - {"lovelace.dashboard_tsv", "lovelace.panel_maintenance", "energy"}) | {
    "auth", "auth_provider.homeassistant", "onboarding", "core.uuid", "http", "http.auth",
    "cloud", "mobile_app", "zone", "frontend.system_data",
}
YAML_KEEP = {
    "homeassistant", "http", "frontend", "config", "api", "auth", "websocket_api", "history",
    "logbook", "logger", "mobile_app", "cloud", "person", "sun", "zone", "system_health",
    "input_boolean", "input_number", "input_select", "input_text", "input_datetime",
    "input_button", "counter", "timer", "schedule", "group", "template",
    "automation", "script", "scene", "lovelace",
}
PLATFORM_BLOCKS = {"sensor", "binary_sensor", "light", "switch", "cover", "climate", "fan", "notify"}
PLATFORM_KEEP = {"template", "group", "min_max", "statistics", "filter", "threshold",
                 "derivative", "history_stats"}
TREE_KEEP = ("blueprints/", "themes/", "www/")
CUSTOM_KEEP: set = set()  # HACS code is unknown until judged one by one
REQUIRED = ("configuration.yaml", ".storage/core.config_entries",
            ".storage/core.entity_registry", ".storage/core.device_registry")

TOP_KEY = re.compile(r"^([A-Za-z0-9_]+)(?:[ ]+[^:]*)?:(.*)$")
SECRET_REF = re.compile(r"!secret\s+([A-Za-z0-9_\-]+)")


class FailClosed(Exception):
    pass


def blocks(text):
    """Split YAML text in (top-level key or None, lines). No YAML parser: HA tags stay as they are."""
    cur, out = (None, []), []
    for line in text.splitlines():
        if line[:1] not in ("", " ", "\t", "#", "-") and line.strip() not in ("---", "..."):
            m = TOP_KEY.match(line)
            if not m:
                raise FailClosed("a top-level YAML line is not understood")
            out.append(cur)
            cur = (m.group(1), [line])
        else:
            cur[1].append(line)
    out.append(cur)
    return [b for b in out if b[1]]


def items(lines):
    """Split a list body in items at the smallest dash indent."""
    dashes = [len(x) - len(x.lstrip()) for x in lines if x.lstrip().startswith("- ")]
    if not dashes:
        return []
    ind, out = min(dashes), []
    for x in lines:
        if x.startswith(" " * ind + "- "):
            out.append([x])
        elif out:
            out[-1].append(x)
    return out


def item_field(item, name):
    """Value of a key of the item itself, not of something nested deeper."""
    first = item[0]
    body = len(first) - len(first.lstrip()) + 2
    for n, x in enumerate(item):
        s = x[body:] if n == 0 or x[:body].strip() == "" else ""
        m = re.match(r"^" + re.escape(name) + r"\s*:\s*(.*?)\s*(?:#.*)?$", s)
        if m:
            return m.group(1).strip("'\"")
    return None


def tx_yaml(text, dropped):
    """configuration.yaml or one package: keep allowlisted integrations only."""
    out = []
    for key, lines in blocks(text):
        if key is None:
            out += [x for x in lines if not x.strip() or x.lstrip().startswith("#") or x.strip() == "---"]
        elif key in PLATFORM_BLOCKS:
            keep = []
            for it in items(lines[1:]):
                plat = item_field(it, "platform")
                if plat in PLATFORM_KEEP:
                    keep += it
                else:
                    dropped.add(f"{key}.{plat or 'unknown'}")
            if keep:
                out += [lines[0]] + keep
        elif key in YAML_KEEP:
            out += lines
        else:
            dropped.add(key)
    return "\n".join(out) + "\n"


def tx_configuration(text, dropped):
    body = tx_yaml(text, dropped)
    dropped.discard("recorder")  # replaced, not lost
    return body + f"\nrecorder:\n  db_url: {SQLITE_URL}\n  purge_keep_days: 3\n"


def tx_list(text, field_name, wanted):
    body = [x for x in text.splitlines() if x.strip() != "[]"]
    kept = [it for it in items(body) if item_field(it, field_name) in wanted]
    return ("\n".join("\n".join(it) for it in kept) + "\n") if kept else "[]\n", len(kept)


def tx_scripts(text, wanted):
    kept = [b for b in blocks(text) if b[0] in wanted]
    return ("\n".join("\n".join(b[1]) for b in kept) + "\n") if kept else "{}\n", len(kept)


def tx_entries(data, dropped):
    d = json.loads(data)
    kept = []
    for e in d["data"]["entries"]:
        if e.get("domain") in ENTRY_KEEP and e.get("source") != "ignore":
            kept.append(e)
        elif e.get("source") != "ignore":
            dropped.add(str(e.get("domain")))
    d["data"]["entries"] = kept
    return json.dumps(d), {e["entry_id"] for e in kept}


def tx_devices(data, entries):
    d = json.loads(data)
    kept = []
    for dev in d["data"]["devices"]:
        own = [c for c in dev.get("config_entries", []) if c in entries]
        if own:
            dev["config_entries"] = own
            if dev.get("primary_config_entry") not in own:
                dev["primary_config_entry"] = own[0]
            sub = dev.get("config_entries_subentries")
            if isinstance(sub, dict):
                dev["config_entries_subentries"] = {k: v for k, v in sub.items() if k in own}
            kept.append(dev)
    d["data"]["devices"] = kept
    d["data"]["deleted_devices"] = []
    return json.dumps(d), {x["id"] for x in kept}


def tx_entities(data, entries, devices):
    d = json.loads(data)
    kept = []
    for e in d["data"]["entities"]:
        ce = e.get("config_entry_id")
        if (ce in entries) or (ce is None and e.get("platform") in YAML_KEEP | PLATFORM_KEEP):
            if e.get("device_id") not in devices:
                e["device_id"] = None
            kept.append(e)
    d["data"]["entities"] = kept
    d["data"]["deleted_entities"] = []
    return json.dumps(d), {e["entity_id"] for e in kept}


def tx_restore(data, entity_ids):
    """Old states only for entities that exist, and without location or tokens (twin rule)."""
    d = json.loads(twin.tx_restore_state(data))
    d["data"] = [x for x in d["data"] if x.get("state", {}).get("entity_id") in entity_ids]
    return json.dumps(d)


def tx_secrets(text, used):
    """Returns the kept lines and the values of the dropped ones (for the leak check)."""
    out, gone = [], set()
    for line in text.splitlines():
        m = re.match(r"^([A-Za-z0-9_\-]+)\s*:\s*(.*)$", line)
        if not m:
            continue
        if m.group(1) in used:
            out.append(line)
        else:
            val = m.group(2).strip().strip("'\"")
            if len(val) >= 6:
                gone.add(val)
    return "\n".join(out) + "\n", gone


def transform(files, keep):
    """files: {name: bytes} of main's /config. Returns (output files, stats)."""
    missing = [n for n in REQUIRED if n not in files]
    if missing:
        raise FailClosed("missing: " + ", ".join(missing))
    dropped, out, stats = set(), {}, {}

    def text(name):
        return files[name].decode("utf-8")

    st, entry_ids = tx_entries(text(".storage/core.config_entries"), dropped)
    out[".storage/core.config_entries"] = st
    st, dev_ids = tx_devices(text(".storage/core.device_registry"), entry_ids)
    out[".storage/core.device_registry"] = st
    st, ent_ids = tx_entities(text(".storage/core.entity_registry"), entry_ids, dev_ids)
    out[".storage/core.entity_registry"] = st
    out["configuration.yaml"] = tx_configuration(text("configuration.yaml"), dropped)
    storage_dropped = 0
    for name in sorted(files):
        if name in out or name == "secrets.yaml":
            continue
        if name.startswith(".storage/"):
            base = name[len(".storage/"):]
            if base not in STORAGE_KEEP:
                storage_dropped += 1
            elif base == "core.restore_state":
                out[name] = tx_restore(text(name), ent_ids)
            else:
                out[name] = files[name]
        elif name == "automations.yaml":
            out[name], stats["automations"] = tx_list(text(name), "id", set(keep.get("automations", [])))
        elif name == "scenes.yaml":
            out[name], stats["scenes"] = tx_list(text(name), "id", set(keep.get("scenes", [])))
        elif name == "scripts.yaml":
            out[name], stats["scripts"] = tx_scripts(text(name), set(keep.get("scripts", [])))
        elif name.startswith("packages/") and name.endswith((".yaml", ".yml")):
            body = tx_yaml(text(name), dropped)
            # Rules inside a package are not on the list, so they do not run.
            body = "".join("\n".join(b[1]) + "\n" for b in blocks(body)
                           if b[0] not in ("automation", "script", "scene"))
            if any(b[0] for b in blocks(body)):
                out[name] = body
        elif name.startswith("custom_components/") and name.split("/")[1] in CUSTOM_KEEP:
            out[name] = files[name]
        elif name.startswith(TREE_KEEP) and ".bak" not in name:
            out[name] = files[name]
    out = {n: (d if isinstance(d, bytes) else d.encode()) for n, d in out.items()}
    used = {m for n, d in out.items() if n.endswith((".yaml", ".yml"))
            for m in SECRET_REF.findall(d.decode("utf-8", "replace"))}
    if "secrets.yaml" in files:
        sec, gone = tx_secrets(text("secrets.yaml"), used)
        out["secrets.yaml"] = sec.encode()
        leak = sorted(n for n, d in out.items() if any(v.encode() in d for v in gone))
        if leak:
            raise FailClosed("a dropped secret is still in: " + ", ".join(leak))
    pg = sorted(n for n, d in out.items() if re.search(rb"postgres(ql)?(\+\w+)?://", d))
    if pg:
        raise FailClosed("a Postgres address is still in: " + ", ".join(pg))
    stats.update(files=len(out), storage_dropped=storage_dropped, entries=len(entry_ids),
                 devices=len(dev_ids), entities=len(ent_ids), dropped=sorted(dropped))
    return out, stats


def main(src, dst, keep_file=None):
    keep = {}
    if keep_file:
        with open(keep_file, encoding="utf-8") as fh:
            keep = json.load(fh)
    with tarfile.open(src) as tin:
        files = {twin.norm(m.name): tin.extractfile(m).read() for m in tin.getmembers() if m.isfile()}
    if any(n.startswith("/") or ".." in n.split("/") for n in files):
        print("FAIL CLOSED: unsafe path in the input", file=sys.stderr)
        return 3
    try:
        out, stats = transform(files, keep)
    except (FailClosed, ValueError, KeyError, TypeError, AttributeError) as e:
        why = str(e) if isinstance(e, FailClosed) else "unexpected shape (" + type(e).__name__ + ")"
        print("FAIL CLOSED: " + why, file=sys.stderr)
        return 3
    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "wb") as fh, tarfile.open(fileobj=fh, mode="w") as tout:
        for name, data in sorted(out.items()):
            ti = tarfile.TarInfo(name)
            ti.size, ti.mode = len(data), 0o600
            tout.addfile(ti, io.BytesIO(data))
    dropped = stats.pop("dropped")
    print("ok " + " ".join(f"{k}={v}" for k, v in sorted(stats.items())))
    print("dropped integrations:", ", ".join(dropped))
    return 0


if __name__ == "__main__":
    if len(sys.argv) not in (3, 4):
        print(__doc__)
        sys.exit(2)
    sys.exit(main(*sys.argv[1:]))
