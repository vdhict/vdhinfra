#!/usr/bin/env bash
# G1 row a rollback helper. Prints the exact commands per stage; executes ONLY the cluster-side parts that are not git.
#   90-rollback.sh plan             print the stages and the git commands (no change)
#   90-rollback.sh bucket-clear     remove the bucket default encryption on forge-backups (30-bucket-encrypt.sh clear)
# Order is the reverse of the apply order: 3) chain  2) MinIO env  1) key plumbing. Each stage is a git revert on main, pushed
# by Larry (never amend or rebase a pushed commit, AGR-130). The key Secret and the 1Password items are NEVER deleted:
# the ExternalSecret has creationPolicy Orphan (no ownerReference) and deletionPolicy Retain, so neither a revert nor
# a Flux prune removes the Secret (a revert removes the ExternalSecret, the Secret stays).
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
case "${1:-plan}" in
bucket-clear) exec "$HERE/30-bucket-encrypt.sh" clear ;;
plan) cat <<'TXT'
Stage 3 (barman-cloud plugin): prefer fixing forward. Reverting commit 3 resets the Cluster plugin serverName
  to the default forge-pg and removes the ObjectStore AES256 requests. Verify WAL continuity before resuming.
  Take a fresh Backup with method plugin and pluginConfiguration.name barman-cloud.cloudnative-pg.io.
  The old chain cannot supply WAL from the enc1 interval. Recover enc1 using serverName forge-pg-enc1.
Stage 2 (key mount): keep the key mounted after ANY encrypted object, WAL, config or IAM write.
  Clearing the bucket default does not decrypt existing objects. Only revert commit 2 before any such write,
  with the bucket default off and config and IAM verified unchanged. If uncertain, fix forward.
Stage 1 (key plumbing): git revert <commit 1>. The ExternalSecret has creationPolicy Orphan, so the Secret has no
  ownerReference and survives the revert and the Flux prune of the ExternalSecret (deletionPolicy Retain covers a vanished
  1Password item). Check afterwards: kubectl -n storage get secret minio-kms (exists).
Never: delete Secret storage/minio-kms, delete the 1Password items, rotate or replace the key.
TXT
;;
*) echo "usage: $0 plan|bucket-clear"; exit 2 ;;
esac
