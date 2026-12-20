import sys
sys.path.insert(0, "/Users/sheijden/.team-work/2026-12-20-forge-read/hack/ops/lib")
import forge_admin_token as fat
CHG = "chg-2026-12-20-035"
NAME = "docs-push-passkey-point-docs-" + CHG
with fat.temp_token(CHG + "-code101c", "write:admin,write:organization,write:repository", log=print) as adm:
    val = fat.mint("docs-bot", "write:repository", NAME)
    fat.restrict_to_repo(NAME, "docs-bot", "VDHICT", "passkey-point-docs")
    c, _ = fat.pod_api(adm, "PUT", "/repos/VDHICT/passkey-point-docs/actions/secrets/DOCS_PUSH_TOKEN", {"data": val}); print("set secret DOCS_PUSH_TOKEN ->", c)
    c1, _ = fat.pod_api(val, "GET", "/repos/VDHICT/passkey-point-docs"); c2, _ = fat.pod_api(val, "GET", "/repos/VDHICT/passkey-point"); c3, _ = fat.pod_api(val, "GET", "/repos/VDHICT/ortho-sync")
    val = None
    print("docs token: docs repo %s (200), passkey-point %s (want 404), ortho-sync %s (want 404)" % (c1, c2, c3))
    c, t = fat.pod_api(adm, "POST", "/repos/VDHICT/passkey-point-docs/actions/workflows/docs.yml/dispatches", {"ref": "main"}); print("dispatch ->", c)
