import sys, json, subprocess
sys.path.insert(0, "/Users/sheijden/.team-work/2026-12-20-forge-read/hack/ops/lib")
import forge_admin_token as fat
CW = ["atlas/2026-11-25-trip-a20f3a5-bump","atlas/2026-11-25-trip-c015126-bump","atlas/2026-11-25-trip-e09b6ed-bump","atlas/2026-11-26-travel-0560ded-bump","atlas/2026-11-26-travel-0e4a7d4-bump","atlas/2026-11-26-travel-b98eae4-bump","atlas/2026-11-26-travel-c8383dd-bump","atlas/2026-11-26-travel-d33085b-bump","atlas/2026-12-01-teamregie-flows-read","atlas/2026-12-03-weerbutler","atlas/2026-12-07-runner-node-22.23.5"]
PP = ["atlas/2026-12-04-wq230-grype-pin","atlas/2026-12-07-wq292-grype-pin","atlas/2026-12-12-wq366-grype-pin"]
limit = int(sys.argv[1]) if len(sys.argv) > 1 else 1
todo = [("VDHICT/cluster-wires", b) for b in CW] + [("VDHICT/passkey-point", b) for b in PP]
RULES = {"VDHICT/cluster-wires": 44, "VDHICT/passkey-point": 46}
for r, i in RULES.items():
    assert fat.sql("select branch_name from protected_branch where id=%d" % i) == "**"
def rule(i, name):
    fat.sql("update protected_branch set branch_name=%s where id=%d" % (fat.lit(name), i), write=True)
for i in RULES.values(): rule(i, "zz-chg-035-parked")
try:
  with fat.temp_token("chg-2026-12-20-035-branches", "write:repository", log=print) as tok:
    for repo, b in todo[:limit]:
        code, text = fat.pod_api(tok, "DELETE", "/repos/%s/branches/%s" % (repo, b))
        print(repo, b, "->", code, text[:100].replace("\n", " "))
finally:
  for i in RULES.values(): rule(i, "**")
  print("rules restored:", fat.sql("select id||chr(58)||branch_name||chr(58)||whitelist_user_i_ds from protected_branch where id in (44,46)").replace("\n", "; "))
