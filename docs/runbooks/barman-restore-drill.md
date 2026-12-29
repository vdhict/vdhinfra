# Barman restore drill

Run one drill at a time. Choose `database/postgres16`, `devtools/forge-pg` or
`photos/immich-pg` as `<ns>/<source>`. The drill reads the existing archive
and restores to a separate instance. It has no WAL archiver or backup schedule.

1. In a PR, add `  - ./<source>-restore-drill/install.yaml` under `resources`
   in `kubernetes/main/apps/<ns>/kustomization.yaml`. Merge and let Flux reconcile.
2. Flux does not wait for recovery. Check the cluster and pod directly.

   ```sh
   kubectl -n <ns> get cluster <source>-drill
   kubectl -n <ns> get pods -l cnpg.io/cluster=<source>-drill
   ```

3. In Prometheus, compare sizes by database. Compare each
   drill size with one production instance. Do not sum replicas.

   ```promql
   cnpg_pg_database_size_bytes{job=~"<ns>/<source>(-drill)?"}
   ```

   PASS requires a healthy cluster, a Ready instance and similar sizes for
   every expected database in both jobs. Allow for recent production writes.
   Missing metrics cannot confirm a pass. A pass does not prove row-level
   integrity, zero data loss, application access or point-in-time recovery.
4. **Even on failure**, remove the line in a second PR and merge it.
   Flux prune deletes the drill cluster and CNPG removes its PVC.
   Check both are gone with `kubectl -n <ns> get cluster,pvc`.

Rerun unchanged after the MinIO to Silo swap. The endpoint name stays the same.
