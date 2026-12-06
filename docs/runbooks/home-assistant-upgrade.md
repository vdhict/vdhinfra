# Runbook: Home Assistant upgrade (minor or patch)

Source: inc-2026-11-22-001 (chg-2026-11-22-001). HA was down for about 13 minutes after an image-only rollback,
and the wait loop did not notice because it watched pod Ready.

## Before

1. Snapshot: a VolumeSnapshot of the HA config PVC, plus copies of `.storage/core.config_entries`,
   `core.entity_registry` and `core.device_registry` on the PVC.
2. Record the `version` field of **every** file in `/config/.storage/`, not just the three above:
   `for f in /config/.storage/*; do python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(sys.argv[1], d.get("version"), d.get("minor_version"))' "$f"; done`
3. Check HACS components against the target release notes. Update them **before** the HA bump wherever a fixed
   version exists. The upgrade must not depend on a HACS install that can still be blocked afterwards.

## Roll out

- Bump the tag and digest in `kubernetes/main/apps/home-automation/home-assistant/app/helmrelease.yaml` on main.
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
