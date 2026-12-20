#!/usr/bin/env bash
# HA twin export, step C1 bootstrap (run on the Mini, kubectl from mise).
# Creates (1) three scoped MinIO identities + the ha-twin-seed bucket (7-day expiry)
# and proves V3 (denials), (2) the ha-twin Secrets that only the export pod and
# the seed fetch pod read. Keys are generated here, held in a mode-600 temp file,
# never printed; the storage-namespace copy and the Job are deleted afterwards.
# Idempotent: with the ha-twin Secrets present the same keys are reused.
# Rollback: c1-bootstrap.sh remove (users, policies; bucket only if empty; the ha-twin
# Secrets and the CronJob too).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
MODE=${1:-apply}
case "$MODE" in apply|remove) ;; *) echo "usage: $0 apply|remove" >&2; exit 1;; esac
umask 077
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
JOBDIR="$HERE/c1"
mkdir -p "$TMP/render"
gen() { python3 -I -c 'import secrets,string;a=string.ascii_letters+string.digits;print("".join(secrets.choice(a) for _ in range(40)),end="")'; }
if kubectl -n ha-twin get secret ha-twin-export >/dev/null 2>&1; then
  for k in RO_SECRET_KEY W_SECRET_KEY; do kubectl -n ha-twin get secret ha-twin-export -o jsonpath="{.data.$k}" | base64 -d > "$TMP/$k"; done
  kubectl -n ha-twin get secret ha-twin-seed-reader -o jsonpath='{.data.R_SECRET_KEY}' | base64 -d > "$TMP/R_SECRET_KEY"
  echo "reusing existing keys"
else
  for k in RO_SECRET_KEY W_SECRET_KEY R_SECRET_KEY; do gen > "$TMP/$k"; done
fi
printf ha-twin-export-ro > "$TMP/RO_ACCESS_KEY"; printf ha-twin-seed-w > "$TMP/W_ACCESS_KEY"; printf ha-twin-seed-r > "$TMP/R_ACCESS_KEY"
args=(); for k in RO_ACCESS_KEY RO_SECRET_KEY W_ACCESS_KEY W_SECRET_KEY R_ACCESS_KEY R_SECRET_KEY; do args+=(--from-file="$k=$TMP/$k"); done
# the storage-namespace copy for the Job (deleted below)
kubectl -n storage delete job minio-iam-ha-twin --ignore-not-found >/dev/null
kubectl -n storage delete secret minio-iam-ha-twin --ignore-not-found >/dev/null
kubectl -n storage create secret generic minio-iam-ha-twin "${args[@]}" >/dev/null
cleanup() { kubectl -n storage delete job minio-iam-ha-twin secret/minio-iam-ha-twin --ignore-not-found >/dev/null 2>&1 || true; kubectl -n storage delete cm minio-iam-ha-twin-scripts --ignore-not-found >/dev/null 2>&1 || true; rm -rf "$TMP"; }
trap cleanup EXIT
kubectl kustomize --load-restrictor LoadRestrictionsNone "$JOBDIR" > "$TMP/render/all.yaml"
if [ "$MODE" = remove ]; then
  sed -i.bak -e 's#"/iam/iam-apply.sh", "apply"#"/iam/iam-apply.sh", "remove"#' -e 's#"/iam/verify.sh"#"/bin/true"#' -e 's#"/iam/ilm.sh"#"/bin/true"#' "$TMP/render/all.yaml"
fi
kubectl apply --dry-run=server -f "$TMP/render/all.yaml" >/dev/null
kubectl apply -f "$TMP/render/all.yaml" >/dev/null
for i in $(seq 1 120); do
  s=$(kubectl -n storage get job minio-iam-ha-twin -o jsonpath='{.status.succeeded}/{.status.failed}' 2>/dev/null || true)
  case "$s" in 1/*) break;; */1) break;; esac; sleep 5
done
echo "=== job logs (redacted by the scripts, keys never printed) ==="
for c in iam-apply ilm verify; do echo "--- $c"; kubectl -n storage logs job/minio-iam-ha-twin -c $c 2>&1 | tail -40; done
case "$s" in 1/*) echo "JOB: succeeded";; *) echo "JOB: FAILED ($s)"; exit 1;; esac
if [ "$MODE" = remove ]; then
  kubectl -n ha-twin delete cronjob ha-twin-export --ignore-not-found
  kubectl -n ha-twin delete secret ha-twin-export ha-twin-seed-reader --ignore-not-found
  echo "REMOVE: done"; exit 0
fi
# the ha-twin Secrets: per-container env in the pod, so each container sees only its own keys
RP=$(kubectl -n home-automation get secret home-assistant-volsync-secret -o jsonpath='{.data.RESTIC_PASSWORD}' | base64 -d)
printf '%s' "$RP" > "$TMP/RESTIC_PASSWORD"; unset RP
kubectl -n ha-twin create secret generic ha-twin-export --dry-run=client -o yaml \
  --from-file=RO_ACCESS_KEY="$TMP/RO_ACCESS_KEY" --from-file=RO_SECRET_KEY="$TMP/RO_SECRET_KEY" \
  --from-file=W_ACCESS_KEY="$TMP/W_ACCESS_KEY" --from-file=W_SECRET_KEY="$TMP/W_SECRET_KEY" \
  --from-file=RESTIC_PASSWORD="$TMP/RESTIC_PASSWORD" | kubectl apply -f - >/dev/null
kubectl -n ha-twin create secret generic ha-twin-seed-reader --dry-run=client -o yaml \
  --from-file=R_ACCESS_KEY="$TMP/R_ACCESS_KEY" --from-file=R_SECRET_KEY="$TMP/R_SECRET_KEY" | kubectl apply -f - >/dev/null
echo "secrets in ha-twin: ha-twin-export (5 keys), ha-twin-seed-reader (2 keys)"
