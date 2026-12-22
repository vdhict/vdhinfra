. /s/lib.sh; trap finish EXIT
add 10001 12000; w=$(switch_wal); wait_for 240 archived "$w"; echo "$w" > /work/wal-copied; date +%s > /work/wal-at
