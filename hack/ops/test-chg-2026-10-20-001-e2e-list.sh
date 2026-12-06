#!/usr/bin/env bash
# Test for the parts of hack/ops/chg-2026-10-20-001-e2e-ef59c24-build-sign.sh that are NEW against a761b6d2 and need no
# key, registry or podman machine:
#   L   list_children() (loaded from the script): exactly linux/amd64 + linux/arm64, every child resolved to exactly one
#       local image (by Digest or Digests[]), output sorted "<arch> <manifest digest> <image id>"; anything else makes the
#       caller's  CH=$(list_children)  fail under set -euo pipefail (the script's own usage).
#   A   argument and write-once refusals of the real script (exit 64 before any podman, key or registry step).
# The c2-trap block is unchanged from a761b6d2; it is tested by hack/ops/test-chg-2026-10-20-001-trap.sh <this script>.
# podman is replaced by a shell function that prints fixtures. Fixtures live under a mktemp dir in $TMPDIR (no key
# headers, so no C2 candidates) and are left in place (no rm in this test).
#
#   hack/ops/test-chg-2026-10-20-001-e2e-list.sh [script]
set -uo pipefail
SCRIPT=${1:-"$(cd "$(dirname "$0")" && pwd)/chg-2026-10-20-001-e2e-ef59c24-build-sign.sh"}
FN=$(sed -n '/^list_children() {/,/^}/p' "$SCRIPT")
[ -n "$FN" ] || { echo "no list_children in $SCRIPT" >&2; exit 2; }
echo "script $SCRIPT sha256 $(shasum -a 256 "$SCRIPT" | cut -d' ' -f1)"
ROOT=$(mktemp -d "${TMPDIR:-/tmp}/pp-e2e-listtest.XXXXXX")
P=0; F=0
ok() { if [ "$2" = 0 ]; then P=$((P + 1)); echo "ok   $1"; else F=$((F + 1)); echo "FAIL $1"; fi; }
DA=sha256:aaaa000000000000000000000000000000000000000000000000000000000001
DR=sha256:bbbb000000000000000000000000000000000000000000000000000000000002
DV=sha256:cccc000000000000000000000000000000000000000000000000000000000003
IA=1111111111111111111111111111111111111111111111111111111111111111
IR=2222222222222222222222222222222222222222222222222222222222222222
m() { printf '{"digest":"%s","platform":{"os":"linux","architecture":"%s"}}' "$1" "$2"; }

# $1 name, $2 list manifests (comma-joined JSON objects), $3 images JSON array
run_l() {
  local c="$ROOT/$1"; mkdir -p "$c/work"
  printf '{"schemaVersion":2,"manifests":[%s]}\n' "$2" > "$c/list.json"; printf '%s\n' "$3" > "$c/images.json"
  OUT=$( (
    set -euo pipefail
    WORK="$c/work"; LOCAL="localhost/passkey-point-e2e:e2e-test000"
    podman() { case "$1 $2" in ("manifest inspect") cat "$c/list.json" ;; ("images -a") cat "$c/images.json" ;; (*) echo "unexpected podman $*" >&2; return 1 ;; esac; }
    eval "$FN"
    CH=$(list_children)
    printf '%s\n' "$CH"
  ) 2>&1 ); CODE=$?
  printf '%s\n' "$OUT" | sed "s/^/   [$1] /"
}
IMGS_OK="[{\"Id\":\"$IA\",\"Digest\":\"$DA\"},{\"Id\":\"$IR\",\"Digest\":\"sha256:other\",\"Digests\":[\"$DR\"]}]"

run_l both "$(m "$DR" arm64),$(m "$DA" amd64)" "$IMGS_OK"
[ "$CODE" = 0 ]; ok "L both arches: exit 0" $?
[ "$OUT" = "amd64 $DA $IA
arm64 $DR $IR" ]; ok "L both arches: sorted, Digest and Digests[] both resolve" $?

run_l amd64-only "$(m "$DA" amd64)" "$IMGS_OK"
[ "$CODE" != 0 ] && printf '%s' "$OUT" | grep -q 'not exactly linux/amd64 + linux/arm64'; ok "L one arch: refused" $?

run_l three "$(m "$DA" amd64),$(m "$DR" arm64),$(m "$DV" arm)" "$IMGS_OK"
[ "$CODE" != 0 ] && printf '%s' "$OUT" | grep -q 'not exactly'; ok "L extra platform: refused" $?

run_l dup "$(m "$DA" amd64),$(m "$DV" amd64),$(m "$DR" arm64)" "$IMGS_OK"
[ "$CODE" != 0 ] && printf '%s' "$OUT" | grep -q 'not exactly'; ok "L duplicate amd64: refused" $?

run_l missing "$(m "$DA" amd64),$(m "$DV" arm64)" "$IMGS_OK"
[ "$CODE" != 0 ] && printf '%s' "$OUT" | grep -q 'no single local image for arm64'; ok "L child without local image: refused" $?

run_l ambiguous "$(m "$DA" amd64),$(m "$DR" arm64)" "[{\"Id\":\"$IA\",\"Digest\":\"$DA\"},{\"Id\":\"$IR\",\"Digest\":\"$DR\"},{\"Id\":\"$IA\",\"Digests\":[\"$DR\"]}]"
[ "$CODE" != 0 ] && printf '%s' "$OUT" | grep -q 'no single local image for arm64'; ok "L child matching two images: refused" $?

# --- A: argument and write-once refusals of the real script (all exit before podman, key or registry)
A="$ROOT/args"; mkdir -p "$A/evd" "$A/evd2"
C=ef59c24183221c520e3da2ec0f807bd2bb0052ec
PP_SCRATCH="$A" "$SCRIPT" deploy "$A" "$C" "$A/l1" "$A/evd" >/dev/null 2>&1; [ $? = 64 ]; ok "A bad mode: exit 64" $?
: > "$A/exists.log"
PP_SCRATCH="$A" "$SCRIPT" build "$A" "$C" "$A/exists.log" "$A/evd" >/dev/null 2>&1; [ $? = 64 ]; ok "A existing log: exit 64 (write-once)" $?
PP_SCRATCH="$A" "$SCRIPT" build "$A" "$C" "$A/l2" "$A/nodir" >/dev/null 2>&1; [ $? = 64 ]; ok "A missing evidence dir: exit 64" $?
PP_SCRATCH="$A" "$SCRIPT" sign "$A" "$C" "$A/l3" "$A/evd" >/dev/null 2>&1; [ $? = 64 ]; ok "A sign without build record: exit 64" $?
: > "$A/evd2/BUILD-e2e-ef59c24.txt"; : > "$A/evd2/sbom-e2e-ef59c24-amd64.cdx.json"
PP_SCRATCH="$A" "$SCRIPT" sign "$A" "$C" "$A/l4" "$A/evd2" >/dev/null 2>&1; [ $? = 64 ]; ok "A sign with one SBOM missing: exit 64" $?
PP_SCRATCH="$A" "$SCRIPT" build "$A" "$C" "$A/l5" "$A/evd2" >/dev/null 2>&1; [ $? = 64 ]; ok "A build over an existing record: exit 64 (write-once)" $?
n=0; for l in l1 l2 l3 l4 l5; do [ ! -e "$A/$l" ] || n=$((n + 1)); done; [ "$n" = 0 ]; ok "A no log file written by any refused run" $?

echo "RESULT pass=$P fail=$F (fixtures left under $ROOT)"
[ "$F" = 0 ]
