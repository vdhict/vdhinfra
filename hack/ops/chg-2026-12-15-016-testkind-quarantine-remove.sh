#!/bin/bash
# chg-2026-12-15-016 / wq-403 (tsk-2026-12-11-204): remove the wq-398 quarantine on the TEST CHILD only
# (hermes-profiel-test-kind PVC, /opt/data/.wq398-quarantine-root-pycache-20261213). It holds ONE root-owned
# __pycache__ dir + ONE .pyc (183537 bytes) written 2026-12-13 by an offline gate check; no family data.
# AGR-121: the only delete step of this change, literal paths only, no globs, no recursion.
# The .pyc sits in a root-owned dir (mode 2755), so uid 10000 cannot unlink it: the app container exec (root) is used,
# exactly for the 4 literal entries below. Directories go with rmdir (fails if anything unexpected is inside).
# Usage: chg-2026-12-15-016-testkind-quarantine-remove.sh --dry-run | --apply
# Exit 0 = done / plan printed; exit 2 = precondition mismatch (nothing touched); exit 3 = readback failed.
set -euo pipefail

NS="family-ai"
SEL="app.kubernetes.io/instance=hermes-profiel-test-kind"
Q="/opt/data/.wq398-quarantine-root-pycache-20261213"
D1="/opt/data/.wq398-quarantine-root-pycache-20261213/webeerlijk"
D2="/opt/data/.wq398-quarantine-root-pycache-20261213/webeerlijk/__pycache__"
F1="/opt/data/.wq398-quarantine-root-pycache-20261213/webeerlijk/__pycache__/__init__.cpython-314.pyc"

# expected tree, exact: "<owner>:<group> <mode> <type> <path>" (sorted)
EXPECTED="hermes:hermes 2755 d ${Q}
hermes:hermes 2755 d ${D1}
root:hermes 2755 d ${D2}
root:hermes 644 f ${F1}"

MODE="${1:-}"
case "$MODE" in --dry-run|--apply) ;; *) echo "usage: $0 --dry-run|--apply" >&2; exit 64 ;; esac

PODS="$(kubectl -n "$NS" get pod -l "$SEL" --field-selector=status.phase=Running -o name)"
N="$(printf '%s\n' "$PODS" | grep -c . || true)"
if [ "$N" -ne 1 ]; then echo "STOP: expected exactly 1 running test-kind pod, got $N" >&2; exit 2; fi
POD="${PODS:?}"
case "$POD" in pod/hermes-profiel-test-kind-*) ;; *) echo "STOP: unexpected pod $POD" >&2; exit 2 ;; esac
echo "pod $POD"

ACTUAL="$(kubectl -n "$NS" exec "$POD" -c app -- find "$Q" -printf '%u:%g %m %y %p\n' | sort)"
if [ "$ACTUAL" != "$(printf '%s\n' "$EXPECTED" | sort)" ]; then
  echo "STOP: quarantine tree differs from the reviewed list; nothing touched" >&2
  printf '%s\n' "$ACTUAL" >&2
  exit 2
fi
echo "precondition: tree matches the 4 reviewed entries"

if [ "$MODE" = "--dry-run" ]; then
  echo "DRY-RUN would run in $POD (container app):"
  echo "  unlink $F1"
  echo "  rmdir  $D2"
  echo "  rmdir  $D1"
  echo "  rmdir  $Q"
  exit 0
fi

kubectl -n "$NS" exec "$POD" -c app -- rm -f -- "$F1"
kubectl -n "$NS" exec "$POD" -c app -- rmdir -- "$D2"
kubectl -n "$NS" exec "$POD" -c app -- rmdir -- "$D1"
kubectl -n "$NS" exec "$POD" -c app -- rmdir -- "$Q"

if kubectl -n "$NS" exec "$POD" -c app -- test -e "$Q"; then echo "READBACK FAIL: $Q still exists" >&2; exit 3; fi
echo "readback: $Q absent"
echo "root-owned entries left on the PVC (expect lost+found only):"
kubectl -n "$NS" exec "$POD" -c app -- find /opt/data -xdev -user 0 -printf '%p\n'
