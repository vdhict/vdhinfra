"""Verify the scrub installed by Python at startup."""
import logging
import os
import sys


def capture_probe(stream, probe):
    stream.flush()
    fd = stream.fileno()
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "rb") as reader:
        with os.fdopen(write_fd, "wb"), os.fdopen(os.dup(fd), "wb") as saved:
            os.dup2(write_fd, fd)
            try:
                stream.write(f"\u274c probe: {probe}\n")
                stream.flush()
            finally:
                os.dup2(saved.fileno(), fd)
        return reader.read()


def fail_stream(reason):
    # Bypass a broken stderr wrapper and never flush a buffered probe at shutdown.
    try:
        os.write(2, f"logcheck: {reason}\n".encode())
    finally:
        os._exit(1)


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
    try:
        stream = getattr(sys, name)
        write = getattr(stream, "write", None)
        if getattr(write, "__module__", None) != "sitecustomize" or getattr(write, "__name__", None) != "scrubbed":
            fail_stream(f"{name} wrapper missing")
        output = capture_probe(stream, probe)
    except BaseException:  # Even SystemExit from a wrapper could print the probe.
        fail_stream(f"{name} check failed")
    if probe.encode() in output or b"[redacted]" not in output:
        fail_stream(f"{name} not redacted")

print("logcheck: ok")
