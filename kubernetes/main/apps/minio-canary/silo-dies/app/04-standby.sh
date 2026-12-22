. /s/lib.sh; trap finish EXIT
al a $A; al b $B
for f in data.tar backup.info; do wait_for 120 mc stat "a/cnpg/canary/base/$(</work/base1)/$f" >/dev/null 2>&1; done
mc mirror --quiet --preserve --overwrite b/volsync a/volsync >/dev/null   # the hourly pass
sleep 5
say "standby copy holds base backup 1 and restic backup one"
