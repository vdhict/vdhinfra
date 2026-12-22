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


def problems(profile):
    profile = Path(profile)
    settings = profile / CLOUD / "settings.json"
    if not settings.is_file():
        return []
    pins = json.loads(settings.read_text(encoding="utf-8"))
    bad = []
    for key, path in (("soul", profile / "SOUL.md"), ("cloud_soul", profile / CLOUD / "cloud-SOUL.md")):
        digest, chars = pins.get(key + "_sha256"), pins.get(key + "_chars")
        if digest is None and chars is None and not (key == "cloud_soul" and path.is_file()):
            continue   # this profile has no such pin and no such text
        text = path.read_text(encoding="utf-8").strip() if path.is_file() else None
        if text is None or hashlib.sha256(text.encode()).hexdigest() != digest or len(text) != chars:
            bad.append(key + "_sha256/" + key + "_chars does not fit " + path.name)
    return bad


if __name__ == "__main__":
    found = problems(sys.argv[1])
    for line in found:
        print(line)
    sys.exit(1 if found else 0)
