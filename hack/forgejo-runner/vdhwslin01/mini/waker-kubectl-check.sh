#!/usr/bin/env bash
# wq-151 (Argus P5, AGR-029): is the waker's pinned kubectl copy still current? Read-only; prints versions, hashes, ages.
#
#   waker-kubectl-check.sh             exit 0 = current, 1 = a defect (stale, skewed, hash mismatch), 2 = cannot tell
#
# Defects: the copy no longer has the sha256 in INSTALLED; the server minor differs by more than one from the copy
# (kubectl skew policy); a newer patch of the SAME minor exists (dl.k8s.io stable-<minor>.txt); older than MAX_AGE_DAYS (90).
# Fix for a defect: KUBECTL=<mise installs/.../kubectl of the newer version> mini/install-waker.sh <commit on origin/main> --load
# (the installer verifies the official checksum and ends in waker-readback.sh). Run weekly (Monday, toolchain-watch slot).
# Env for tests: H, KUBE_CONTEXT, STABLE_URL_BASE.
set -euo pipefail
H="${H:-$HOME}"
DEST="$H/.local/libexec/vdhwslin01-waker"
CTX="${KUBE_CONTEXT:-admin@vdhinfra}"
BASE="${STABLE_URL_BASE:-https://dl.k8s.io/release}"
MAX_AGE_DAYS="${MAX_AGE_DAYS:-90}"
meta() { sed -n "s/^$1=//p" "$DEST/INSTALLED" | head -1; }
[[ -f "$DEST/INSTALLED" ]] || { echo "waker-kubectl: no INSTALLED"; exit 2; }
k="$(meta kubectl)"; ver="$(meta kubectl_version)"; want="$(meta kubectl_sha256)"; when="$(meta installed_utc)"
[[ -n "$ver" && -n "$want" && -n "$when" ]] || { echo "waker-kubectl: INSTALLED lacks kubectl_version/kubectl_sha256/installed_utc (installed before wq-151)"; exit 1; }
rc=0
have="$(shasum -a 256 "$k" | cut -d' ' -f1)"
hash_ok=1
if [[ "$have" != "$want" ]]; then echo "waker-kubectl: DEFECT sha256 ${have:0:16} != INSTALLED ${want:0:16}; the binary is not run"; rc=1; hash_ok=0; fi
age=$(( ( $(date -u +%s) - $(date -j -u -f '%Y-%m-%dT%H:%M:%SZ' "$when" +%s 2>/dev/null || date -u -d "$when" +%s) ) / 86400 ))
if (( age > MAX_AGE_DAYS )); then echo "waker-kubectl: DEFECT copy is $age days old (max $MAX_AGE_DAYS)"; rc=1; fi
minor="${ver#v}"; minor="${minor%.*}"
srv=""
if (( hash_ok )); then srv="$("$k" --context "$CTX" version -o json 2>/dev/null | python3 -c 'import json,sys; v=json.load(sys.stdin)["serverVersion"]; print(v["major"]+"."+v["minor"].rstrip("+"))' || true)"; fi
if [[ "$srv" =~ ^1\.[0-9]+$ ]]; then
  skew=$(( ${minor#1.} - ${srv#1.} )); (( skew < 0 )) && skew=$(( -skew ))
  if (( skew > 1 )); then echo "waker-kubectl: DEFECT kubectl $minor vs server $srv: skew $skew > 1"; rc=1; fi
elif (( hash_ok )); then
  echo "waker-kubectl: WARN server version not readable"; [[ $rc -eq 0 ]] && rc=2
fi
latest="$(curl -fsSL -m 20 "$BASE/stable-$minor.txt" 2>/dev/null | tr -d '[:space:]' || true)"
if [[ "$latest" =~ ^v1\.[0-9]+\.[0-9]+$ ]]; then
  if python3 -c 'import sys; k=lambda v: tuple(int(x) for x in v[1:].split(".")); sys.exit(0 if k(sys.argv[2]) > k(sys.argv[1]) else 1)' "$ver" "$latest"; then
    echo "waker-kubectl: DEFECT newer patch of $minor exists: $latest (copy $ver)"; rc=1
  fi
else
  echo "waker-kubectl: WARN latest patch of $minor not readable"; [[ $rc -eq 0 ]] && rc=2
fi
echo "waker-kubectl: copy $ver installed_utc $when age ${age}d sha256 ${have:0:16} server ${srv:-unknown} latest-of-minor ${latest:-unknown} rc=$rc"
exit "$rc"
