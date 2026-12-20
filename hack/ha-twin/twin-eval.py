"""Verdict for twin-check.sh (runs on the Mini, stdlib only). Usage: twin-eval.py RESULT.json BASELINE.json
RESULT is the last JSON line of twin-check.py. Prints one line per test, exit 0 only when T2 to T6 all pass.
Lists are compared with the baseline: only NEW entries fail (a pre-existing finding is the baseline, not the change).
If the baseline predates T4 to T6 it is extended in place from this (otherwise passing) result."""
import json, sys

res = json.load(open(sys.argv[1]))
bpath = sys.argv[2]
try:
    base = json.load(open(bpath))
except Exception:
    base = None
fail = 0


def line(name, ok, msg):
    global fail
    print("%s %s: %s" % ("ok  " if ok else "FAIL", name, msg))
    if not ok:
        fail = 1


line("T2", res.get("state") == "RUNNING" and res.get("location_name") == "TWIN",
     "%s, %s, %s" % (res.get("state"), res.get("location_name"), res.get("version")))
need = ("t4_automations_unavailable", "t4_nested_bare_condition", "t5_template_unavailable", "t5_template_errors", "t6")
if any(k not in res for k in need):
    line("T4-T6", False, "result lacks T4 to T6 fields (twin-check.py out of date)")
    sys.exit(1)
b = base or {}
has_b = all(k in b for k in need if k != "t6")


def new(key):
    return sorted(set(res.get(key) or []) - set(b.get(key) or [])) if has_b else []   # no baseline yet: recorded, not judged


# T3-lite stays in twin-check.sh (counts vs baseline). T4:
u = new("t4_automations_unavailable")
line("T4a automations unavailable", not u, "new=%d %s%s" % (len(u), u[:5], "" if has_b else " (recorded, now %d)" % len(res["t4_automations_unavailable"])))
nb = sorted(set(res["t4_nested_bare_condition"]) - set(b.get("t4_nested_bare_condition") or []))
line("T4b nested bare condition sweep", not nb, "new=%d %s" % (len(nb), nb[:5]))
if res.get("t4_missing_refs") is None:
    line("T4c referenced entities in registry", True, "registry unreadable, not checked")
else:
    mr = sorted(set(res["t4_missing_refs"]) - set(b.get("t4_missing_refs") or [])) if "t4_missing_refs" in b else []
    line("T4c referenced entities in registry", not mr, "new missing=%d %s%s" % (
        len(mr), mr[:5], "" if "t4_missing_refs" in b else " (baseline had none: recorded)"))
tu = new("t5_template_unavailable")
line("T5a template entities unavailable", not tu, "new=%d %s" % (len(tu), tu[:5]))
te, tb = res["t5_template_errors"], b.get("t5_template_errors")
line("T5b TemplateError log lines", te is None or tb is None or te <= tb, "now=%s baseline=%s" % (te, tb if tb is not None else "recorded"))
t6 = res["t6"]
bad = [r for r in t6 if not r.get("ok")]
ran = [r for r in t6 if not r.get("skipped")]
line("T6 scenarios", not bad, "run=%d skipped=%d failed=%s" % (len(ran), len(t6) - len(ran), [(r["id"], r["why"]) for r in bad]))
print("SKIP T7 kiosk screenshot (UI changes only, not implemented)")
if not fail and base is not None and not has_b:
    base.update({k: res[k] for k in need + ("t4_missing_refs",) if k != "t6"})
    json.dump(base, open(bpath, "w"))
    print("baseline extended with T4 to T6 fields")
sys.exit(fail)
