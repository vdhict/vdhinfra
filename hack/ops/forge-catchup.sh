#!/bin/bash
# forge-catchup.sh SRC_BARE WORKDIR TERMFILE FORGE_HEAD [BRANCH]
# Rebuild locally and prove a fast-forward. Never push.
# Exit 0 = fast-forward proven (ahead=0: nothing to send; push WORKDIR/clean.git with forge-deploy-key-push.py),
# 1 = bad arguments, 2 = cleaning or scan failed (no clean.git left), 3 = refused (forge head not an ancestor).
# Only works for a forge copy that was made with the same rewrite_history.py route and term file.
set -uo pipefail
[ "$#" -ge 4 ] && [ "$#" -le 5 ] && [ -n "$1" ] && [ -n "$2" ] && [ -n "$3" ] || exit 1
branch=${5-main}
[[ $4 =~ ^[0-9a-f]{7,40}$ ]] || exit 1
git check-ref-format --branch "$branch" >/dev/null 2>&1 || exit 1
git check-ref-format "refs/heads/$branch" >/dev/null 2>&1 || exit 1

here=$(cd "$(dirname "$0")" && pwd) || exit 2
# The cleaner changes directory and replaces both mirrors. Keep the source outside them.
absolute() { python3 -I -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$1"; }
src=$(absolute "$1") || exit 2
work=$(absolute "$2") || exit 2
terms=$(absolute "$3") || exit 2
case "$work/" in "$src/"*) exit 1 ;; esac
case "$src/" in "$work/src.git/"*|"$work/clean.git/"*) exit 1 ;; esac
clean=$work/clean.git

# Even a successful cleaner can report a failed scan. Its tip lines contain paths.
failed_scan='(^|'$'\n'')clean\.git gitleaks rc=[1-9]'
if ! report=$(bash "$here/clean_repo.sh" "$src" "$work" "$terms" 2>&1) ||
   [[ $report =~ $failed_scan ]]; then
    rm -rf "$clean" 2>/dev/null
    exit 2
fi

refuse() { echo "catchup: REFUSED $1"; exit 3; }
repo() { git --git-dir="$clean" "$@" 2>/dev/null; }
new=$(repo show-ref --verify --hash "refs/heads/$branch") || refuse "missing branch"
# Resolve only object IDs, even if a ref happens to have a hexadecimal name.
forge=$(repo rev-parse --disambiguate="$4") || refuse "unknown commit"
[[ $forge =~ ^[0-9a-f]{40}$ ]] && [ "$(repo cat-file -t "$forge")" = commit ] || refuse "unknown commit"
repo merge-base --is-ancestor "$forge" "$new" || refuse "not an ancestor"
ahead=$(repo rev-list --count "$forge..$new") || exit 2
echo "catchup: branch=$branch forge=$forge new=$new ahead=$ahead"
