#!/usr/bin/env python3
"""check_probe_pin.py <profile-dir> <probe-cronjob.yaml>: the router in the profile must equal PIN_INIT_SHA256."""
import hashlib
import re
import sys
from pathlib import Path

ROUTER = "plugins/model-providers/family-cloud/__init__.py"


def matches(profile, cronjob):
    pins = re.findall(r'name: PIN_INIT_SHA256, value: "([0-9a-f]{64})"', Path(cronjob).read_text(encoding="utf-8"))
    router = Path(profile) / ROUTER
    if len(pins) != 1 or not router.is_file():
        return False
    return hashlib.sha256(router.read_bytes()).hexdigest() == pins[0]


if __name__ == "__main__":
    sys.exit(0 if matches(sys.argv[1], sys.argv[2]) else 1)
