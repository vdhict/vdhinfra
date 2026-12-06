#!/usr/bin/env bash
# chg-2026-10-20-001, Argus ar-015 C1: list test for the grype gate exception in
# hack/ops/chg-2026-10-20-001-e2e-3ccfbab-build-sign.sh. Loads the script's own `# >>> grype-gate` block (not a copy)
# and runs grype_gate on synthetic grype JSON. Synthetic data only; writes nothing outside a mktemp dir it leaves for
# the caller's scratch cleanup (no rm here, AGR-121).
#   hack/ops/test-chg-2026-10-20-001-e2e-3ccfbab-gate.sh <scratch-dir>
set -euo pipefail
SCRIPT="$(cd "$(dirname "$0")" && pwd)/chg-2026-10-20-001-e2e-3ccfbab-build-sign.sh"
T=$(mktemp -d "${1:?scratch dir}/gate-test.XXXXXX")
sed -n '/^# >>> grype-gate/,/^# <<< grype-gate/p' "$SCRIPT" > "$T/block.sh"
[ "$(grep -c '^grype_gate()' "$T/block.sh")" = 1 ] || { echo "grype-gate block not found in $SCRIPT" >&2; exit 1; }
# shellcheck disable=SC1091
. "$T/block.sh"
echo "script sha256 $(shasum -a 256 "$SCRIPT" | cut -d' ' -f1); block sha256 $(shasum -a 256 "$T/block.sh" | cut -d' ' -f1)"

m() {  # id severity package version fix-state -> one grype match object
  printf '{"vulnerability":{"id":"%s","severity":"%s","fix":{"state":"%s"}},"artifact":{"name":"%s","version":"%s"}}' "$1" "$2" "$5" "$3" "$4"
}
V=2.12.7+dfsg+really2.9.14-2.1+deb13u3
THE=$(m CVE-2026-6653 Critical libxml2 "$V" wont-fix)
pass=0; fail=0
case_() {  # name expected(PASS|FAIL) match...
  local name=$1 want=$2; shift 2
  local IFS=,; printf '{"matches":[%s]}\n' "$*" > "$T/$name.json"; unset IFS
  if grype_gate "$T/$name.json" "$name" > "$T/$name.out" 2>&1; then got=PASS; else got=FAIL; fi
  if [ "$got" = "$want" ]; then pass=$((pass + 1)); r=ok; else fail=$((fail + 1)); r=WRONG; fi
  printf '%-5s %-44s want=%s got=%s | %s\n' "$r" "$name" "$want" "$got" "$(grep 'outside ar-015' "$T/$name.out" | sed 's/^ *//')"
}
case_ a-this-cve-alone                          PASS "$THE"
case_ a2-this-cve-plus-nongate-noise            PASS "$THE" "$(m CVE-1 High libc6 2.41 wont-fix)" "$(m CVE-2 Medium x 1 fixed)"
case_ b-plus-other-critical-wontfix             FAIL "$THE" "$(m CVE-2026-1111 Critical libc6 2.41 wont-fix)"
case_ b2-plus-other-critical-fixed              FAIL "$THE" "$(m CVE-2026-1112 Critical openssl 3.5 fixed)"
case_ b3-plus-critical-same-pkg-other-id        FAIL "$THE" "$(m CVE-2026-9999 Critical libxml2 "$V" wont-fix)"
case_ c-plus-fixable-high                       FAIL "$THE" "$(m CVE-2026-66046 High libexpat1 2.8.3 fixed)"
case_ c2-fixable-high-alone                     FAIL "$(m CVE-2026-66046 High libexpat1 2.8.3 fixed)"
case_ d-same-id-other-package                   FAIL "$(m CVE-2026-6653 Critical libxml2-utils "$V" wont-fix)"
case_ d2-same-id-other-version                  FAIL "$(m CVE-2026-6653 Critical libxml2 2.12.7+dfsg+really2.9.14-2.1+deb13u4 wont-fix)"
case_ d3-same-id-pkg-version-now-fixed          FAIL "$(m CVE-2026-6653 Critical libxml2 "$V" fixed)"
case_ d4-same-id-pkg-version-not-fixed          FAIL "$(m CVE-2026-6653 Critical libxml2 "$V" not-fixed)"
case_ d5-id-prefix-only                         FAIL "$(m CVE-2026-66530 Critical libxml2 "$V" wont-fix)"
case_ e-empty                                   PASS
echo "RESULT pass=$pass fail=$fail"
[ "$fail" = 0 ]
