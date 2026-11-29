#!/usr/bin/env python3
"""chg-2026-11-28-112: lldap groups + the two team test accounts (design ev 61 §1a, Argus C1/C8).

  groups   owui-profiel-test, owui-profiel-test-kind                (config, no identity)
  users    teamtest-v  in {gezin, owui-profiel-test}                 [owner YES: creates an identity]
           teamtest-k  in {gezin, owui-profiel-test-kind}            [owner YES: creates an identity]
           email <uid>@teamtest.invalid, display "Teamtest volwassen" / "Teamtest kind". NO password here: the
           in-cluster Job security/teamtest-lldap-setpw sets the generated one (Argus C7).
mode: dry | apply-groups | apply-users | verify | rollback
  rollback: both users deleted, both groups deleted (team data only; no family object is ever written).
env: LLDAP_URL (port-forward), LLDAP_ADMIN (uid or DN), LLDAP_ADMIN_PASS. Prints booleans and counts only.
"""
import os
import sys

import httpx

E = os.environ
MODE = sys.argv[1]
assert MODE in ("dry", "apply-groups", "apply-users", "verify", "rollback"), MODE
GROUPS = ("owui-profiel-test", "owui-profiel-test-kind")
USERS = {"teamtest-v": ("Teamtest volwassen", "owui-profiel-test"),
         "teamtest-k": ("Teamtest kind", "owui-profiel-test-kind")}
# Argus C1: never in any of these
NEVER = {"admins", "owui-profiel-1", "owui-profiel-2", "owui-profiel-3", "owui-profiel-4", "owui-keuken",
         "vikunja", "teamregie", "lldap_admin", "lldap_password_manager", "lldap_strict_readonly"}


def gql(tok, q, v=None):
    r = httpx.post(E["LLDAP_URL"] + "/api/graphql", json={"query": q, "variables": v or {}},
                   headers={"Authorization": "Bearer " + tok}, timeout=20)
    r.raise_for_status()
    d = r.json()
    if d.get("errors"):
        raise SystemExit("graphql error (%d), message withheld" % len(d["errors"]))
    return d["data"]


admin = E["LLDAP_ADMIN"].split(",")[0].split("=", 1)[-1]
r = httpx.post(E["LLDAP_URL"] + "/auth/simple/login", json={"username": admin, "password": E["LLDAP_ADMIN_PASS"]}, timeout=20)
if r.status_code != 200:
    raise SystemExit("lldap admin login http %d" % r.status_code)
tok = r.json()["token"]


def groups():
    return {g["displayName"]: g["id"] for g in gql(tok, "{ groups { id displayName } }")["groups"]}


def users():
    return {u["id"]: u for u in gql(tok, "{ users { id email groups { displayName } } }")["users"]}


g, u = groups(), users()
print("gezin group exists:", "gezin" in g, "| test groups exist:", {n: n in g for n in GROUPS},
      "| test users exist:", {n: n in u for n in USERS})
# the parents group of gezinsdienst (ouders_groep) is named in its SOPS config; checked by the run script, not here
if MODE == "apply-groups":
    for n in GROUPS:
        if n not in g:
            gql(tok, "mutation($n: String!) { createGroup(name: $n) { id } }", {"n": n})
if MODE == "apply-users":
    missing = [n for n in GROUPS + ("gezin",) if n not in g]
    assert not missing, f"groups missing: {missing}"
    for uid, (disp, own) in USERS.items():
        if uid not in u:
            gql(tok, "mutation($u: CreateUserInput!) { createUser(user: $u) { id } }",
                {"u": {"id": uid, "email": f"{uid}@teamtest.invalid", "displayName": disp}})
        have = {x["displayName"] for x in users()[uid]["groups"]}
        for want in ("gezin", own):
            if want not in have:
                gql(tok, "mutation($u: String!, $g: Int!) { addUserToGroup(userId: $u, groupId: $g) { ok } }",
                    {"u": uid, "g": g[want]})
if MODE == "rollback":
    for uid in USERS:
        if uid in users():
            gql(tok, "mutation($u: String!) { deleteUser(userId: $u) { ok } }", {"u": uid})
    for n in GROUPS:
        gid = groups().get(n)
        if gid is not None:
            gql(tok, "mutation($g: Int!) { deleteGroup(groupId: $g) { ok } }", {"g": gid})

# ---- readback (every mode)
g, u = groups(), users()
err = []
members = {n: 0 for n in GROUPS}
for x in u.values():
    for gr in x["groups"]:
        if gr["displayName"] in members:
            members[gr["displayName"]] += 1
print("test group member counts:", members)
for uid, (disp, own) in USERS.items():
    x = u.get(uid)
    if not x:
        if MODE in ("apply-users", "verify"):
            err.append(f"{uid} missing")
        continue
    have = sorted(gr["displayName"] for gr in x["groups"])
    print(uid, "groups == [gezin, own]:", have == sorted(["gezin", own]), "| in a NEVER group:", bool(set(have) & NEVER),
          "| email exact <uid>@teamtest.invalid:", x.get("email") == f"{uid}@teamtest.invalid")
    # chg-2026-11-28-114 (Argus answer 8): exact equality, never a suffix
    if have != sorted(["gezin", own]) or set(have) & NEVER or x.get("email") != f"{uid}@teamtest.invalid":
        err.append(f"{uid} shape")
# no OTHER account may be in a test group (the test group must never carry a family member)
for n in GROUPS:
    others = [i for i, x in u.items() if i not in USERS and any(gr["displayName"] == n for gr in x["groups"])]
    if others:
        err.append(f"{n} has {len(others)} non-test member(s)")
if MODE == "rollback":
    if any(n in u for n in USERS) or any(n in g for n in GROUPS):
        err.append("rollback incomplete")
print("VERIFY", "0 fouten" if not err else err)
sys.exit(1 if err else 0)
