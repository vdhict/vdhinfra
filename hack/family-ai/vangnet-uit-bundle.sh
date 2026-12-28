#!/usr/bin/env bash
# Safety net off in one profile's SOPS config bundle (tsk-2026-12-20-509, AGR-044 changed 2026-12-21: "vangnet mag uit").
#   hack/family-ai/vangnet-uit-bundle.sh <1|2|3|4|test|test-kind>
#
# Reads the LIVE bundle from Git (sops -d) and changes only what carries the safety net, then runs build-bundle.sh so every
# guard there stays (change guard names exactly the files below, allow-list, SHA256SUMS):
#   plugin `gezin` (children's profiles 2, 3, test-kind): the answer filter with the forbidden sentences, the threat and
#       extortion signal to gezinsdienst (and so the parent alert), the behaviour log. Removed from config.yaml
#       plugins.enabled AND platform_toolsets (a toolset nobody provides is a warning at best); plugin files stay.
#   plugin `webeerlijk` (profiles 1, 4, test): ONLY its answer filter (transform_llm_output, since v0.23 hold_stream) is off:
#       instellingen.json gets "filter": false and register() skips that one hook. The web mechanics stay (search decided in
#       code before the answer, the query gate that keeps names out of a search engine).
# Reversible: `git revert` of the commit this makes (or the phase merge), nothing else is touched. Prints counts only.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
N="${1:-}"
case "$N" in 1|2|3|4|test|test-kind) ;; *) die "usage: $0 <1|2|3|4|test|test-kind>";; esac
case "$N" in 2|3|test-kind) GEZIN=1;; *) GEZIN=0;; esac
case "$N" in 1|4|test) WEB=1;; *) WEB=0;; esac
ROOT="$(git rev-parse --show-toplevel)"
LIVE="$ROOT/kubernetes/main/apps/family-ai/hermes/profiel-$N/bundle.sops.yaml"; [ -f "$LIVE" ] || die "no live bundle for profiel-$N"
umask 077
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/deliv/profiel-$N" "$TMP/live"
sops -d --output-type json "$LIVE" | python3 -I -c '
import sys, json, base64, io, tarfile
t = tarfile.open(fileobj=io.BytesIO(base64.b64decode(json.load(sys.stdin)["data"]["bundle.tar.gz"])))
t.extractall(sys.argv[1], filter="data")' "$TMP/live" || die "cannot read the live bundle"
cp -R "$TMP/live/." "$TMP/deliv/profiel-$N/"; rm -f "$TMP/deliv/profiel-$N/SHA256SUMS"
D="$TMP/deliv/profiel-$N"
python3 -I - "$D" "$GEZIN" "$WEB" "$ROOT/hack/family-ai/check_pins.py" "$TMP/repinned" <<'PY'
import importlib.util, json, os, re, sys
from pathlib import Path
sys.dont_write_bytecode = True   # the register test imports the plugin: no __pycache__ into the delivery
d, gezin, web = sys.argv[1], sys.argv[2] == "1", sys.argv[3] == "1"
spec = importlib.util.spec_from_file_location("check_pins", sys.argv[4])
check_pins = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_pins)
keys = check_pins.fitting(d)
# --- config.yaml: gezin out of plugins.enabled and platform_toolsets
p = os.path.join(d, "config.yaml")
lines = open(p, encoding="utf-8").read().split("\n")
if gezin:
    keep = [l for l in lines if l.strip() != '- "gezin"']
    gone = len(lines) - len(keep)
    if gone not in (0, 2):
        sys.exit("config.yaml: expected 2 gezin list lines (plugins.enabled, platform_toolsets) or 0 (already off), found %d" % gone)
    if gone:
        open(p, "w", encoding="utf-8").write("\n".join(keep))
        print("config.yaml: gezin removed from plugins.enabled and platform_toolsets (2 lines)")
    # SOUL.md: the references to the tools gezin provided (gedragslog, vergeet), nothing else (Larry, 2026-12-21)
    sp = os.path.join(d, "SOUL.md")
    soul = open(sp, encoding="utf-8").read()
    pats = [r"^6\. Gebruik in zo'n gesprek nooit de knop gedragslog\.\n",
            r"^Vraagt hij iets te vergeten, gebruik dan de knop vergeet [^\n]*\n[^\n]*\n",
            r"^Weekoverzicht \(gedragslog\).*?noteer dan niets\.\n"]
    found = [len(re.findall(q, soul, re.M | re.S)) for q in pats]
    if found == [1, 1, 1]:
        for q in pats:
            soul = re.sub(q, "", soul, count=1, flags=re.M | re.S)
        open(sp, "w", encoding="utf-8").write(soul)
        print("SOUL.md: 3 passages about gedragslog and the forget tool removed")
    elif found != [0, 0, 0]:
        sys.exit("SOUL.md: passages found %s, expected 1 each or 0 (already removed)" % found)
    if re.search(r"gedragslog|knop vergeet|veiligheidssignaal|hulp_tonen", soul):
        sys.exit("SOUL.md still names a gezin tool")
    cloud = Path(d) / check_pins.CLOUD / "cloud-SOUL.md"
    if cloud.is_file() and re.search(r"gedragslog|knop\s+vergeet", cloud.read_text(encoding="utf-8"), re.I):
        sys.exit("cloud-SOUL.md still names a gezin tool (gedragslog or knop vergeet)")
else:
    if any(l.strip() == '- "gezin"' for l in lines):
        sys.exit("config.yaml: unexpected gezin entry in a profile that should not have it")
# --- webeerlijk: only the answer filter
if web:
    if '    - "webeerlijk"' not in lines:
        sys.exit("webeerlijk is not in plugins.enabled of this profile")
    f = os.path.join(d, "plugins", "webeerlijk", "__init__.py")
    src = open(f, encoding="utf-8").read()
    pat = re.compile(r'^(    )ctx\.register_hook\("transform_llm_output", (b\.filter[^\n]*)\)$', re.M)
    if len(pat.findall(src)) != 1:
        sys.exit("webeerlijk: transform_llm_output registration not found exactly once")
    new = pat.sub(lambda m: ('    # tsk-2026-12-20-509 (AGR-044, 2026-12-21): "filter": false in instellingen.json = no answer filter\n'
                             '    if _instellingen().get("filter") is not False:\n'
                             '        ctx.register_hook("transform_llm_output", %s)' % m.group(2)), src)
    open(f, "w", encoding="utf-8").write(new)
    ip = os.path.join(d, "plugins", "webeerlijk", "instellingen.json")
    s = json.load(open(ip, encoding="utf-8")); s["filter"] = False
    open(ip, "w", encoding="utf-8").write(json.dumps(s, ensure_ascii=False))
    print("webeerlijk: answer filter switched off (register skips transform_llm_output)")
    # behaviour test of the patched register(): hooks with the switch off / on / absent
    def hooks(settings):
        spec = importlib.util.spec_from_file_location("webeerlijk_t", f)
        m = importlib.util.module_from_spec(spec); sys.modules["webeerlijk_t"] = m; spec.loader.exec_module(m)
        m._instellingen = lambda: settings
        got = []
        class C:
            def register_hook(self, name, fn, **kw): got.append(name)
            def register_middleware(self, name, fn, **kw): got.append('mw:' + name)
        m.register(C()); return got
    off, on, absent = hooks({"filter": False}), hooks({"filter": True}), hooks({})
    assert "transform_llm_output" not in off and "pre_llm_call" in off and "pre_tool_call" in off and "mw:llm_execution" in off, off
    assert "transform_llm_output" in on and "transform_llm_output" in absent, (on, absent)
    print("webeerlijk register test: off=%s on=%d absent=%d hooks" % (",".join(off), len(on), len(absent)))
if check_pins.repin(d, keys):
    Path(sys.argv[5]).touch()
PY
( cd "$TMP/deliv" && find . -type f | sed 's|^\./||' | LC_ALL=C sort | xargs shasum -a 256 > "$TMP/SHA256SUMS" ) && mv "$TMP/SHA256SUMS" "$TMP/deliv/SHA256SUMS"
allow="config.yaml SOUL.md"; [ "$WEB" = 1 ] && allow="$allow plugins/webeerlijk/__init__.py plugins/webeerlijk/instellingen.json"
[ -f "$TMP/repinned" ] && allow="$allow plugins/model-providers/family-cloud/settings.json"
ALLOW_BUNDLE_CHANGE="$allow" "$ROOT/hack/family-ai/build-bundle.sh" "$N" "$TMP/deliv"
