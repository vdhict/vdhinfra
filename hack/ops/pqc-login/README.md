# pqc-login: scripts for the evening login bundle (tsk-2026-12-20-113, tsk-2026-12-12-102)

Run order, who runs what, the exact clicks and the rollback live on the vault card tsk-2026-12-20-113, section
"Avondstappen 2026-12-20". Team scripts are python or bash and default to a dry run (`--apply` does the work);
"Sander" scripts run in his own terminal because they handle secrets (no model sees the values).
Tests: `tests/mock_cf.py` fakes the Cloudflare API (`CF_API=http://127.0.0.1:PORT cf-rotate.py --no-cluster`),
`tests/fake-op` fakes `op` (`OP=tests/fake-op connect-new.sh`).
