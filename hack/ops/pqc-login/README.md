# pqc-login: scripts for the evening login bundle (tsk-2026-12-20-113, tsk-2026-12-12-102)

Run order, who runs what, the exact clicks and the rollback live on the vault card tsk-2026-12-20-113, section
"Avondstappen 2026-12-20". Team scripts are python or bash and default to a dry run (`--apply` does the work);
"Sander" scripts run in his own terminal because they handle secrets (no model sees the values).
Tests: `tests/mock_cf.py` fakes the Cloudflare API (`CF_API=http://127.0.0.1:PORT cf-rotate.py --no-cluster`),
`tests/fake-op` fakes `op` (`OP=tests/fake-op connect-new.sh`).

Lessons of 2026-12-20 (tsk-2026-12-20-113), built into the scripts:
- Every push goes through hack/ops/gh-app-push.sh (short-lived App token; the wrapper exits 0 and ends with
  "git exit N", pqclib.gh_push reads that line). There is no gh-app-refresh any more. Test: tests/test_ghpush.py.
- ntfy-rotate.py topics-swap: rank 9 was a dead key (the cluster sends nothing to ntfy.sh since 2026-10-13 and the
  Secret alertmanager-ntfy is mounted in no pod). The swap now finds the pods by label (live names are
  alertmanager-kube-prometheus-stack-N), and when none mounts the secret it warns and returns at once.
- connect-swap.py: an ExternalSecret with refreshInterval 0 ignores a force-sync annotation. The script gives those
  1m for the run and restores the value; a baseline-not-Ready ExternalSecret never counts, a new one only when it is
  still not Ready after 3 minutes.
- Cloudflare new UI: a token form sets a start date (not_before) easily. Leave it empty or today, else the token
  answers 403 until that date. API-made tokens (cf-rotate.py) carry none.
- home-infra-push.sh pushes and pulls through gh-app-push.sh too.
