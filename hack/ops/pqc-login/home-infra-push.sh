#!/bin/bash
# home-infra-push.sh (PQC rank 15 + home-infra SOPS, tsk-2026-12-20-113), team: after Sander made vdhict/home-infra
# private and added it to the GitHub App installation, push the 7 PQ-only SOPS files (+ .sops.yaml) that wait in
# ~/pqc-a/work/home-infra. Dry run by default; --apply commits and pushes to main with the App token.
# Prints counts and HTTP codes only.
set -uo pipefail
APPLY=0; [ "${1:-}" = "--apply" ] && APPLY=1
export PATH=/opt/homebrew/bin:$HOME/bin:$PATH
CFG="${CFG:-$HOME/Code/homelab-migration/config}"
W="${W:-$HOME/pqc-a/work/home-infra}"
echo "repo visible without login (unauthenticated GitHub API): HTTP $(curl -s -o /dev/null -w '%{http_code}' https://api.github.com/repos/vdhict/home-infra) (404 = private, 200 = still PUBLIC)"
GH_APP_ID=3302753 GH_APP_INSTALLATION_ID=122063656 GH_APP_PRIVATE_KEY_FILE=$HOME/.config/gh-app/private-key.pem gh-app-refresh >/dev/null 2>&1; echo "app token refresh rc=$?"
cd "$W" || exit 1
git ls-remote origin HEAD >/dev/null 2>&1; RC=$?; echo "App can read the repo (git ls-remote): rc=$RC"
MOD=$(git status --short | grep -c '\.sops\.yaml$'); echo "modified sops/config files waiting: $MOD (expect 8: 7 secrets + .sops.yaml)"
OK=0; for f in $(git status --short | awk '{print $2}' | grep -v '^\.sops\.yaml$'); do
  SOPS_AGE_KEY_FILE="$CFG/age-pq.key" sops -d "$f" >/dev/null 2>&1 && OK=$((OK+1)); done
echo "PQ-only key opens $OK of $((MOD-1)) waiting secret files"
git fetch -q origin; echo "origin/main ahead of local: $(git rev-list --count HEAD..origin/main)"
[ "$APPLY" = 1 ] || { echo "DRY RUN: nothing committed or pushed"; exit 0; }
[ "$RC" = 0 ] && [ "$OK" = "$((MOD-1))" ] || { echo "preconditions not met; stop"; exit 1; }
git add -A -- .sops.yaml kubernetes && git commit -q -m "sec(pqc-a): SOPS files to PQ-only age recipients (age1pq), tsk-2026-12-20-113" && git pull -q --rebase origin main && git push origin HEAD:main 2>&1 | tail -2
echo "pushed: $(git rev-parse --short HEAD) origin/main $(git rev-parse --short origin/main)"
