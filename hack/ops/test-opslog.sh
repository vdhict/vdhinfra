#!/bin/bash
# wq-342 tests: ids are allocated against origin/main; a stale checkout is refused; hack/ops/opslog.sh
# fast-forwards, pushes and survives a concurrent writer. Works in a temp dir with a temp bare repo; no real remote.
set -u
here=$(cd "$(dirname "$0")" && pwd); repo=$(cd "$here/../.." && pwd)
T=$(mktemp -d "${TMPDIR:-/tmp}/opslog-test.XXXXXX"); trap 'mv "$T" "$T.done" 2>/dev/null' EXIT
pass=0; fail=0
ok() { if eval "$2"; then echo "PASS $1"; pass=$((pass+1)); else echo "FAIL $1"; fail=$((fail+1)); fi; }
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t.invalid GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t.invalid
git init -q --bare -b main "$T/origin.git"
git init -q -b main "$T/seed"; mkdir -p "$T/seed/ops" "$T/seed/hack/git-hooks" "$T/seed/hack/ops"
cp "$repo/ops/ops" "$repo/ops/cmdb.yaml" "$repo/ops/freeze.yaml" "$T/seed/ops/" 2>/dev/null
cp "$repo/hack/git-hooks/owner-allow.txt" "$repo/hack/git-hooks/term-allow.txt" "$T/seed/hack/git-hooks/"
cp "$repo/.gitattributes" "$T/seed/"; cp "$here/opslog.sh" "$T/seed/hack/ops/"
: > "$T/seed/ops/changes.jsonl"; : > "$T/seed/ops/incidents.jsonl"
git -C "$T/seed" add -A; git -C "$T/seed" commit -qm seed; git -C "$T/seed" push -q "$T/origin.git" main
for c in A B; do git clone -q "$T/origin.git" "$T/$c"; done
git clone -q "$T/origin.git" "$T/C"; git -C "$T/C" checkout -q --detach origin/main
today=$(python3 -c 'import datetime;print(datetime.date.today().isoformat())')
new() { python3 "$1/ops/ops" change new test.res low --actor infra-ops --summary "$2" 2>&1; }
# A = the posture scan: allocates 001 and pushes
new "$T/A" scan >/dev/null; git -C "$T/A" commit -qam a1; git -C "$T/A" push -q origin main
ok "fresh writer gets 001" "grep -q '\"chg-$today-001\"' '$T/A/ops/changes.jsonl'"
# B = stale checkout: direct ops/ops must refuse, log untouched
out=$(new "$T/B" stale); ok "stale checkout refused" "echo \"\$out\" | grep -q 'REFUSED (wq-342)'"
ok "stale log unchanged" "[ ! -s '$T/B/ops/changes.jsonl' ]"
# C = ops-log worktree via opslog.sh: fast-forwards, gets 002, pushes
OPSLOG_WT="$T/C" "$T/C/hack/ops/opslog.sh" change new test.res low --actor infra-ops --summary viaopslog >/dev/null 2>&1
ok "opslog allocates 002 after ff" "git -C '$T/origin.git' show main:ops/changes.jsonl | grep -q '\"chg-$today-002\".*viaopslog'"
# concurrent writer: C commits locally (no push), A pushes 003 meanwhile, C's next opslog call rebases (union) and pushes
OPSLOG_WT="$T/C" OPSLOG_NOPUSH=1 "$T/C/hack/ops/opslog.sh" change event chg-$today-002 executed --actor infra-ops >/dev/null 2>&1
git -C "$T/A" pull -q --ff-only; new "$T/A" scan2 >/dev/null; git -C "$T/A" commit -qam a2; git -C "$T/A" push -q origin main
OPSLOG_WT="$T/C" "$T/C/hack/ops/opslog.sh" change event chg-$today-002 validated --actor infra-ops >/dev/null 2>&1
m=$(git -C "$T/origin.git" show main:ops/changes.jsonl)
ok "union rebase keeps both writers' lines" "[ \$(echo \"\$m\" | grep -c .) -eq 5 ]"
ok "no id allocated twice" "[ \$(echo \"\$m\" | grep '\"requested\"' | grep -o 'chg-$today-[0-9]*' | sort | uniq -d | wc -l) -eq 0 ]"
# override still works and warns
out=$(OPS_ID_SYNC=0 new "$T/B" override); ok "OPS_ID_SYNC=0 warns" "echo \"\$out\" | grep -q 'OPS_ID_SYNC=0'"
echo "pass=$pass fail=$fail"; [ $fail -eq 0 ]
