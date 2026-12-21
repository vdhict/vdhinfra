#!/usr/bin/env python3
"""Tests of privacy-guard.py with invented values (built at runtime so this file holds no literal address)."""
import importlib.util
import io
import os
import contextlib
import unittest

spec = importlib.util.spec_from_file_location("pg", os.path.join(os.path.dirname(__file__), "privacy-guard.py"))
pg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pg)

MAC = ":".join(["3c", "22", "fb", "12", "34", "56"])
PUB4 = ".".join(["93", "184", "216", "34"])
PRIV4 = ".".join(["192", "168", "1", "10"])
PUB6 = "2a02:" + "1234:5678::1"
DOC6 = "2001:" + "db8::1"


def diff(*lines, path="docs/x.md"):
    return f"+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n" + "".join("+" + l + "\n" for l in lines)


class T(unittest.TestCase):
    def kinds(self, *lines, **kw):
        return [k for _, _, k in pg.scan_diff(diff(*lines, **kw))]

    def test_each_kind_red(self):
        self.assertEqual(self.kinds(f"mac {MAC}"), ["mac"])
        self.assertEqual(self.kinds(f"dash {MAC.replace(':', '-')}"), ["mac"])
        self.assertEqual(self.kinds(f"ip {PUB4}"), ["ipv4"])
        self.assertEqual(self.kinds(f"prefix {PUB6}"), ["ipv6"])
        self.assertEqual(self.kinds("near the range name " + "2000:" + ":1"), ["ipv6"])

    def test_green_cases(self):
        green = [f"lan {PRIV4}", f"doc {DOC6}", "v" + PUB4, "version: " + PUB4, "image tag " + PUB4,
                 "dns 1.1.1.1", "dns6 2606:4700:4700::1111", "mcast 33:33:00:00:00:fb", "mcast 01:00:5e:00:00:fb",
                 "zero 00:00:00:00:00:00", "ff ff:ff:ff:ff:ff:ff", "ex 00:00:5e:00:53:01", "time 12:30:45", "oct 999.1.1.1", "range 2000::/3"]
        for g in green:
            self.assertEqual(self.kinds(g), [], g)

    def test_exception(self):
        self.assertEqual(self.kinds(f"{PUB4} # privacy-ok: public docs example"), [])
        self.assertEqual(self.kinds("# privacy-ok: public docs example", f"{PUB4}"), [])

    def test_exception_without_reason_red(self):
        self.assertEqual(self.kinds(f"{PUB4} # privacy-ok:"), ["privacy-ok-without-reason"])
        self.assertEqual(self.kinds(f"{PUB4} # privacy-ok:  "), ["privacy-ok-without-reason"])

    def test_only_added_lines_and_skips(self):
        text = f"+++ b/a.md\n@@ -1 +1 @@\n-{MAC}\n context {PUB4}\n"
        self.assertEqual(pg.scan_diff(text), [])
        # the ops log and evidence are scanned like everything else (tsk-2026-12-21-118: ops/ops redacts on write)
        self.assertEqual(self.kinds(MAC, path="ops/changes.jsonl"), ["mac"])
        self.assertEqual(self.kinds(MAC, path="ops/evidence/a.txt"), ["mac"])

    def test_value_never_printed(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            for path, n, k in pg.scan_diff(diff(f"{MAC} {PUB4} {PUB6}", path="docs/secret.md")):
                print(f"{path}:{n}: {k}")
        out = buf.getvalue()
        for v in (MAC, PUB4, PUB6):
            self.assertNotIn(v, out)
        self.assertIn("docs/secret.md:1: mac", out)


if __name__ == "__main__":
    unittest.main()
