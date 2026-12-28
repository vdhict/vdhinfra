# Runbook: Home Assistant upgrade (minor or patch)

Source: inc-2026-11-22-001 (chg-2026-11-22-001). HA was down for about 13 minutes after an image-only rollback,
and the wait loop did not notice because it watched pod Ready.

## Twin first (tsk-2026-12-19-109)

A new HA image is never bumped on live by Renovate. Renovate bumps the twin (`kubernetes/main/apps/ha-twin/ha-twin`,
2 days after the release). The twin must run it for the soak (24 h), `hack/ha-twin/twin-check.sh` must pass, and then
`hack/ha-twin/promote.sh --commit` (on a branch, never main) rewrites the live image pin to the exact twin
`tag@sha256`. It prints which `.storage` versions moved on the twin: that decides the rollback route below. The alert
`HaTwinAheadOfLive` fires when live lags the twin by more than 3 days. Then continue with the steps below.

## Before

1. Snapshot: a VolumeSnapshot of the HA config PVC, plus copies of `.storage/core.config_entries`,
   `core.entity_registry` and `core.device_registry` on the PVC.
2. Record the `version` field of **every** file in `/config/.storage/`, not just the three above:
   `for f in /config/.storage/*; do python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(sys.argv[1], d.get("version"), d.get("minor_version"))' "$f"; done`
3. Check HACS components against the target release notes. Update them **before** the HA bump wherever a fixed
   version exists. The upgrade must not depend on a HACS install that can still be blocked afterwards.
   The nightly job `automation.team_modules_bijwerken_in_de_nacht` (`hack/ha/team_modules.yaml`) already installs
   marketplace versions that are at least 2 days old, after the night backup: cards and themes first, one at a time,
   stopping at the first failure, with one restart when an integration changed. Before the bump read
   `sensor.team_modules` (`gestopt`, `laatste`, `terugrol`) and the pending `update.*` entities; install by hand only
   what the target release needs and the job has not done yet.
   - Hold a module back: add its update entity with the reason to `houden` in that file.
   - Way back: `update.install` with `version:` set to `van` in `terugrol`, or restore from the backup of that night.
   - After a failure: fix or hold the module; the block clears once that entity has no update pending, is held back, or offers a newer version.
   - Not covered: the twin does not try new module versions first (it has no internet), the job does not roll back by
     itself and it sends no message.

## Roll out

- **Tell the standby first** (tsk-2026-11-09-951): `hack/ha-twin/standby-maint.sh set 90 "HA upgrade <tag>"`, so the standby on the Mini does
  not take over during the rollout. After the readback below: `standby-maint.sh clear`. (`ha-cli.sh call homeassistant.restart` sets a
  20 minute flag by itself; a HelmRelease upgrade is also seen by the standby on its own, for at most 30 minutes.)
- Merge the promotion change (the tag and digest in `kubernetes/main/apps/home-automation/home-assistant/app/helmrelease.yaml`, written by `promote.sh`).
- **Wait loop on the HTTP response, never only on pod Ready.** The pod stays Ready while HA's http component is
  not loaded. The gate:

  ```bash
  curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $(cat ~/Code/homelab-migration/config/hasskey)" \
    http://172.16.2.237:8123/api/config   # must be 200
  # and the body's "state" must be RUNNING
  ```

  Give up after 10 minutes and roll back (see below).
- Readback: config entries not loaded (compare with step 2 of Before), check_config valid, auth errors in the log,
  the count of unavailable entities compared with before.

## Roll back

- After the new version has started once, **an image-only rollback is unsafe**: a newer minor can bump any `.storage`
  version (2026.11 moved `http` from v2 to v3), and the old version then refuses to load that component.
- Compare the `.storage` versions with step 2. If any version moved, the only route back is the VolumeSnapshot
  (scale to 0, restore the PVC, old image, scale up). Otherwise, roll forward: fix forward on the new version.
- Roll forward if the breakage is limited to HACS components that have a fixed version.
