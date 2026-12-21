#!/bin/bash
# clean_repo.sh SRC_BARE WORKDIR TERMFILE
# Mirror-clone SRC_BARE (read only) into WORKDIR/src.git, rewrite it with rewrite_history.py into WORKDIR/clean.git
# and print counts only: commits and refs (before, after), same ref names, gitleaks, files and lines changed per branch
# tip. No term, name or content is printed (AGR-073). Needs git; gitleaks is used when present.
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="$1"; W="$2"; TERMS="$3"
[ -d "$SRC" ] || { echo "no such repo"; exit 1; }
mkdir -p "$W" && cd "$W" || exit 1
rm -rf src.git clean.git
git clone -q --mirror "$SRC" src.git || exit 1
python3 -I "$HERE/rewrite_history.py" src.git clean.git --terms "$TERMS" || { echo "rewrite failed (see above)"; exit 2; }
for r in src.git clean.git; do
  echo "$r commits=$(git -C $r rev-list --all --count) refs=$(git -C $r for-each-ref | wc -l | tr -d ' ') refnames_md5=$(git -C $r for-each-ref --format='%(refname)' | sort | md5 -q 2>/dev/null || true)"
  if command -v gitleaks >/dev/null; then
    gitleaks git --redact --no-banner --no-color "$r" >/dev/null 2>gl.txt; echo "$r gitleaks rc=$?"; rm -f gl.txt
  fi
done
git --git-dir=clean.git fetch -q "$W/src.git" 'refs/heads/*:refs/orig/*'
for b in $(git -C src.git for-each-ref --format='%(refname:short)' refs/heads); do
  echo "tip $b: $(git --git-dir=clean.git diff --numstat "refs/orig/$b" "refs/heads/$b" | awk '{print $3" +"$1" -"$2}' | tr '\n' ';')"
done
for r in $(git --git-dir=clean.git for-each-ref --format='%(refname)' refs/orig); do git --git-dir=clean.git update-ref -d "$r"; done
