#!/bin/sh
# Daily backup of ~/.claude to MinIO bucket s3://mac-mini-backups/ as ONE tarball per day
# (claude-YYYY-MM-DD.tar.gz). The in-cluster offsite mirror copies the bucket to Azure Blob at 04:30.
#
# v2 (2026-11-22, chg-2026-11-22-002, tsk-2026-11-20-103, route (b) team choice via Larry 053243):
# rclone is gone. macOS Local Network privacy denies the ad-hoc signed brew rclone under launchd
# ("no route to host"), while Apple's /usr/bin/curl reaches the LAN. All S3 calls now use
# /usr/bin/curl --aws-sigv4; XML listings are parsed by /usr/bin/python3. No Sander step needed.
#
# Auth: MinIO creds are read from the cluster's storage/minio-secret through the K8s API with curl and
# the kubeconfig client cert (unchanged from v1). Creds go to curl through a 0600 config file, never argv.
#
# Retention: 14 days, same as v1. Both formats age out: v1 date prefixes (YYYY-MM-DD/...) and v2 tarballs.
# Stamps: ~/.local/state/claude-backup/last-success | last-failure (watched by the claude-backup wire).
# Run from launchd at 03:00 local. Manual run: ~/bin/claude-backup
set -eu

log() { echo "[claude-backup $(date +%H:%M:%S)] $*"; }

CURL=/usr/bin/curl
PY=/usr/bin/python3
DATE=$(date +%Y-%m-%d)
BUCKET="mac-mini-backups"
KEY="claude-$DATE.tar.gz"
MINIO_ENDPOINT="http://172.16.2.245:9000"
KUBECONFIG_FILE="${KUBECONFIG:-$HOME/.kube/config}"
KUBECTL="$(/opt/homebrew/bin/mise -C "$HOME/Code/homelab-migration/vdhinfra" which kubectl 2>/dev/null)"
[ -x "$KUBECTL" ] || KUBECTL="/Users/sheijden/.local/share/mise/installs/aqua-kubernetes-kubernetes-kubectl/latest/kubectl"
API_SERVER="https://172.16.2.84:6443"
STATE_DIR="$HOME/.local/state/claude-backup"
mkdir -p "$STATE_DIR"

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
chmod 700 "$WORK"

fail() {
  printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" > "$STATE_DIR/last-failure"
  log "FAILED: $1"
  exit 1
}

log "starting backup of $HOME/.claude -> s3://$BUCKET/$KEY"

# --- MinIO creds from the cluster (curl + client cert) ---
"$KUBECTL" --kubeconfig "$KUBECONFIG_FILE" config view --raw --minify \
  -o jsonpath='{.users[0].user.client-certificate-data}' | base64 -d > "$WORK/c.crt"
"$KUBECTL" --kubeconfig "$KUBECONFIG_FILE" config view --raw --minify \
  -o jsonpath='{.users[0].user.client-key-data}' | base64 -d > "$WORK/c.key"
"$CURL" -sk --cert "$WORK/c.crt" --key "$WORK/c.key" \
  "$API_SERVER/api/v1/namespaces/storage/secrets/minio-secret" > "$WORK/secret.json" || fail "k8s-api-unreachable"
umask 077
"$PY" -I -c '
import json,sys,base64
d=json.load(open(sys.argv[1]))["data"]
u=base64.b64decode(d["MINIO_ROOT_USER"]).decode(); p=base64.b64decode(d["MINIO_ROOT_PASSWORD"]).decode()
assert u and p and "\"" not in u+p
open(sys.argv[2],"w").write("user = \"%s:%s\"\naws-sigv4 = \"aws:amz:us-east-1:s3\"\n" % (u,p))
' "$WORK/secret.json" "$WORK/s3.conf" || fail "minio-creds-missing"
: > "$WORK/secret.json"
log "fetched minio creds"

s3() {  # s3 <method> <path+query> [curl args...] ; prints body, fails on HTTP >= 400
  m="$1"; p="$2"; shift 2
  "$CURL" -sS --fail-with-body -m 900 -K "$WORK/s3.conf" -X "$m" "$@" "$MINIO_ENDPOINT/$BUCKET$p"
}

# --- Preflight with retry (3 tries over ~10 min) ---
TRIES=3; BACKOFF="180 420"; attempt=1
while ! s3 GET "?list-type=2&max-keys=1" -o /dev/null; do
  [ "$attempt" -ge "$TRIES" ] && fail "after $TRIES attempts: minio-unreachable-curl"
  w=$(echo "$BACKOFF" | cut -d' ' -f"$attempt"); log "preflight $attempt failed; retry in ${w}s"; sleep "$w"
  attempt=$((attempt + 1))
done

# --- Tarball (same excludes as v1) ---
tar -czf "$WORK/$KEY" -C "$HOME" \
  --exclude '.claude/cache' --exclude '.claude/debug' --exclude '.claude/file-history' \
  --exclude '.claude/shell-snapshots' --exclude '.claude/telemetry' --exclude '.claude/paste-cache' \
  --exclude '.claude/downloads' --exclude '.claude/session-env' \
  .claude 2>"$WORK/tar.err" || {
    # tar exits 1 when a live session file changes while being read; the archive is still usable
    grep -v -E 'file changed as we read it|Truncated' "$WORK/tar.err" | grep -q . && fail "tar-failed: $(head -c 200 "$WORK/tar.err")"
    log "tar: files changed during read (live sessions), archive kept"
  }
gzip -t "$WORK/$KEY" || fail "tarball-corrupt"
size=$(stat -f %z "$WORK/$KEY")
sha=$(shasum -a 256 "$WORK/$KEY" | cut -d' ' -f1)
log "tarball $size bytes sha256 ${sha%"${sha#????????????}"}"

# --- Upload ---
s3 PUT "/$KEY" -T "$WORK/$KEY" -H "x-amz-meta-sha256: $sha" -o /dev/null || fail "upload-failed"

# --- Post-check: object exists with the same size ---
rsize=$("$CURL" -sS -I -K "$WORK/s3.conf" "$MINIO_ENDPOINT/$BUCKET/$KEY" | tr -d '\r' | awk -F': ' 'tolower($1)=="content-length"{print $2}')
[ "$rsize" = "$size" ] || fail "post-check: remote size ${rsize:-none} != local $size"
log "post-check: s3://$BUCKET/$KEY = $rsize bytes"

# --- Prune: everything dated before today-14d (v1 prefixes and v2 tarballs) ---
CUTOFF=$(date -v -14d +%Y-%m-%d)
token=""; : > "$WORK/old.txt"
while :; do
  q="?list-type=2&max-keys=1000"
  [ -n "$token" ] && q="$q&continuation-token=$("$PY" -I -c 'import urllib.parse,sys;print(urllib.parse.quote(sys.argv[1],safe=""))' "$token")"
  s3 GET "$q" > "$WORK/list.xml" || fail "prune-list-failed"
  token=$("$PY" -I -c '
import re,sys,urllib.parse,xml.etree.ElementTree as E
r=E.parse(sys.argv[1]).getroot(); ns={"s":r.tag.split("}")[0][1:]} if "}" in r.tag else {}
f=lambda x: r.findall(("s:" if ns else "")+x, ns)
cut=sys.argv[2]
with open(sys.argv[3],"a") as o:
    for c in f("Contents"):
        k=c.find(("s:" if ns else "")+"Key",ns).text
        m=re.match(r"^(?:claude-)?(\d{4}-\d{2}-\d{2})(?:/|\.tar\.gz$)",k)
        if m and m.group(1) < cut: o.write(urllib.parse.quote(k)+"\n")
t=r.find(("s:" if ns else "")+"NextContinuationToken",ns)
print(t.text if t is not None and t.text else "")
' "$WORK/list.xml" "$CUTOFF" "$WORK/old.txt")
  [ -n "$token" ] || break
done
n_old=$(wc -l < "$WORK/old.txt" | tr -d ' ')
log "pruning $n_old objects dated before $CUTOFF"
while IFS= read -r enc; do
  s3 DELETE "/$enc" -o /dev/null || log "  prune failed: $enc"
done < "$WORK/old.txt"

date -u +%Y-%m-%dT%H:%M:%SZ > "$STATE_DIR/last-success"
log "done; stamp written: $STATE_DIR/last-success"
