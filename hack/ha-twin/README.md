# ha-twin tooling (card tsk-2026-12-19-109)

Operator-run phase of the Home Assistant digital twin (design `docs/design/ha-digital-twin.md` on branch
`design/ha-digital-twin`, inventory beside it). Runs on the Mini with `kubectl` from mise. No new credentials:
the export is a read-only `kubectl exec tar` of an explicit allowlist, sanitised before it leaves the Mini's
0700 temp dir, then loaded into the twin PVC. The automatic nightly export (CronJob, MinIO reader, CNPG role)
stays design step 3/4 and needs the credential decision (C1).

| Script | What |
|---|---|
| `seed-export.sh [OUT.tar]` | export allowlisted `/config` paths from live, run `sanitize.py` (fail closed), write the sanitised seed |
| `sanitize.py IN OUT` | allowlist `.storage`, dummy secrets, disable device/cloud config entries, privacy filter, fail-closed scans; `test_sanitize.py` has the canary tests |
| `seed-load.sh SEED.tar` | suspend the HelmRelease, scale the twin to 0, write the seed with a throw-away pod of the same image, scale to 1 |
| `twin-onboard.py` | one-time twin-owned admin (never a live user), run inside the pod |
| `twin-check.sh` | T1 check_config, T2 RUNNING + `location_name` TWIN, T3-lite unavailable count vs baseline |
| `iso.py` | V1 isolation probe, run inside the pod; everything but the twin broker must be blocked |

Twin admin credentials: `~/.ha-twin/admin.env` on the Mini (mode 600), twin only. Reseed keeps the twin-owned
auth because the seed never contains `.storage/auth*`. Reach the UI: `kubectl -n ha-twin port-forward svc/ha-twin 8123`.

Flow for a change: apply on the twin, `twin-check.sh`, then live with the existing snapshot/readback flow.
Rollback of the whole twin: `git revert` of the ha-twin commits, Flux prunes.
