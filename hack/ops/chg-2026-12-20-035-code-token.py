import sys, json
sys.path.insert(0, "/Users/sheijden/.team-work/2026-12-20-forge-read/hack/ops/lib")
import forge_admin_token as fat
CHG = "chg-2026-12-20-035"
NAME = "code-token-passkey-point-docs-" + CHG
print("old token rows left:", fat.delete_token("docs-bot", name=NAME))
with fat.temp_token(CHG + "-code101", "write:admin,write:organization,write:repository", log=print) as adm:
    c, _ = fat.pod_api(adm, "PATCH", "/repos/VDHICT/passkey-point-docs", {"has_actions": True}); print("has_actions true ->", c)
    val = fat.mint("docs-bot", "read:repository", NAME)
    fat.restrict_to_repo(NAME, "docs-bot", "VDHICT", "passkey-point")
    c, _ = fat.pod_api(adm, "PUT", "/repos/VDHICT/passkey-point-docs/actions/secrets/CODE_TOKEN", {"data": val}); print("set secret CODE_TOKEN ->", c)
    val = None
    print("secrets on repo 23:", fat.sql("select name from secret where repo_id=23").replace("\n", ","))
    c, t = fat.pod_api(adm, "POST", "/repos/VDHICT/passkey-point-docs/actions/workflows/docs.yml/dispatches", {"ref": "main"}); print("dispatch ->", c, t[:120].replace("\n"," "))
