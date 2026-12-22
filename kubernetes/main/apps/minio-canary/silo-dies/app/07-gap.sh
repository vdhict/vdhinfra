. /s/lib.sh; trap finish EXIT
# Written to Silo, never copied: the exposure of an asynchronous copy, made certain by stopping the worker first.
add 12001 14000; w=$(switch_wal); wait_for 240 archived "$w"; echo "$w" > /work/wal-gap
say "WAL $w is on Silo only"
