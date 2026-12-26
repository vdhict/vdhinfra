# tsk-2026-11-13-108: one-off, read-only rest of check 114 on profile 4 after Hermes 0.23.6: SOUL.md and the
# api_server toolsets against the profile bundle, and counts in the Hermes log files. No network.
# Output is counts and fixed words only, in the probe_run shape the family log filter lets through. Never a path,
# never a log line or file text, never an exception message.
import io, json, os, re, sys, tarfile

# lines dated this day or later come from after the 0.23.6 merge (26-12 00:06 local)
SINCE = "2026-12-26"
DATE = re.compile(r"^(\d{4}-\d\d-\d\d)[ T]")
# msg= followed by anything but an empty string or nothing
MSG_TEXT = re.compile(r"""\bmsg=(?!''|""|\s|$)""")
NEEDLES = (("conversation_turn", lambda s: "conversation turn" in s),
           ("cache_hit", lambda s: "cache hit" in s),
           ("msg_with_text", lambda s: MSG_TEXT.search(s) is not None),
           ("mobile", lambda s: "mobile_" in s),
           ("error", lambda s: re.search(r"\b(ERROR|CRITICAL)\b", s) is not None),
           ("warning", lambda s: re.search(r"\bWARNING\b", s) is not None))
# these must be zero after the change (Argus 23-12 point 8); error and warning are information
MUST_BE_ZERO = ("conversation_turn", "cache_hit", "msg_with_text", "mobile")


def say(name, klass, number=0):
    print(json.dumps({"probe_run": {"result": name, "class": klass}, "probe_exit": int(number)}), flush=True)


def read(path):
    with open(path, "rb") as handle:
        return handle.read()


def bundled(bundle):
    with tarfile.open(fileobj=io.BytesIO(read(os.path.join(bundle, "bundle.tar.gz"))), mode="r:gz") as tar:
        return {m.name[2:] if m.name.startswith("./") else m.name: tar.extractfile(m).read()
                for m in tar.getmembers() if m.isfile()}


def toolsets(raw):
    lines = raw.decode("utf-8", "replace").splitlines()
    at = next((i for i, line in enumerate(lines) if line.rstrip() == "  api_server:"), None)
    if at is None:
        return None
    items = []
    for line in lines[at + 1:]:
        if not line.startswith(("  - ", "    - ")):
            break
        items.append(line.strip()[2:].strip().strip("\"'"))
    return items or None


def compare(data, bundle):
    expected = bundled(bundle)
    same = read(os.path.join(data, "SOUL.md")) == expected.get("SOUL.md")
    say("soul_equals_bundle", "ok" if same else "red")
    live = toolsets(read(os.path.join(data, "config.yaml")))
    want = toolsets(expected.get("config.yaml", b""))
    equal = live is not None and live == want
    say("toolsets_equal_bundle", "ok" if equal else "red", len(live or ()))
    return same and equal


def logs(data):
    root = os.path.join(data, "logs")
    files = []
    for folder, _, names in os.walk(root, onerror=fail):
        files += [os.path.join(folder, n) for n in names if ".log" in n and not n.endswith((".gz", ".lock"))]
    say("log_files", "count" if files else "red", len(files))
    lines = {"old": 0, "new": 0}
    hits = {(part, name): 0 for part in lines for name, _ in NEEDLES}
    for path in files:
        part = "old"
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                dated = DATE.match(line)
                if dated:  # a line without a date belongs to the last dated one
                    part = "new" if dated.group(1) >= SINCE else "old"
                lines[part] += 1
                for name, hit in NEEDLES:
                    if hit(line.rstrip("\n")):
                        hits[part, name] += 1
    for part in ("old", "new"):
        say("lines_" + part, "count", lines[part])
        for name, _ in NEEDLES:
            bad = part == "new" and name in MUST_BE_ZERO and hits[part, name]
            say(name + "_" + part, "red" if bad else "count", hits[part, name])
    # no new lines would make every zero above empty proof
    return bool(lines["new"]) and not any(hits["new", name] for name in MUST_BE_ZERO)


def fail(error):
    raise error


def main(data, bundle):
    green = True
    for name, step in (("compare", lambda: compare(data, bundle)), ("logs", lambda: logs(data))):
        try:
            ok = step()
        except Exception as error:  # type name only, never the message
            say(name + "_error", type(error).__name__)
            ok = False
        green = green and ok
    say("measurement", "green" if green else "red", 0 if green else 1)
    return 0 if green else 1


if __name__ == "__main__":
    sys.exit(main(os.environ.get("DATA_DIR", "/opt/data"), os.environ.get("BUNDLE_DIR", "/bundle")))
