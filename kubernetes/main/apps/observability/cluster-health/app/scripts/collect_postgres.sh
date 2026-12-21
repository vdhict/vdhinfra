#!/bin/sh
# Collect CNPG cluster status across all namespaces.
set -u

CLUSTERS=$(kubectl get clusters.postgresql.cnpg.io -A -o json 2>/dev/null || echo '{"items":[]}')

# With the barman-cloud plugin the backup times live on the ObjectStore, the Cluster status freezes (tsk-2026-12-21-960).
STORES=$(kubectl get objectstores.barmancloud.cnpg.io -A -o json 2>/dev/null || echo '{"items":[]}')

python3 - "$CLUSTERS" "$STORES" <<'PY'
import json, sys
data = json.loads(sys.argv[1] or '{"items":[]}')
out = {"clusters": []}
stores = {(s["metadata"]["namespace"], s["metadata"]["name"]): s.get("status", {}).get("serverRecoveryWindow", {})
          for s in json.loads(sys.argv[2] or '{"items":[]}').get("items", [])}
def window(it):
    """Recovery window from the ObjectStore, or None for a cluster that does not use the plugin."""
    for p in it.get("spec", {}).get("plugins") or []:
        if p.get("name") == "barman-cloud.cloudnative-pg.io":
            a = p.get("parameters", {})
            key = (it["metadata"]["namespace"], a.get("barmanObjectName"))
            return stores.get(key, {}).get(a.get("serverName") or it["metadata"]["name"], {})
    return None
for it in data.get("items", []):
    md = it["metadata"]
    st = it.get("status", {})
    cond = next((c for c in st.get("conditions", []) if c.get("type") == "Ready"), {})
    out["clusters"].append({
        "namespace": md["namespace"],
        "name": md["name"],
        "phase": st.get("phase"),
        "ready": cond.get("status") == "True",
        "instances": it.get("spec", {}).get("instances"),
        "ready_instances": st.get("readyInstances"),
        "current_primary": st.get("currentPrimary"),
        "first_recoverability_point": st.get("firstRecoverabilityPoint") if window(it) is None
        else window(it).get("firstRecoverabilityPoint"),
        "last_archived_wal": st.get("lastArchivedWAL"),
        "last_archived_wal_time": st.get("lastArchivedWALTime"),
        "last_failed_archive_time": st.get("lastFailedArchiveTime"),
        "instances_status": st.get("instancesStatus"),
    })
out["total"] = len(out["clusters"])
out["ready"] = sum(1 for c in out["clusters"] if c["ready"])
json.dump(out, sys.stdout, indent=2, default=str)
PY
