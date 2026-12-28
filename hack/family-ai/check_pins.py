#!/usr/bin/env python3
"""Red when a family-cloud pin in settings.json does not fit the text in the same profile directory.

The router sends a turn to the cloud only when SOUL.md (stripped) matches soul_sha256/soul_chars and cloud-SOUL.md
(stripped) matches cloud_soul_sha256/cloud_soul_chars. A mismatch is silent in the running pod (every turn goes to
the local model), so it has to fail at build time (tsk-2026-12-22-127).
Usage: check_pins.py <profile directory>. Prints field names only, never the text.
"""
import hashlib
import json
import sys
from pathlib import Path

CLOUD = "plugins/model-providers/family-cloud"


def _paths(profile):
    profile = Path(profile)
    return {"soul": profile / "SOUL.md", "cloud_soul": profile / CLOUD / "cloud-SOUL.md"}


def _pin(key, path):
    text = path.read_text(encoding="utf-8").strip()
    return {key + "_sha256": hashlib.sha256(text.encode()).hexdigest(), key + "_chars": len(text)}


def _checks(profile):
    profile = Path(profile)
    settings = profile / CLOUD / "settings.json"
    if not settings.is_file():
        return
    pins = json.loads(settings.read_text(encoding="utf-8"))
    for key, path in _paths(profile).items():
        digest, chars = pins.get(key + "_sha256"), pins.get(key + "_chars")
        if digest is None and chars is None and not (key == "cloud_soul" and path.is_file()):
            continue
        fits = path.is_file() and all(pins.get(k) == v for k, v in _pin(key, path).items())
        yield key, path, fits


def problems(profile):
    return [key + "_sha256/" + key + "_chars does not fit " + path.name
            for key, path, fits in _checks(profile) if not fits]


def fitting(profile):
    return {key for key, _, fits in _checks(profile) if fits}


def repin(profile, keys):
    """Use only keys that fit before editing. A stale pin can keep cloud routing off."""
    settings = Path(profile) / CLOUD / "settings.json"
    if not keys or not settings.is_file():
        return False
    raw = settings.read_bytes().decode("utf-8")
    pins = json.loads(raw)
    updates = {}
    for key, path in _paths(profile).items():
        if key in keys and path.is_file():
            updates.update(_pin(key, path))
    if all(pins.get(k) == v for k, v in updates.items()):
        return False
    pins.update(updates)
    lines = raw.strip().splitlines()
    indent = lines[1][:len(lines[1]) - len(lines[1].lstrip())] if len(lines) > 1 else None
    separators = ("," if indent is not None or ", " not in raw else ", ", ": " if ": " in raw else ":")
    result = json.dumps(pins, ensure_ascii=False, indent=indent, separators=separators)
    if "\r\n" in raw:
        result = result.replace("\n", "\r\n")
    settings.write_bytes((result + raw[len(raw.rstrip()):]).encode("utf-8"))
    return True


if __name__ == "__main__":
    found = problems(sys.argv[1])
    for line in found:
        print(line)
    sys.exit(1 if found else 0)
