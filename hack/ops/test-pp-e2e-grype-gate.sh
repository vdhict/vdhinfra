#!/usr/bin/env bash
# wq-454: test of hack/ops/pp-e2e-grype-gate.sh on synthetic grype JSON (no image, no network, no secret).
#   hack/ops/test-pp-e2e-grype-gate.sh <scratch-dir>
# The central case is the image that got through: commit 373d5eb, the four fields of ar-015 and nothing else. It must
# FAIL on the production gate. The last section runs the OLD gate (the block in chg-2026-10-21-012-e2e-aee4e84-build-sign.sh)
# on the same input as a witness: it passes it, which is the defect.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
T=$(mktemp -d "${1:?scratch dir}/gate-test.XXXXXX")
# shellcheck disable=SC1091
. "$HERE/pp-e2e-grype-gate.sh"

NOW=$(python3 -c 'import time;print(int(time.time()))')
TODAY=$(date -u +%Y-%m-%d)
built() { python3 -c 'import sys,time;print(time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime(time.time()-86400*float(sys.argv[1]))))' "$1"; }
BAD=373d5ebde5aa2193239fca750d7937bce3cc756a     # the e2e source commit of image index 6f82286d
OTHER=97eeb38aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
V='2.12.7+dfsg+really2.9.14-2.1+deb13u3'
m() { printf '{"vulnerability":{"id":"%s","severity":"%s","fix":{"state":"%s"}},"artifact":{"name":"%s","version":"%s"}}' "$1" "$2" "$5" "$3" "$4"; }
# $1 db age in days (may be fractional), then matches. DOC_REV, DOC_DIGEST and DOC_DISTRO shape the source block of the result.
DOC_REV=$BAD; DOC_DIGEST=sha256:3a5af791234032062307a94625d086154b2b25b8f0a6e28bddeb50f25ad68305; DOC_DISTRO=debian
doc() {
  local age=$1; shift; local IFS=,
  printf '{"matches":[%s],"distro":{"name":"%s"},"source":{"type":"image","target":{"manifestDigest":"%s","labels":{"org.opencontainers.image.revision":"%s"}}},"descriptor":{"name":"grype","db":{"status":{"built":"%s"}}}}\n' \
    "$*" "$DOC_DISTRO" "$DOC_DIGEST" "$DOC_REV" "$(built "$age")"
}
THE=$(m CVE-2026-6653 Critical libxml2 "$V" wont-fix)
ROW_BAD="CVE-2026-6653|libxml2|$V|wont-fix|$BAD|2099-01-01|ar-test"
ROW_OTHER="CVE-2026-6653|libxml2|$V|wont-fix|$OTHER|2099-01-01|ar-test"
pass=0; fail=0
case_() {  # name want(PASS|FAIL) commit age rows(;-separated, may be empty) match...
  local name=$1 want=$2 commit=$3 age=$4 rows=$5; shift 5
  local -a rr=(); [ -n "$rows" ] && IFS=';' read -r -a rr <<<"$rows"
  doc "$age" "$@" > "$T/$name.json"
  if pp_e2e_gate_eval "$T/$name.json" "$name" "$commit" "$TODAY" "$NOW" "${rr[@]+"${rr[@]}"}" > "$T/$name.out" 2>&1; then got=PASS; else got=FAIL; fi
  if [ "$got" = "$want" ]; then pass=$((pass + 1)); r=ok; else fail=$((fail + 1)); r=WRONG; fi
  printf '%-5s %-46s want=%s got=%s\n' "$r" "$name" "$want" "$got"
}
echo "== the image that got through, on the production gate (empty exception table)"
[ "${#GX_ROWS[@]}" = 0 ] && echo "ok    production exception table is empty" && pass=$((pass + 1)) || { echo "WRONG production exception table is not empty"; fail=$((fail + 1)); }
doc 0 "$THE" > "$T/bad-prod.json"
if pp_e2e_gate_eval "$T/bad-prod.json" bad-373d5eb "$BAD" "$TODAY" "$NOW" "${GX_ROWS[@]+"${GX_ROWS[@]}"}" >/dev/null 2>&1; then
  echo "WRONG bad-image-373d5eb-on-production-gate want=FAIL got=PASS"; fail=$((fail + 1))
else echo "ok    bad-image-373d5eb-on-production-gate           want=FAIL got=FAIL"; pass=$((pass + 1)); fi
echo "== exception rows (test table)"
case_ bad-image-row-for-another-commit        FAIL "$BAD"   0 "$ROW_OTHER" "$THE"
case_ row-exact-for-this-commit               PASS "$BAD"   0 "$ROW_BAD" "$THE"
case_ row-for-this-commit-but-expired         FAIL "$BAD"   0 "CVE-2026-6653|libxml2|$V|wont-fix|$BAD|2020-01-01|ar-test" "$THE"
case_ row-other-version                       FAIL "$BAD"   0 "CVE-2026-6653|libxml2|2.12.7+dfsg+really2.9.14-2.1+deb13u2|wont-fix|$BAD|2099-01-01|ar-test" "$THE"
case_ row-other-fix-state                     FAIL "$BAD"   0 "CVE-2026-6653|libxml2|$V|not-fixed|$BAD|2099-01-01|ar-test" "$THE"
case_ row-other-package                       FAIL "$BAD"   0 "CVE-2026-6653|libxml2-utils|$V|wont-fix|$BAD|2099-01-01|ar-test" "$THE"
case_ row-covers-only-its-hit                 FAIL "$BAD"   0 "$ROW_BAD" "$THE" "$(m CVE-2026-1111 Critical libc6 2.41 wont-fix)"
echo "== the gate itself (no rows)"
case_ clean                                   PASS "$BAD"   0 ""
case_ noise-below-gate                        PASS "$BAD"   0 "" "$(m CVE-1 High libc6 2.41 wont-fix)" "$(m CVE-2 Medium x 1 fixed)"
case_ critical-any-state                      FAIL "$BAD"   0 "" "$(m CVE-2026-151128 Critical perl-base 5.40 not-fixed)"
case_ fixable-high                            FAIL "$BAD"   0 "" "$(m CVE-2026-143941 High node 24.22.3 fixed)"
case_ db-5-days-old-ok                        PASS "$BAD"   4 ""
case_ db-stale-10-days                        FAIL "$BAD"  10 ""
echo "== Argus additions: the result must belong to the image, rows must be well formed"
case_ db-5.9-days-old                         FAIL "$BAD" 5.9 ""
case_ row-expiry-junk-9                       FAIL "$BAD"   0 "CVE-2026-6653|libxml2|$V|wont-fix|$BAD|9|ar-test" "$THE"
case_ row-expiry-99999                        FAIL "$BAD"   0 "CVE-2026-6653|libxml2|$V|wont-fix|$BAD|99999-01-01|ar-test" "$THE"
case_ row-commit-short                        FAIL "$BAD"   0 "CVE-2026-6653|libxml2|$V|wont-fix|373d5eb|2099-01-01|ar-test" "$THE"
case_ row-without-commit-and-expiry           FAIL "$BAD"   0 "CVE-2026-6653|libxml2|$V|wont-fix" "$THE"
case_ row-empty-fields                        FAIL "$BAD"   0 "||||$BAD|2099-01-01|x" ""
DOC_REV=$OTHER;  case_ result-of-another-commit  FAIL "$BAD" 0 ""; DOC_REV=$BAD
DOC_REV="";      case_ result-without-revision-label  FAIL "$BAD" 0 ""; DOC_REV=$BAD
DOC_DISTRO="";   case_ result-without-distro     FAIL "$BAD" 0 ""; DOC_DISTRO=debian
GATE_EXPECT_DIGEST=$DOC_DIGEST;  case_ digest-expected-and-equal      PASS "$BAD" 0 ""
GATE_EXPECT_DIGEST=sha256:a4b7c8af9fe3e6b9afd13636ad5dcf5d2103b54136ce15d681b8203c3edb5544; case_ arm64-result-for-amd64-child FAIL "$BAD" 0 ""
unset GATE_EXPECT_DIGEST
echo "== refusals"
case_ short-commit                            FAIL 373d5eb  0 ""
echo '{"matches":[]}' > "$T/not-grype.json"
if pp_e2e_gate_eval "$T/not-grype.json" not-grype "$BAD" "$TODAY" "$NOW" >/dev/null 2>&1; then echo "WRONG not-a-grype-result want=FAIL got=PASS"; fail=$((fail + 1)); else echo "ok    not-a-grype-result                             want=FAIL got=FAIL"; pass=$((pass + 1)); fi
printf '{"matches":[],"descriptor":{"name":"grype"}}\n' > "$T/no-db.json"
if pp_e2e_gate_eval "$T/no-db.json" no-db "$BAD" "$TODAY" "$NOW" >/dev/null 2>&1; then echo "WRONG no-db-time want=FAIL got=PASS"; fail=$((fail + 1)); else echo "ok    no-db-time                                     want=FAIL got=FAIL"; pass=$((pass + 1)); fi

echo "== witness: the OLD gate on the bad image input"
OLD="$HERE/chg-2026-10-21-012-e2e-aee4e84-build-sign.sh"
if [ -f "$OLD" ]; then
  sed -n '/^# >>> grype-gate/,/^# <<< grype-gate/p' "$OLD" > "$T/old-block.sh"
  ( . "$T/old-block.sh"; doc 0 "$THE" > "$T/bad-old.json"; if grype_gate "$T/bad-old.json" old >/dev/null 2>&1; then echo "witness old gate PASSES the bad image (the defect)"; else echo "witness old gate refuses the bad image (no defect?)"; exit 1; fi )
else echo "witness skipped: old script not in this tree"; fi
echo "RESULT pass=$pass fail=$fail (scratch $T)"
[ "$fail" = 0 ]
