. /s/lib.sh; trap finish EXIT
al a $A; al b $B; w=$(</work/wal-copied)
wait_for 120 mc stat "a/cnpg/canary/wals/${w:0:16}/$w" >/dev/null 2>&1
say "mc mirror --watch brought a new WAL file from Silo within $(($(date +%s) - $(</work/wal-at))) s"
touch $CTL/watch-stop; wait_for 60 test -e $CTL/watch-stopped
