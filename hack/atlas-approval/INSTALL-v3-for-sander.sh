#!/bin/bash
# Signed-approval verifier v3 (wq-368, chg-2026-12-07-004 follow-up): proposals from the ops-log worktree, records to
# the opslog spool through a root-only outbox. NOT TO BE RUN BEFORE THE ARGUS REVIEW of this branch.
#
# RUN ONLY FROM A ROOT-ONLY COPY (the repo is writable by uid 501, i.e. by every agent). On vdhmini01:
#   sudo install -d -m 0700 -o root -g wheel /var/root/av3
#   sudo install -m 0600 -o root -g wheel hack/atlas-approval/atlas-approval-verify.py hack/atlas-approval/INSTALL-v3-for-sander.sh /var/root/av3/
#   sudo shasum -a 256 /var/root/av3/*        # compare BOTH with the hashes in the message you got (not with this file)
#   sudo bash /var/root/av3/INSTALL-v3-for-sander.sh install <verifier-sha256-from-the-message>
# Back to v2:
#   sudo bash /var/root/av3/INSTALL-v3-for-sander.sh rollback
#
# install: checks the staged file against the hash you typed and the installed one against the known v2, checks that the
# proposal log and the spool exist as regular files owned by sheijden (v3 never creates the spool), creates the root-only
# outbox, keeps v2, installs v3, restarts the daemon, then checks the installed hash and a fresh `start v3` line in
# verify.log; if either is wrong it puts v2 back by itself. Trust anchors (allowed_signers, uv_exempt, revoked_keys)
# are not touched. The signer side must read the same file: changes_path in ~/.config/pka-approve/config.toml on each
# signing machine -> ~/Code/homelab-migration/vdhinfra-opslog/ops/changes.jsonl (a mismatch fails closed: hash mismatch).
set -euo pipefail
umask 077
[ "$(id -u)" -eq 0 ] || { echo "run with sudo"; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd -P)"
[ "$(stat -f '%u %Lp' "$HERE")" = "0 700" ] || { echo "STOP: run the root-only copy in /var/root/av3 (see the top of this file)"; exit 1; }
BIN=/usr/local/libexec/atlas-approval-verify.py
VAR=/usr/local/var/atlas-approval
VLOG=$VAR/verify.log
LABEL=system/net.vdhict.atlas-approval-verify
OWNER=sheijden
V2_SHA=96d8f46aec3fe76087cb4da5a1118038386d6d397d8ee2a5281fa99e16a6b4d7
V3_SHA=8edcff50f3c7ee7c9a3f3c48d91f30db98ffae94384ecaf60badfef958849ece   # the reviewed v3 (Argus C1 FIFO fix + C2 token via stdin)
PROPOSALS=/Users/$OWNER/Code/homelab-migration/vdhinfra-opslog/ops/changes.jsonl
SPOOL=/Users/$OWNER/.local/state/opslog-spool/ops/changes.jsonl
TS=$(date -u +%Y%m%dT%H%M%SZ)
sha() { shasum -a 256 "$1" | cut -c1-64; }
owned_regular() { [ -f "$1" ] && [ ! -L "$1" ] && [ "$(stat -f '%Su' "$1")" = "$OWNER" ]; }
postcheck() { # <expected sha> <since-line-count> <start pattern>
  launchctl kickstart -k "$LABEL"
  for _ in $(seq 1 20); do
    [ "$(tail -n +$(( $2 + 1 )) "$VLOG" | grep -c "$3")" -ge 1 ] && break; sleep 1
  done
  [ "$(sha "$BIN")" = "$1" ] && [ "$(tail -n +$(( $2 + 1 )) "$VLOG" | grep -c "$3")" -ge 1 ]
}

case "${1:-}" in
  install)
    want=${2:?usage: install <verifier sha256 from the message>}
    [ "$want" = "$V3_SHA" ] || { echo "STOP: the hash you typed is not the reviewed v3 ($V3_SHA)"; exit 1; }
    [ "$(sha "$HERE/atlas-approval-verify.py")" = "$want" ] || { echo "STOP: staged verifier is not $want"; exit 1; }
    [ "$(sha "$BIN")" = "$V2_SHA" ] || { echo "STOP: installed verifier is not the known v2 ($V2_SHA)"; exit 1; }
    owned_regular "$PROPOSALS" || { echo "STOP: $PROPOSALS is not a regular file owned by $OWNER"; exit 1; }
    owned_regular "$SPOOL" || { echo "STOP: $SPOOL is not a regular file owned by $OWNER (drain-spool creates it)"; exit 1; }
    install -d -m 0700 -o root -g wheel "$VAR/outbox" "$VAR/outbox/sent"
    cp -p "$BIN" "$HERE/atlas-approval-verify.py.v2-$TS"
    n=$(wc -l < "$VLOG")
    install -o root -g wheel -m 0755 "$HERE/atlas-approval-verify.py" "$BIN"
    if postcheck "$want" "$n" 'atlas-approval-verify start v3'; then echo "v3 installed and running ($(tail -1 "$VLOG"))"
    else
      echo "POST-CHECK FAILED: putting v2 back"
      install -o root -g wheel -m 0755 "$HERE/atlas-approval-verify.py.v2-$TS" "$BIN"
      n=$(wc -l < "$VLOG"); postcheck "$V2_SHA" "$n" 'atlas-approval-verify start' && echo "v2 restored" || echo "v2 restore check failed: tell Atlas"
      exit 1
    fi ;;
  rollback)
    v2=""
    for c in "$HERE"/atlas-approval-verify.py.v2-*; do [ -f "$c" ] && [ "$(sha "$c")" = "$V2_SHA" ] && v2=$c; done
    [ -n "$v2" ] || { echo "STOP: no copy with the v2 hash $V2_SHA"; exit 1; }
    n=$(wc -l < "$VLOG")
    install -o root -g wheel -m 0755 "$v2" "$BIN"
    pending=$(find "$VAR/outbox" -maxdepth 1 -name '*.jsonl' 2>/dev/null | wc -l | tr -d ' ')
    postcheck "$V2_SHA" "$n" 'atlas-approval-verify start' && echo "v2 restored; $pending outbox record(s) not yet in the spool (v2 ignores the outbox: tell Atlas)" \
      || { echo "v2 restore check failed: tell Atlas"; exit 1; } ;;
  *) echo "usage: $0 install <sha256> | rollback"; exit 64 ;;
esac
