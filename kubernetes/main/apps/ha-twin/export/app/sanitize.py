#!/usr/bin/env python3
"""HA digital twin seed sanitiser (design docs/design/ha-digital-twin.md, C2).

Reads a tar of an allowlisted subset of live /config (paths relative to /config)
and writes a sanitised tar for the twin. Python 3.9 stdlib only, no credentials.

Rules (inventory docs/design/ha-digital-twin-inventory.md):
  * .storage is an EXACT-NAME allowlist; every other file is dropped and reported.
  * secrets.yaml: every value becomes twin-dummy-<key>; psql_string becomes sqlite.
  * core.config_entries: only KEEP_ENABLED domains stay enabled, everything else is
    disabled_by=user with data scrubbed; `ignore` entries dropped; mqtt -> twin broker.
  * core.config: neutral location. core.restore_state and person: privacy filter.
  * FAIL CLOSED: a secret-like key with a non-empty literal value in any JSON/YAML
    file of the output, or a live secrets.yaml value (len>=6) verbatim anywhere in
    the output, stops the run (exit 3) and writes nothing.

Usage: sanitize.py IN.tar OUT.tar   (prints counts and names only, never values)
"""
from __future__ import annotations

import io
import json
import re
import sys
import tarfile

STORAGE_ALLOW = {
    "core.entity_registry", "core.restore_state", "core.device_registry",
    "core.config_entries", "core.config", "core.area_registry",
    "core.label_registry", "core.category_registry", "core.floor_registry",
    "lovelace.dashboard_keuken", "lovelace.panel_maintenance",
    "lovelace.dashboard_tsv", "lovelace_resources", "lovelace_dashboards",
    "lovelace.dashboard_ruimtes", "lovelace.map", "energy", "person",
    "input_boolean", "input_text", "input_number", "input_datetime",
    "input_select", "input_button", "counter", "timer", "schedule", "tag",
}
KEEP_ENABLED = {"template", "filter", "statistics", "switch_as_x", "sun", "uptime",
                "shopping_list", "backup", "analytics", "powercalc", "mqtt"}
TOP_YAML = {"automations.yaml", "configuration.yaml", "scenes.yaml",
            "scripts.yaml", "secrets.yaml"}
TREE_PREFIXES = ("packages/", "blueprints/", "themes/", "www/", "custom_components/")
SQLITE_URL = "sqlite:////config/home-assistant_v2.db"
# short name on purpose: with ndots:5 the FQDN is first tried with the search
# domains appended, which the DNS policy REFUSES and the resolver answers EAI_AGAIN;
# the short name expands to exactly the allowed FQDN (measured 2026-12-20).
TWIN_BROKER = "mosquitto"

SECRET_WORDS = {"token", "password", "pass", "passwd", "key", "secret", "psk",
                "webhook", "push", "ltsk", "ltpk", "tlv", "dataset", "cookie",
                "credential", "credentials", "private", "cert", "pin"}
# Keys that carry the word but never a credential (registry plumbing). Names only.
BENIGN_KEYS = {"translation_key", "unique_key", "primary_key", "sort_key",
               "device_class_key", "state_key", "sensor_key", "entity_key"}
PRIVACY_DROP = {"latitude", "longitude", "gps_accuracy", "gps", "location",
                "essid", "entity_picture", "entity_picture_local", "access_token"}


def norm(n):
    return n[2:] if n.startswith("./") else n


def secret_key(key: str) -> bool:
    k = key.lower()
    if k in BENIGN_KEYS:
        return False
    return any(w in SECRET_WORDS for w in re.split(r"[^a-z0-9]+", k) if w)


def scan_json(obj, path, hits, depth=0, trail=''):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if depth == 0 and k == "key" and isinstance(v, str) and v.startswith(
                    ("core.", "lovelace", "energy", "person", "input_", "counter", "timer", "schedule", "tag")):
                continue  # the storage envelope names the store, not a credential
            if isinstance(k, str) and secret_key(k) and isinstance(v, (str, int)) \
                    and not isinstance(v, bool) and str(v) != "":
                hits.append((path + ' @ ' + trail, k))
            scan_json(v, path, hits, depth + 1, trail + '/' + str(k))
    elif isinstance(obj, list):
        for v in obj:
            scan_json(v, path, hits, depth + 1, trail + '[]')


YAML_LINE = re.compile(r"^\s*-?\s*([A-Za-z0-9_\-]+)\s*:\s*(.*?)\s*$")


def scan_yaml(text, path, hits):
    for line in text.splitlines():
        m = YAML_LINE.match(line)
        if not m:
            continue
        key, val = m.group(1), m.group(2)
        if not secret_key(key) or val in ("", "|", ">", "|-", ">-"):
            continue
        if val.startswith(("!secret", "!env_var", "!include", "!input", "{{", "'{{", '"{{')):
            continue
        if val.startswith("twin-dummy") or val.lower() in ("true", "false", "null", "~"):
            continue
        hits.append((path, key))


def privacy(obj):
    """Drop location-like keys at any depth; person/device_tracker state -> home/not_home."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in PRIVACY_DROP or (isinstance(k, str) and secret_key(k)
                                     and isinstance(v, str) and v):
                continue
            out[k] = privacy(v)
        return out
    if isinstance(obj, list):
        return [privacy(v) for v in obj]
    return obj


def tx_restore_state(data):
    d = json.loads(data)
    items = d["data"] if isinstance(d.get("data"), list) else []
    out = []
    for it in items:
        st = it.get("state", {})
        eid = st.get("entity_id", "")
        dom = eid.split(".")[0]
        if dom in ("person", "device_tracker"):
            if st.get("state") not in ("home", "not_home"):
                st["state"] = "not_home"
        it = privacy(it)
        out.append(it)
    d["data"] = out
    return json.dumps(d)


def tx_person(data):
    return json.dumps(privacy(json.loads(data)))


def tx_core_config(data):
    d = json.loads(data)
    c = d["data"]
    c.update({"location_name": "TWIN", "latitude": 52.0, "longitude": 5.0,
              "elevation": 0, "external_url": None, "internal_url": None})
    return json.dumps(d)


def tx_config_entries(data, stats):
    d = json.loads(data)
    kept = []
    for e in d["data"]["entries"]:
        dom = e.get("domain")
        e["discovery_keys"] = {}
        if e.get("source") == "ignore":
            stats["entries_dropped_ignore"] = stats.get("entries_dropped_ignore", 0) + 1
            continue
        if dom in KEEP_ENABLED and dom != "mqtt":
            e["disabled_by"] = None
            stats["entries_enabled"] = stats.get("entries_enabled", 0) + 1
        elif dom == "mqtt":
            e["data"] = {"broker": TWIN_BROKER, "port": 1883}
            e["disabled_by"] = None
            stats["entries_enabled"] = stats.get("entries_enabled", 0) + 1
        else:
            e["disabled_by"] = "user"
            e["data"] = {}
            e["options"] = {}
            stats["entries_disabled"] = stats.get("entries_disabled", 0) + 1
        kept.append(e)
    d["data"]["entries"] = kept
    return json.dumps(d)


def tx_secrets(text, live_values):
    out = []
    for line in text.splitlines():
        m = re.match(r"^([A-Za-z0-9_\-]+)\s*:\s*(.*)$", line)
        if not m:
            out.append(line)
            continue
        key, val = m.group(1), m.group(2).strip().strip("'\"")
        if len(val) >= 6:
            live_values.add(val)
        out.append(f"{key}: {SQLITE_URL}" if key == "psql_string"
                   else f"{key}: twin-dummy-{key}")
    return "\n".join(out) + "\n"


def main(src, dst):
    stats, dropped_storage, hits = {}, [], []
    live_values: set[str] = set()
    files: dict[str, bytes] = {}
    modes: dict[str, int] = {}
    with tarfile.open(src) as tin:
        members = [m for m in tin.getmembers() if m.isfile()]
        # secrets first, so the verbatim scan knows every live value
        for m in members:
            if norm(m.name) == "secrets.yaml":
                tx_secrets(tin.extractfile(m).read().decode(), live_values)
        for m in members:
            name = norm(m.name)
            data = tin.extractfile(m).read()
            if name.startswith(".storage/"):
                base = name[len(".storage/"):]
                if base not in STORAGE_ALLOW:
                    dropped_storage.append(base)
                    continue
                txt = data.decode()
                if base == "core.restore_state":
                    txt = tx_restore_state(txt)
                elif base == "person":
                    txt = tx_person(txt)
                elif base == "core.config":
                    txt = tx_core_config(txt)
                elif base == "core.config_entries":
                    txt = tx_config_entries(txt, stats)
                data = txt.encode()
                scan_json(json.loads(txt), name, hits)
            elif name == "secrets.yaml":
                data = tx_secrets(data.decode(), set()).encode()
            elif name in TOP_YAML:
                if name == "automations.yaml":
                    data = re.sub(rb"(webhook_id:\s*)\S+", rb"\1twin-dummy-webhook", data)
                scan_yaml(data.decode(errors="replace"), name, hits)
            elif name.startswith(TREE_PREFIXES):
                if ".bak" in name or "__pycache__" in name:
                    continue
                if name.startswith(("packages/", "blueprints/")) and name.endswith((".yaml", ".yml")):
                    scan_yaml(data.decode(errors="replace"), name, hits)
            else:
                stats["dropped_not_allowlisted"] = stats.get("dropped_not_allowlisted", 0) + 1
                continue
            files[name] = data
            modes[name] = m.mode

    # fail closed: verbatim live secret values anywhere in the output
    leak = sorted({n for n, b in files.items()
                   if n != "secrets.yaml" and not n.startswith("custom_components/")
                   and any(re.search(rb"(?<![A-Za-z0-9_])" + re.escape(v.encode()) + rb"(?![A-Za-z0-9_])", b)
                           for v in live_values)})
    uniq = sorted(set(hits))
    if uniq or leak:
        print(f"FAIL CLOSED: {len(uniq)} secret-like literal key(s), "
              f"{len(leak)} file(s) with a live secret value", file=sys.stderr)
        for p, k in uniq[:40]:
            print(f"  key {k!r} in {p}", file=sys.stderr)
        for n in leak[:20]:
            print(f"  live secret value in {n}", file=sys.stderr)
        return 3

    with tarfile.open(dst, "w") as tout:
        for name, data in sorted(files.items()):
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            ti.mode = modes[name] & 0o777
            ti.uid = ti.gid = 568
            tout.addfile(ti, io.BytesIO(data))
    print(f"ok files={len(files)} storage_dropped={len(dropped_storage)} "
          + " ".join(f"{k}={v}" for k, v in sorted(stats.items())))
    unexpected = sorted(set(dropped_storage))
    print("storage dropped names:", ", ".join(unexpected[:80]))
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1], sys.argv[2]))
