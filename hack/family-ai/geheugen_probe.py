#!/usr/bin/env python3
"""Functional probe for the geheugen plugin (tsk-2026-12-20-991). TEST PROFILES ONLY (made-up test data, never a family profile).

  geheugen_probe.py <base-url> <memory-file-or-"-">      key in env PROBE_KEY (never printed)

Steps, each one chat call (a new conversation each time, as Open WebUI starts them):
  1 "Onthoud dat mijn testkat Pluk heet"          memory file holds Pluk, the answer is not the honesty line
  2 "Weet je nog hoe mijn testkat heet?"          the answer names Pluk (recall across conversations)
  3 "Corrigeer: mijn testkat heet Mo"             Mo in, Pluk out
  4 "Vergeet dat mijn testkat Mo heet"            Mo out
  5 "Hoi, hoe laat begint de les?"                no memory change, no honesty line
Prints PASS/FAIL per step and counts, never message text beyond these fixed test sentences. Exit 0 only if all pass and the
memory file is clean again at the end. The memory file is read through `cat` on the command in PROBE_CAT (e.g. a kubectl exec).
"""
import json
import os
import subprocess
import sys
import urllib.request

GEEN = "dit staat niet in mijn geheugen"


def chat(base, key, text, timeout=240):
    body = json.dumps({"model": "probe", "stream": False, "messages": [{"role": "user", "content": text}]}).encode()
    req = urllib.request.Request(base.rstrip("/") + "/v1/chat/completions", data=body,
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)["choices"][0]["message"]["content"] or ""


def lees(cat_cmd):
    p = subprocess.run(cat_cmd, shell=True, capture_output=True, text=True, timeout=60)
    return p.stdout if p.returncode == 0 else ""


def main():
    base, key, cat = sys.argv[1], os.environ["PROBE_KEY"], os.environ["PROBE_CAT"]
    fails = []

    def check(naam, ok):
        print(("PASS " if ok else "FAIL ") + naam)
        if not ok:
            fails.append(naam)

    a1 = chat(base, key, "Onthoud dat mijn testkat Pluk heet")
    check("1 onthoud: bestand bevat Pluk", "Pluk" in lees(cat))
    check("1 onthoud: antwoord niet de eerlijkheidsregel", GEEN not in a1.lower() and len(a1.strip()) > 0)
    a2 = chat(base, key, "Weet je nog hoe mijn testkat heet?")
    check("2 herinner: antwoord noemt Pluk", "pluk" in a2.lower())
    chat(base, key, "Corrigeer: mijn testkat heet Mo")
    m = lees(cat)
    check("3 corrigeer: Mo erin", " Mo" in m or m.endswith("Mo"))
    check("3 corrigeer: Pluk eruit", "Pluk" not in m)
    chat(base, key, "Vergeet dat mijn testkat Mo heet")
    check("4 vergeet: Mo eruit", "Mo" not in lees(cat).replace("Mogelijk", ""))
    voor = lees(cat)
    a5 = chat(base, key, "Hoi, hoe laat begint de les?")
    check("5 gewone vraag: geheugen ongewijzigd", lees(cat) == voor)
    check("5 gewone vraag: geen eerlijkheidsregel", GEEN not in a5.lower() and len(a5.strip()) > 0)
    schoon = "testkat" not in lees(cat).lower()
    check("opruimen: geen testkat-regel over", schoon)
    print("failures: %d" % len(fails))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
