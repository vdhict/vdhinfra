#!/bin/sh
# rollback pr-identity-sync tsk-2026-12-22-102: undoes what that run did (idempotent, run on the Mini)
set -e
python3 -I /Users/sheijden/.team-work/2026-12-22-pr283-exec.YlsX/vdhinfra/hack/ops/forge-push/forge-identities.py rollback-team 7 vdhict/docx-render
python3 -I /Users/sheijden/.team-work/2026-12-22-pr283-exec.YlsX/vdhinfra/hack/ops/forge-push/forge-identities.py rollback-rule 134 12
python3 -I /Users/sheijden/.team-work/2026-12-22-pr283-exec.YlsX/vdhinfra/hack/ops/forge-push/forge-identities.py rollback-token vdhict/docx-render
python3 -I /Users/sheijden/.team-work/2026-12-22-pr283-exec.YlsX/vdhinfra/hack/ops/forge-push/forge-identities.py rollback-team 7 vdhict/local-bench
python3 -I /Users/sheijden/.team-work/2026-12-22-pr283-exec.YlsX/vdhinfra/hack/ops/forge-push/forge-identities.py rollback-rule 171 12
python3 -I /Users/sheijden/.team-work/2026-12-22-pr283-exec.YlsX/vdhinfra/hack/ops/forge-push/forge-identities.py rollback-token vdhict/local-bench
python3 -I /Users/sheijden/.team-work/2026-12-22-pr283-exec.YlsX/vdhinfra/hack/ops/forge-push/forge-identities.py rollback-rule 133 12
python3 -I /Users/sheijden/.team-work/2026-12-22-pr283-exec.YlsX/vdhinfra/hack/ops/forge-push/forge-identities.py rollback-team 7 vdhict/passkey-point-dotnet
python3 -I /Users/sheijden/.team-work/2026-12-22-pr283-exec.YlsX/vdhinfra/hack/ops/forge-push/forge-identities.py rollback-rule 58 12
python3 -I /Users/sheijden/.team-work/2026-12-22-pr283-exec.YlsX/vdhinfra/hack/ops/forge-push/forge-identities.py rollback-token vdhict/passkey-point-dotnet
python3 -I /Users/sheijden/.team-work/2026-12-22-pr283-exec.YlsX/vdhinfra/hack/ops/forge-push/forge-identities.py rollback-rule 132 12
