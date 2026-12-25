# tsk-2026-11-13-108: one-off, read-only measurement of profile 4 after the Hermes 0.23.6 merge (vdhinfra #604).
# Sees only plugins/, skills/ (names, never file contents), config.yaml and the profile bundle. No network.
# Output is counts and fixed words only, in the probe_run shape the family log filter lets through. Never a path,
# never file text, never an exception message.
import hashlib, io, json, os, sys, tarfile

FORBIDDEN = ("terminal", "file", "code", "code_execution")
OFFICE = "productivity/microsoft-office"


def say(name, klass, number=0):
    print(json.dumps({"probe_run": {"result": name, "class": klass}, "probe_exit": int(number)}), flush=True)


def read(path):
    with open(path, "rb") as handle:
        return handle.read()


def tree(root):
    """Relative file paths under root, without Python byte code."""
    found = set()
    for folder, dirs, files in os.walk(root, onerror=fail_walk):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        found |= {os.path.relpath(os.path.join(folder, f), root) for f in files if not f.endswith(".pyc")}
    return found


def fail_walk(error):
    raise error


def plugins(data, bundle):
    raw = read(os.path.join(bundle, "bundle.tar.gz"))
    want = read(os.path.join(bundle, "bundle.tar.gz.sha256")).split()[0].decode("ascii")
    good = hashlib.sha256(raw).hexdigest() == want
    say("bundle_sha_ok", "ok" if good else "red")
    expected = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
        for member in tar.getmembers():
            name = member.name[2:] if member.name.startswith("./") else member.name
            if member.isfile():
                expected[name] = tar.extractfile(member).read()
    want_files = {n[len("plugins/"):]: b for n, b in expected.items()
                  if n.startswith("plugins/") and "__pycache__" not in n and not n.endswith(".pyc")}
    root = os.path.join(data, "plugins")
    top = os.listdir(root)
    have = tree(root)
    mobile = [p for p in have | set(top) if any(part.startswith("mobile") for part in p.split("/"))]
    say("plugin_dirs", "count", sum(os.path.isdir(os.path.join(root, n)) for n in top if n != "__pycache__"))
    say("plugin_files_expected", "count" if want_files else "red", len(want_files))
    missing = set(want_files) - have
    changed = [n for n in set(want_files) & have if read(os.path.join(root, n)) != want_files[n]]
    for name, items in (("mobile_entries", mobile), ("plugin_files_missing", missing),
                        ("plugin_files_changed", changed), ("plugin_files_extra", have - set(want_files))):
        say(name, "red" if items else "ok", len(items))
    return good and bool(want_files) and not (mobile or missing or changed or have - set(want_files)), expected


def listing(lines, *headers):
    """Items of the YAML list under the nested header lines, or None when the headers are not there."""
    at = 0
    for header in headers:
        while at < len(lines) and lines[at].rstrip() != header:
            at += 1
        if at == len(lines):
            return None
        at += 1
    pad = " " * (len(headers[-1]) - len(headers[-1].lstrip()))
    items = []
    for line in lines[at:]:
        if not (line.startswith(pad + "- ") or line.startswith(pad + "  - ")):
            break
        items.append(line.strip()[2:].strip().strip("\"'"))
    return items


def config(data, expected):
    raw = read(os.path.join(data, "config.yaml"))
    # information only: Hermes may rewrite its own config.yaml after the seed
    say("config_equals_bundle", "yes" if raw == expected.get("config.yaml") else "no")
    lines = raw.decode("utf-8", "replace").splitlines()
    tools = None
    for index, line in enumerate(lines):
        if line.rstrip() == "  api_server:":
            tools = listing(lines[index:], "  api_server:")
            break
    if not tools:
        say("toolsets_found", "red")
        return False, lines
    bad = [t for t in tools if t in FORBIDDEN]
    say("toolsets_found", "ok", len(tools))
    say("toolsets_forbidden", "red" if bad else "ok", len(bad))
    return not bad, lines


def skills(data, library, lines):
    root = os.path.join(data, "skills")
    have = {p for p in tree(root) if os.path.basename(p) == "SKILL.md"}
    say("skills_on_volume", "count", len(have))
    if os.path.isdir(library):
        image = {p for p in tree(library) if os.path.basename(p) == "SKILL.md"}
        say("skills_in_image", "count", len(image))
        # information only: a skill the profile made itself is not an error
        say("skills_not_in_image", "count", len(have - image))
        say("image_skills_missing", "count", len(image - have))
    else:
        say("skills_in_image", "not_measured")
    present = os.path.isdir(os.path.join(root, OFFICE))
    disabled = any(line.strip()[2:].strip("\"'") == "microsoft-office"
                   for line in lines if line.strip().startswith("- "))
    say("office_skill", "absent" if not present else "disabled" if disabled else "red")
    return not present or disabled


def main(data, bundle, library):
    green = True
    expected, lines = {}, []
    for step in ("plugins", "config", "skills"):
        try:
            if step == "plugins":
                ok, expected = plugins(data, bundle)
            elif step == "config":
                ok, lines = config(data, expected)
            else:
                ok = skills(data, library, lines)
        except Exception as error:  # type name only, never the message
            say(step + "_error", type(error).__name__)
            ok = False
        green = green and ok
    say("measurement", "green" if green else "red", 0 if green else 1)
    return 0 if green else 1


if __name__ == "__main__":
    sys.exit(main(os.environ.get("DATA_DIR", "/opt/data"), os.environ.get("BUNDLE_DIR", "/bundle"),
                  os.environ.get("SKILL_LIBRARY", "/opt/hermes/skills")))
