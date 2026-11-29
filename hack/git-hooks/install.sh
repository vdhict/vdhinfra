#!/bin/sh
# Copies hack/git-hooks/pre-push into the COMMON .git/hooks (all worktrees). File copy only, no git config.
# Idempotent: compares sha256 and only copies when different.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
src="$here/pre-push"
[ -f "$src" ] || { echo "install: $src missing" >&2; exit 1; }
common=$(git -C "$here" rev-parse --git-common-dir)
case "$common" in /*) ;; *) common="$(cd "$here" && cd "$common" && pwd)" ;; esac
dst="$common/hooks/pre-push"
mkdir -p "$common/hooks"
sha() { shasum -a 256 "$1" | cut -d' ' -f1; }
if [ -f "$dst" ] && [ "$(sha "$src")" = "$(sha "$dst")" ]; then
  echo "install: pre-push already current ($(sha "$dst" | cut -c1-12))"
  exit 0
fi
cp "$src" "$dst.new"
chmod +x "$dst.new"
mv -f "$dst.new" "$dst"
[ "$(sha "$src")" = "$(sha "$dst")" ] || { echo "install: sha mismatch after copy" >&2; exit 1; }
echo "install: pre-push installed ($(sha "$dst" | cut -c1-12)) -> $dst"
