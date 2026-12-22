. /s/lib.sh; trap finish EXIT
got=$(restored_rows "$(</work/base1)"); same "$got" "$(want 18000)"; same "$got" "$(rows)"
say "gap closed: base backup 1 now restores all 18000 rows"
