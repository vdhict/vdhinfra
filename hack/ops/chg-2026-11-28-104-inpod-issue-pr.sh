#!/bin/sh
# chg-2026-11-28-104 P8: runs INSIDE the DRILL pod only, 127.0.0.1 only.
# Login resolved in-pod via GET /api/v1/user (C2), never printed. Creates a
# throw-away repo drill-canary under that user, 1 issue, 1 branch + commit,
# 1 PR. No restored repo is touched. Prints numbers/flags only.
set -eu
A=http://127.0.0.1:3000/api/v1; T=$(cat /tmp/drill.tok)
h() { curl -fsS -H "Authorization: token $T" -H 'Content-Type: application/json' "$@"; }
U=$(h "$A/user" | grep -o '"login":"[^"]*"' | head -1 | cut -d'"' -f4)
[ -n "$U" ] || { echo "P8 no login"; exit 1; }
h -X POST "$A/user/repos" -d '{"name":"drill-canary","auto_init":true,"private":true,"default_branch":"main"}' >/dev/null
echo "P8 issue $(h -X POST "$A/repos/$U/drill-canary/issues" -d '{"title":"drill issue chg-2026-11-28-104"}' | grep -o '"number":[0-9]*' | head -1)"
h -X POST "$A/repos/$U/drill-canary/branches" -d '{"new_branch_name":"drill-pr","old_branch_name":"main"}' >/dev/null
h -X POST "$A/repos/$U/drill-canary/contents/DRILL.md" -d '{"branch":"drill-pr","content":"ZHJpbGwK","message":"drill"}' >/dev/null
echo "P8 pr $(h -X POST "$A/repos/$U/drill-canary/pulls" -d '{"title":"drill PR","head":"drill-pr","base":"main"}' | grep -o '"number":[0-9]*' | head -1)"
sleep 5
echo "P8 open_prs=$(h "$A/repos/$U/drill-canary/pulls?state=open" | grep -o '"mergeable":[a-z]*' | sort | uniq -c | tr -s ' ' | tr '\n' ' ')"
echo "P8 open_issues=$(h "$A/repos/$U/drill-canary/issues?state=open&type=issues" | grep -o '"number":[0-9]*' | grep -c .)"
unset U T
