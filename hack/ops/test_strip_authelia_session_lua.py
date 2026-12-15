#!/usr/bin/env python3
"""Offline tests for strip-authelia-session.lua (chg-2026-12-15-012, inc-2026-12-15-038 A3).

    uv run --no-project --with lupa==2.5 --with pyyaml==6.0.2 python -I hack/ops/test_strip_authelia_session_lua.py

Runs the exact script under LuaJIT 2.1 (the Envoy Lua runtime) or, where lupa ships no LuaJIT, Lua 5.1 via lupa, with a mock of Envoy's header map
(getNumValues, getAtIndex 0-based, remove, add). Only authelia_session goes; every other cookie stays.
"""
import sys
import time
import unittest

import yaml
from pathlib import Path

try:
    from lupa.luajit21 import LuaRuntime      # the Envoy runtime, where the wheel ships it
except ImportError:  # pragma: no cover
    from lupa.lua51 import LuaRuntime         # LuaJIT implements Lua 5.1: same language level

ROOT = Path(__file__).resolve().parents[2]
SOURCES = [ROOT / "kubernetes/main/apps/network/envoy-gateway/selftest/app/policies.yaml",
           ROOT / "kubernetes/main/apps/network/envoy-gateway/gateway/strip-authelia-session-policy.yaml"]


def strip_scripts():
    """Every inline Lua in the repo's EnvoyExtensionPolicies that mentions authelia_session (canary and gateway)."""
    out = []
    for f in SOURCES:
        if not f.exists():
            continue
        for doc in yaml.safe_load_all(f.read_text()):
            if doc and doc.get("kind") == "EnvoyExtensionPolicy":
                for l in doc["spec"].get("lua") or []:
                    if "authelia_session" in (l.get("inline") or ""):
                        out.append(l["inline"])
    return out


SCRIPTS = strip_scripts()
SCRIPT = SCRIPTS[0]

MOCK = r"""
function make_handle(values)
  local h = {vals = values}
  local hm = {}
  function hm:getNumValues(k) if k ~= "cookie" then return 0 end return #h.vals end
  function hm:getAtIndex(k, i) return h.vals[i + 1] end
  function hm:remove(k) if k == "cookie" then h.vals = {} end end
  function hm:add(k, v) if k == "cookie" then h.vals[#h.vals + 1] = v end end
  local handle = {}
  function handle:headers() return hm end
  return handle, h
end
"""


def run(values):
    lua = LuaRuntime(unpack_returned_tuples=True)
    lua.execute(SCRIPT)
    lua.execute(MOCK)
    tbl = lua.table_from({i + 1: v for i, v in enumerate(values)})
    handle, state = lua.globals().make_handle(tbl)
    lua.globals().envoy_on_request(handle)
    return [state.vals[i] for i in range(1, len(state.vals) + 1)]


class T(unittest.TestCase):
    def test_one_script_everywhere(self):
        self.assertGreaterEqual(len(SCRIPTS), 1)
        self.assertEqual(len(set(SCRIPTS)), 1, "canary and gateway copies of the strip script differ")

    def test_only_authelia(self):
        self.assertEqual(run(["authelia_session=SECRET"]), [])

    def test_keeps_others(self):
        self.assertEqual(run(["a=1; authelia_session=SECRET; b=2"]), ["a=1; b=2"])

    def test_no_authelia_untouched(self):
        self.assertEqual(run(["a=1;b=2"]), ["a=1;b=2"])

    def test_no_cookie(self):
        self.assertEqual(run([]), [])

    def test_multiple_headers_http2(self):
        self.assertEqual(run(["a=1", "authelia_session=S", "b=2; c=3"]), ["a=1; b=2; c=3"])

    def test_spaces_and_trailing(self):
        self.assertEqual(run(["  authelia_session = S ;  x=y ;"]), ["x=y"])

    def test_similar_names_kept(self):
        self.assertEqual(run(["authelia_session2=a; my_authelia_session=b; authelia_session=S"]),
                         ["authelia_session2=a; my_authelia_session=b"])

    def test_value_without_equals(self):
        self.assertEqual(run(["flag; authelia_session=S"]), ["flag"])

    def test_twice(self):
        self.assertEqual(run(["authelia_session=1; k=v; authelia_session=2"]), ["k=v"])

    def test_whitespace_only_parts(self):
        self.assertEqual(run([" ;  ; authelia_session=S;   "]), [])

    def test_no_quadratic_trim(self):
        # Argus review: both backtracking trims are quadratic on long whitespace runs (7-8 s on 60 KB, measured).
        # Every payload here must stay under 50 ms.
        sp, tab = " " * 61440, "\t" * 61440
        for payload in [sp, sp + "x", "a=" + sp + "b", sp + "authelia_session=S", "authelia_session" + sp + "=S",
                        tab, "x" + sp, "=" + sp, (" ;" * 30720), ("a" + sp[:100]) * 600]:
            t = time.perf_counter()
            run([payload])
            self.assertLess(time.perf_counter() - t, 0.05, "60 KB of spaces took >= 50 ms")

    def test_secret_never_left(self):
        out = run(["x=1; authelia_session=TOPSECRET; y=2", "authelia_session=TOPSECRET"])
        self.assertFalse(any("TOPSECRET" in v for v in out))


if __name__ == "__main__":
    unittest.main()
