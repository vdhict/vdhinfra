cd ~/Code/homelab-migration/vdhinfra && eval "$(mise env -s bash)" 2>/dev/null
K="kubectl -n home-automation"
$K get pod -l app=home-assistant -o wide 2>&1 | tail -3
echo ---restarts
$K get pod -o json | python3 -c "
import json,sys
d=json.load(sys.stdin)
for p in d['items']:
  for c in p['status'].get('containerStatuses',[]):
    print(p['metadata']['name'],c['name'],c['restartCount'],json.dumps(c.get('lastState',{}).get('terminated',{}))[:250])"
echo ---cfg
$K exec deploy/home-assistant -c app -- sh -c 'ls -la /config/ip_bans.yaml 2>&1; wc -c /config/ip_bans.yaml 2>&1; grep -n -A12 "^http:" /config/configuration.yaml'
