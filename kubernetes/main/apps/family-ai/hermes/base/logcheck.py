"""Verify the scrub installed by Python at startup."""
import logging
import sys


if "sitecustomize" not in sys.modules:
    sys.exit("logcheck: sitecustomize did not load")

factory = logging.getLogRecordFactory()
if getattr(factory, "__module__", None) != "sitecustomize":
    sys.exit("logcheck: scrub factory missing")

probe = "hermes-logcheck-dummy"
try:
    record = factory("logcheck", logging.INFO, __file__, 1, "msg=%r", (probe,), None)
    if probe in record.getMessage():
        sys.exit("logcheck: message not redacted")
except Exception:
    sys.exit("logcheck: record check failed")

for name in ("stdout", "stderr"):
    write = getattr(getattr(sys, name), "write", None)
    if getattr(write, "__module__", None) != "sitecustomize" or getattr(write, "__name__", None) != "scrubbed":
        sys.exit(f"logcheck: {name} wrapper missing")

print("logcheck: ok")
