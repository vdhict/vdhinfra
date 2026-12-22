. /s/lib.sh; trap finish EXIT
# Runbook step 6: never start Silo on the only volume; work on a copy.
shopt -s dotglob; cp -a /silo/* /silo-copy/; touch $CTL/start-copy
al a $A; al c $C
mc mirror --quiet --preserve c/cnpg a/cnpg >/dev/null   # no --overwrite, no --remove: adds what is missing
w=$(</work/wal-gap); mc stat "a/cnpg/canary/wals/${w:0:16}/$w" >/dev/null
say "fresh Silo on a copy of the volume starts; missing WAL moved to old MinIO"
