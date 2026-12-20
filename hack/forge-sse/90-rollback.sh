#!/usr/bin/env bash
# G1 row a rollback helper. Prints the exact commands per stage; executes ONLY the cluster-side parts that are not git.
#   90-rollback.sh plan             print the stages and the git commands (no change)
#   90-rollback.sh bucket-clear     remove the bucket default encryption on forge-backups (30-bucket-encrypt.sh clear)
# Order is the reverse of the apply order: 3) chain  2) MinIO env  1) key plumbing. Each stage is a git revert on main, pushed
# by Larry (never amend or rebase a pushed commit, AGR-130). The key Secret and the 1Password items are NEVER deleted.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
case "${1:-plan}" in
bucket-clear) exec "$HERE/30-bucket-encrypt.sh" clear ;;
plan) cat <<'TXT'
Stage 3 (barman chain): git revert <commit 3>. serverName goes back to forge-pg, encryption headers off. The enc1 chain
  stays on the volume (encrypted, still restorable while the key exists). Take an on-demand Backup afterwards.
Stage 2 (MinIO env): bucket-clear first (this script), then git revert <commit 2>; MinIO restarts without the key.
  SAFE ONLY IF 25-after-restart.sh showed config and IAM identical to the baseline AND no IAM write happened since
  (no 35-iam-rewrite, no console login, no new user). Otherwise MinIO would fail to read its own encrypted IAM: then
  do NOT revert, fix forward (the key file is still mounted). Objects written with SSE-S3 stay unreadable without the key.
Stage 1 (key plumbing): git revert <commit 1>. The ExternalSecret has deletionPolicy Retain, so the Secret survives the revert.
Never: delete Secret storage/minio-kms, delete the 1Password items, rotate or replace the key.
TXT
;;
*) echo "usage: $0 plan|bucket-clear"; exit 2 ;;
esac
