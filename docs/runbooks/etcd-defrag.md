# Runbook: etcd defragmentation (by hand)

Card tsk-2026-12-20-967 (vault). Alert: `etcdDatabaseHighFragmentationRatio` (in use below 50 percent of the file and
more than 100 MiB in use). It fires in short episodes (16 in the 14 days to 2026-12-22); those need no action. Defrag
when the alert is still active after a day.

## Why by hand

Measured 2026-12-22 (Prometheus, 14 days of history): quota 2147 MB, database 146 MB after a defrag, highest 288 MB
(13 percent of quota), in use about 100 MB, highest 212 MB. Fragmentation costs no availability at these sizes, and the
rules `etcdDatabaseQuotaLowSpace` and `etcdExcessiveDatabaseGrowth` warn long before space matters. A scheduled job
would need a Talos role in the cluster that can also reboot and shut down nodes; that is not worth it. Reconsider when
the alert is back within a week after a defrag.

## Procedure

On the Mini, by day, from the repo root with mise. Not during an upgrade or while a node is down. No rush: the alert
may wait for the next day.

1. Check and get the order (read only). Stop if it says NOT OK.

   ```bash
   hack/etcd-defrag/check.sh
   ```

2. Snapshot from a follower; only the encrypted file stays:

   ```bash
   ( set -e; umask 077; D=$(mktemp -d); trap 'rm -rf "${D:?}"' EXIT; trap 'exit 130' INT TERM HUP
     talosctl -n <follower> etcd snapshot "$D/etcd.db"
     etcdutl snapshot status "$D/etcd.db" -w table
     age -r "$(grep -m1 '^age1' ../config/talos-backups/RECIPIENT.age-pub)" \
       -o ../config/talos-backups/etcd-pre-defrag-$(date -u +%Y%m%dT%H%M%SZ).db.age "$D/etcd.db" )
   ```

3. One member at a time. Run `check.sh` again right before every defrag and take the first member of its order that is
   not done yet (the leader may have moved; the leader goes last):

   ```bash
   talosctl -n <ip> etcd defrag
   sleep 20 && hack/etcd-defrag/check.sh
   ```

   NOT OK after a defrag: stop, run it again after a minute, and do not touch a second member until it is OK.

4. Change line (`./ops/ops change new etcd medium ...`) with sizes before and after.
