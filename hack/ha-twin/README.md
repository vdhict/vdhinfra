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
| `c1-bootstrap.sh` | C1: three scoped MinIO users (export-ro, seed-w, seed-r), bucket ha-twin-seed (7-day expiry), V3 denial tests, the ha-twin Secrets; `remove` rolls back |
| `seed-fetch.sh` | fetch `latest.tar` (written nightly 03:30 by CronJob ha-twin-export) with the read-only seed key; then `seed-load.sh <tar>`, then `rm ~/.ha-twin/baseline.json; twin-check.sh` (a new seed has a new baseline) |
| `twin-apply.sh REL FILE` | step 6: put one config file on the twin, restart, run twin-check (retry 6x), on pass stamp ~/.ha-twin/pass/<sha>.json with the live base hash; reads live only (sha256sum) |
| `live-gate.sh REL FILE` | read-only gate: open only with a fresh (<24h) pass stamp and an unchanged live base hash; the live apply itself stays the normal snapshot/readback flow |
| `twin-check.py`, `twin-eval.py` | T2 to T6 in the pod, verdict on the Mini. T4a no automation unavailable, T4b nested bare `condition:` sweep (chg-2026-09-05-001 class), T4c referenced entities exist, T5 template entities and TemplateError lines, T6 scenarios from `scenarios/*.json` (trace paths). Lists are judged against the baseline (only NEW findings fail). T7 is reported SKIP (not implemented). Unit tests: `test_twin_check.py` |
| `v7-test.sh` | V7: reintroduce the nested-condition defect on the twin only (`v7/buggy.yaml`), prove T4b and T6 fail and the live gate stays CLOSED, prove the fixed form (`v7/fixed.yaml`) passes, restore the twin (`twin-cleanup.py` removes the registry leftover). Refuses 01:00-08:00 |
| `promote.sh` | step 7: twin to live. Gates: twin pin newer, twin RUNS it, soak (default 24h), twin-check PASS; then prints the `.storage` version differences and rewrites the ONE live image pin in git (`--commit` on a non-main branch). Never applies, pushes or writes to a cluster |
| reseed CronJob | `kubernetes/main/apps/ha-twin/reseed`: nightly 10:15, after the 09:30 export: fetch, scale down, load, scale up, record the seed age in ConfigMap `ha-twin-seed-state` (read by `gate-lib.sh` seed_fresh). The baseline is retaken on the clean twin by `twin-apply.sh` (`twin-check.sh --baseline-only`) |
| `pqc-hop-check.sh` | twin behind the post-quantum hop (`ha-twin-pqc-proxy`): same page, websocket 101, X-Forwarded-For accepted, no refusal in the log, with a direct control; `test_pqc_hop_manifests.py` guards the policy |
| `iso.py` | V1 isolation probe, run inside the pod; everything but the twin broker must be blocked |

Twin admin credentials: `~/.ha-twin/admin.env` on the Mini (mode 600), twin only. Reseed keeps the twin-owned
auth because the seed never contains `.storage/auth*`. Reach the UI: `kubectl -n ha-twin port-forward svc/ha-twin 8123`.

Flow for a change: apply on the twin, `twin-check.sh`, then live with the existing snapshot/readback flow.
Rollback of the whole twin: `git revert` of the ha-twin commits, Flux prunes.
