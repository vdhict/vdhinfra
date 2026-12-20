#!/bin/bash -l
cd ~/.team-work/2026-12-20-forge-read
K=~/.ssh/forge-escrow-read
H=$(python3 -c "import json;print(json.load(open(\"hack/ops/forge-push/deploy-keys.json\"))[\"forge_ssh_host\"])")
export GIT_SSH_COMMAND="ssh -F none -i $K -o IdentitiesOnly=yes -o IdentityAgent=none -o UserKnownHostsFile=$PWD/hack/ops/forge-push/known_hosts -o StrictHostKeyChecking=yes -o HostKeyAlias=$H -o BatchMode=yes"
eval "$(mise env -s bash 2>/dev/null)"
python3 - <<PY > ~/.team-work/hp/repos.txt
import sys; sys.path.insert(0,"hack/ops/lib")
import forge_admin_token as fat
print(fat.sql("select owner_name||chr(47)||name from repository order by 1"))
PY
ok=0; bad=0
while read r; do
  if git ls-remote "ssh://git@$H:22/$r.git" >/dev/null 2>&1; then ok=$((ok+1)); else bad=$((bad+1)); echo "FAIL $r"; fi
done < ~/.team-work/hp/repos.txt
echo "ls-remote ok=$ok fail=$bad of $(wc -l < ~/.team-work/hp/repos.txt)"
