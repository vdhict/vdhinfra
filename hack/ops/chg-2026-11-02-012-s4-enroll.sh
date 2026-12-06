#!/bin/bash
# chg-2026-11-02-012 stage 2, step S4: enroll vdhmini01 (tag:agenthost) and vdhllmsrv01 (tag:rekenkracht) on headscale.
#
# Two halves, because Atlas has no sudo on the Macs and C11 forbids --operator=uid 501 (so `tailscale up` needs root):
#   Atlas:  hack/ops/chg-2026-11-02-012-s4-enroll.sh key  <mini|studio>   -> one-use 30m tagged key in a 0600 file on that Mac
#   Sander: bash ~/s4-enroll.sh                                        -> run on that Mac, in his own terminal, once
#   Atlas:  hack/ops/chg-2026-11-02-012-s4-enroll.sh check <mini|studio>  -> node list, tags, C11 negative test, T1 matrix
#
# Argus 2026-11-03 rules applied: B5 key never in argv/chat/git/evidence (file only, consumed with --auth-key file:);
# C11 no --operator, a uid-501 --advertise-routes must fail; C12 --accept-dns=false --accept-routes=false, no --ssh,
# no exit node. Evidence records the key id and used/expired only. Rollback: `headscale nodes delete -i <id>` +
# `sudo tailscale logout` on the Mac.
set -euo pipefail
REPO=/Users/sheijden/Code/homelab-migration/vdhinfra
CHG=chg-2026-11-02-012
HS=(kubectl -n network exec deploy/headscale --)
case "${2:-}" in
  mini)   HOST=vdhmini01;   TAG=tag:agenthost;   SSHH="" ;;
  studio) HOST=vdhllmsrv01; TAG=tag:rekenkracht; SSHH=studio-host ;;
  *) [ "${1:-}" = owner-script ] || { echo "usage: $0 key|check|owner-script <mini|studio>" >&2; exit 2; } ;;
esac
event() { (cd "$REPO" && ./ops/ops change event "$CHG" "$1" --actor infra-ops --payload-json "$2" >/dev/null) || true; }

owner_script() { cat <<'OWNER'
#!/bin/bash
# s4-enroll.sh: Sander runs this once on this Mac, in his own terminal (it asks for his password for sudo).
set -euo pipefail
export PATH=/opt/homebrew/bin:$PATH   # ssh -t runs a non-login shell without brew on PATH (Larry 080408)
K="$HOME/.s4-key/key"
[ -s "$K" ] || { echo "no key file at $K: ask Atlas for a fresh one (30 min valid)"; exit 1; }
command -v tailscale >/dev/null || brew install tailscale
sudo brew services start tailscale            # root LaunchDaemon, open-source tailscaled; no --operator (Argus C11)
for i in $(seq 1 20); do sudo tailscale status >/dev/null 2>&1 && break || [ $? -ne 1 ] || true; sleep 1; done
sudo tailscale up --login-server https://headscale.bluejungle.net --auth-key "file:$K" \
  --accept-dns=false --accept-routes=false --hostname "$(scutil --get LocalHostName)"
mv "$K" "$HOME/.s4-key/used-$(date +%Y%m%dT%H%M%S)"
sudo tailscale ip -4
echo "done; tell Atlas (one line is enough)"
OWNER
}

case "$1" in
  owner-script) owner_script ;;
  key)
    # one-use (no --reusable), no --user, tag only, 30 minutes
    J=$("${HS[@]}" headscale preauthkeys create --tags "$TAG" --expiration 30m -o json)
    ID=$(printf '%s' "$J" | python3 -c 'import json,sys;print(json.load(sys.stdin)["id"])')
    printf '%s' "$J" | python3 -c 'import json,sys;sys.stdout.write(json.load(sys.stdin)["key"])' | {
      if [ -z "$SSHH" ]; then umask 077; mkdir -p "$HOME/.s4-key"; chmod 700 "$HOME/.s4-key"; cat > "$HOME/.s4-key/key"
      else ssh -o BatchMode=yes "$SSHH" 'umask 077; mkdir -p ~/.s4-key; chmod 700 ~/.s4-key; cat > ~/.s4-key/key'; fi; }
    if [ -z "$SSHH" ]; then owner_script > "$HOME/s4-enroll.sh"; else owner_script | ssh -o BatchMode=yes "$SSHH" 'cat > ~/s4-enroll.sh'; fi
    event executed "{\"step\":\"S4 key $HOST\",\"summary\":\"one-use key id $ID, $TAG, 30m, file ~/.s4-key/key (0600) on $HOST; owner runs bash ~/s4-enroll.sh\"}"
    echo "key id $ID for $HOST ($TAG), valid 30 min; Sander: bash ~/s4-enroll.sh on $HOST" ;;
  check)
    "${HS[@]}" headscale nodes list -o json | python3 -c '
import json,sys
for n in json.load(sys.stdin):
    print(n.get("id"), n.get("given_name") or n.get("name"), n.get("ip_addresses"), n.get("tags") or n.get("forced_tags"), "online" if n.get("online") else "offline")'
    "${HS[@]}" headscale preauthkeys list -o json | python3 -c '
import json,sys
for k in json.load(sys.stdin): print("key", k.get("id"), "used" if k.get("used") else "unused", k.get("expiration"))'
    # C11: as uid 501 (no operator) a route advertisement must be refused
    # C11 as rewritten by Argus 2026-11-09: uid 501 is a macOS admin and HAS LocalAPI write (accepted risk); the
    # control is headscale. Advertise as uid 501, prove headscale shows no approved route, revert, read back.
    TS=/opt/homebrew/bin/tailscale
    run() { if [ -z "$SSHH" ]; then bash -c "$1"; else ssh -o BatchMode=yes "$SSHH" "$1"; fi; }
    run "$TS set --advertise-routes=10.0.0.0/8" >/dev/null 2>&1 || true
    sleep 5
    AP=$("${HS[@]}" headscale nodes list -o json | python3 -c 'import json,sys
print(sum(len(n.get("approved_routes") or [])+len(n.get("subnet_routes") or []) for n in json.load(sys.stdin)))')
    run "$TS set --advertise-routes=" >/dev/null 2>&1
    BACK=$(run "$TS debug prefs" | python3 -c 'import json,sys;print(json.load(sys.stdin).get("AdvertiseRoutes"))')
    if [ "$AP" = 0 ] && [ "$BACK" = None ]; then echo "C11 PASS (rewritten): headscale approved/subnet routes 0, local advertise reverted"
    else echo "C11 FAIL: approved/subnet=$AP local=$BACK"; exit 1; fi
    echo "next: T1 matrix via hack/ops/chg-2026-11-02-012-stage2-verify.sh on main (d13c25ee; agenthost/rekenkracht no longer SKIP)" ;;
  *) echo "usage: $0 key|check|owner-script <mini|studio>" >&2; exit 2 ;;
esac
