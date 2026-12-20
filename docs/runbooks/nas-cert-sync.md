# NAS certificate: cluster wildcard in DSM (tsk-2026-11-22-107)

DSM's own Let's Encrypt certificate (`cloudnas.vdh-ict.nl`) cannot renew (port forward off) and expires 2027-01-17.
Since 2026-12-20 DSM serves the cluster wildcard `*.bluejungle.net` (cert-manager, DNS-01) on all 9 certificate services,
as default certificate; the old certificate 2OmHQv stays in DSM as fallback until it expires.

- **Envoy to DSM:** `kubernetes/main/apps/network/synology-nas/app/backendtlspolicy.yaml` sends SNI `cloudnas.vdh-ict.nl`
  and accepts a served certificate with SAN `cloudnas.vdh-ict.nl` or `nas.bluejungle.net` (wildcard matches). Route and
  `hack/ops/chg-2026-10-21-001-dsm.sh` keep working with either certificate. Rollback: revert that file (single-name policy)
  and, in DSM, give the services back to the old certificate (`SYNO.Core.Certificate.Service` set, old_id and id swapped).
- **Renewal copy:** `hack/ops/nas-cert-sync.py`, LaunchAgent `com.sander.pka-nas-cert-sync` on the Mini, daily 06:10. When the cluster
  wildcard (renews from 2027-01-30) is newer than the DSM copy it imports it over the same DSM id (`dsm.sh certimport`, assignment
  stays), then re-logs in and reads back `valid_till`. Heartbeat `nas-cert-sync` (wires.conf, 26 h), alerts through pka-alert.
  Tests: `python3 -I hack/ops/test-nas-cert-sync.py`. Dry run: `nas-cert-sync.py --dry-run`.
- **Key on the NAS:** the wildcard private key now lives on the NAS (that is how DSM terminates TLS). Argus checked: the NAS already
  holds the family data behind the same trust boundary; the key is never printed, temp files are 0700 and removed.
- Rollback of the job: `launchctl bootout gui/$(id -u)/com.sander.pka-nas-cert-sync`; a stale copy would simply expire (alert at 14 d).
