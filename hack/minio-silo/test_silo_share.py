#!/usr/bin/env python3
"""silo_share.run against a fake NAS with made-up shares. No DSM, no login."""
import contextlib
import io
import json
import unittest

import silo_share as s


class Nas:
    def __init__(self):
        self.shares = {"minio": {"desc": "x"}, "other": {"desc": "y"}}
        self.rules = {"minio": [{"host": "192.0.2.1"}]}
        self.perms = {}
        self.writes = []
    j = staticmethod(json.dumps)
    data = staticmethod(lambda r: r.get("data"))
    list_shares = lambda self, *_: dict(self.shares)
    other_shares = lambda self, name: sorted(k for k in self.shares if k != name)
    nfs_load = lambda self, name: self.rules.get(name)
    same_rules = staticmethod(lambda a, b: a == b)
    list_snapshots = lambda self, _: []

    def call(self, api, _, method, *args):
        a = dict(x.split("=", 1) for x in args)
        kind = a.get("user_group_type")
        if method == "list":
            return {"data": {"items": self.perms.get(kind, [])}}
        self.writes.append((method, a.get("name") or a.get("share_name")))
        if method == "create":
            self.shares[a["name"]] = dict(json.loads(a["shareinfo"]), share_quota_used=0)
        elif method == "save":
            self.rules[a["share_name"]] = json.loads(a["rule"])
        elif method == "set":
            self.perms[kind] = json.loads(a["permissions"])
        elif method == "delete":
            del self.shares[json.loads(a["name"])[0]]
        return {"success": True}


def run(nas, mode):
    with contextlib.redirect_stdout(io.StringIO()):
        return s.run(nas, mode)


class Share(unittest.TestCase):
    def test_create_read_remove_touch_only_silo(self):
        nas = Nas()
        self.assertEqual([run(nas, m) for m in ("create", "read", "remove")], [0, 0, 0])
        self.assertEqual({w[1] for w in nas.writes if w[0] != "delete"}, {"silo"})
        self.assertEqual(sorted(nas.shares), ["minio", "other"])

    def test_refusals_write_nothing(self):
        nas = Nas()
        nas.shares["silo"] = {"desc": "someone else", "share_quota_used": 0}
        self.assertEqual([run(nas, "create"), run(nas, "remove")], [1, 1])
        nas.shares["silo"] = {"desc": s.DESC, "share_quota_used": 5}
        self.assertEqual(run(nas, "remove"), 1)
        nas.rules = {}
        self.assertEqual(run(nas, "create"), 1)
        self.assertEqual(nas.writes, [])


if __name__ == "__main__":
    unittest.main()
