#!/usr/bin/env python3
"""chg-2026-11-28-104 P5/P6: compare.py LIVE DRILL [ANCESTRY] [--diffs OUT].
Inputs are the HMAC-hashed inventories from chg-2026-11-28-104-inpod-inventory.sh
(no names). Without ANCESTRY and with --diffs, writes the differing refs as
"rh refh drill_sha|ABSENT live_sha|ABSENT" for the live ancestry check.
With ANCESTRY (output of -inpod-ancestry.sh): explained = ok (drill sha is an
ancestor of live: pushed after S) or new (ref created after S, commit time >= S);
everything else (no, newold, gone, missing) is unexplained -> exit 1.
Prints counts only (per hashed org)."""
import sys, collections
args = [a for a in sys.argv[1:] if not a.startswith("--")]
diffs_out = sys.argv[sys.argv.index("--diffs") + 1] if "--diffs" in sys.argv else None
if diffs_out: args.remove(diffs_out)
def load(p):
    refs, trees, org_of = {}, {}, {}
    for l in open(p):
        f = l.split()
        if not f: continue
        if f[0] == "REF": refs[(f[2], f[3])] = f[4]; org_of[f[2]] = f[1]
        elif f[0] == "TREE": trees[f[2]] = (f[3], f[4]); org_of[f[2]] = f[1]
    return refs, trees, org_of
lr, lt, lo = load(args[0]); dr, dt, do = load(args[1])
org = {**do, **lo}
diff = sorted(k for k in set(lr) | set(dr) if lr.get(k) != dr.get(k))
if diffs_out:
    with open(diffs_out, "w") as fh:
        for rh, refh in diff: fh.write(f"{rh} {refh} {dr.get((rh, refh), 'ABSENT')} {lr.get((rh, refh), 'ABSENT')}\n")
anc = {}
if len(args) > 2:
    for l in open(args[2]):
        f = l.split()
        if len(f) == 3: anc[(f[0], f[1])] = f[2]
cls = collections.Counter(); unexpl = collections.Counter()
for k in diff:
    c = anc.get(k, "unchecked"); cls[c] += 1
    if c not in ("ok", "new"): unexpl[org[k[0]]] += 1
tree_eq = tree_expl = 0; tree_un = collections.Counter(); per_org = collections.Counter()
for rh, (headh, t) in lt.items():
    per_org[org[rh]] += 1
    if rh in dt and dt[rh][1] == t: tree_eq += 1
    elif rh in dt and anc.get((rh, headh)) == "ok": tree_expl += 1
    else: tree_un[org[rh]] += 1
repo_set_equal = set(lt) == set(dt)
print(f"P5 refs live={len(lr)} drill={len(dr)} equal={len(set(lr)&set(dr))-len([k for k in diff if k in lr and k in dr])} differing={len(diff)} classes={dict(cls)}")
print(f"P6 repos live={len(lt)} drill={len(dt)} repo_set_equal={repo_set_equal} head_tree_equal={tree_eq} explained={tree_expl} unexplained={sum(tree_un.values())}")
for i, o in enumerate(sorted(per_org)):
    print(f"P6 org#{i+1} repos={per_org[o]} ref_unexplained={unexpl[o]} tree_unexplained={tree_un[o]}")
ok = repo_set_equal and not unexpl and not tree_un and (not diff or len(args) > 2)
print("P5P6", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
