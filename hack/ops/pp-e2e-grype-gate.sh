#!/usr/bin/env bash
# wq-454 (tsk-2026-11-17-110): the CVE gate for the Passkey Point E2E image, bound to the image it judges.
#
# Defect it fixes: the gate in hack/ops/chg-2026-10-21-012-e2e-aee4e84-build-sign.sh excepted a hit by FOUR fields
# (CVE id, package, version, fix state) and nothing else. ar-015 (accepted_risks.yaml) is bound to two image digests, the
# gate was not: any later build on the same Debian base carried the same libxml2 finding and passed, so the e2e image
# 373d5eb (index 6f82286d, 2026-12-05) went through with a Critical that ar-015 does not cover.
#
# Gate (ci/run.sh step 10): a Critical, or a High with a fix, refuses. An exception row names SIX things: the four hit
# fields, the FULL 40-character source commit of the image and an expiry date (the ar-xxx review_by). A row for another
# commit never applies, an expired row never applies. The production table GX_ROWS is empty: a new row is added in the
# same change as its accepted-risk line and an Argus ruling for that commit, never before.
# Also refused: a grype JSON that is not a grype result, and a vulnerability DB older than 5 days (compliance/grype.yaml
# maxAgeDays, exact to the second), because "0 findings" on a stale DB is not a finding of 0.
# Argus (2026-12-21) added: the result must BELONG to the image. It needs a detected distro (a scan of an empty directory
# or of an unrelated target has none and reports 0 matches), its source image label org.opencontainers.image.revision
# must equal the commit argument, and when GATE_EXPECT_DIGEST is set (sha256:<child manifest digest>) the scanned
# manifestDigest must equal it (this is what ties an amd64 result to the amd64 child and an arm64 result to the arm64
# child). An exception row must be well formed: 40-hex commit, YYYY-MM-DD expiry, all four hit fields filled; a malformed
# row refuses the run (exit 64) instead of being quietly skipped or, worse, matching ("9" sorts after any date).
#
# usage:  pp-e2e-grype-gate.sh <grype.json> <label> <full-40-char-source-commit>      (exit 0 = PASS)
# source: `. pp-e2e-grype-gate.sh` gives pp_e2e_gate_eval (used by the test with its own table and clock).
set -euo pipefail

# id|package|version|fix-state|full-source-commit|expires(YYYY-MM-DD)|ruling   (empty on purpose; see the header)
GX_ROWS=()
GATE_DB_MAX_AGE_DAYS=5
GATE_SEL='.matches[] | select(.vulnerability.severity == "Critical" or (.vulnerability.severity == "High" and .vulnerability.fix.state == "fixed"))'

# $1 json, $2 label, $3 commit, $4 today (YYYY-MM-DD), $5 now (epoch seconds), $6... rows. Returns 0 only on PASS.
pp_e2e_gate_eval() {
  local json=$1 label=$2 commit=$3 today=$4 now=$5; shift 5
  local rows="[]" r id pkg ver fix rc ex n built age rev bdate
  [[ "$commit" =~ ^[0-9a-f]{40}$ ]] || { echo "gate $label: source commit must be the full 40-character sha; refusing" >&2; return 64; }
  jq -e '(.matches | type == "array") and (.descriptor.name == "grype")' "$json" >/dev/null 2>&1 \
    || { echo "gate $label: $json is not a grype result; refusing" >&2; return 2; }
  built=$(jq -r '.descriptor.db.status.built // empty' "$json")
  [ -n "$built" ] || { echo "gate $label: no vulnerability DB build time in the result; refusing" >&2; return 2; }
  bdate=$(jq -rn --arg b "$built" '($b | sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601)') \
    || { echo "gate $label: cannot read the DB build time; refusing" >&2; return 2; }
  [ "$((now - bdate))" -le "$((GATE_DB_MAX_AGE_DAYS * 86400))" ] && [ "$((bdate - now))" -le 86400 ] \
    || { echo "gate $label: vulnerability DB built $built is outside the $GATE_DB_MAX_AGE_DAYS day window; refusing" >&2; return 2; }
  age=$(((now - bdate) / 86400))
  jq -e '(.distro.name | type == "string") and (.distro.name | length > 0)' "$json" >/dev/null 2>&1 \
    || { echo "gate $label: the result has no detected distro (empty or unrelated scan target); refusing" >&2; return 2; }
  rev=$(jq -r '.source.target.labels["org.opencontainers.image.revision"] // empty' "$json")
  [ "$rev" = "$commit" ] \
    || { echo "gate $label: scanned image revision label '${rev:-none}' is not the source commit; refusing" >&2; return 2; }
  if [ -n "${GATE_EXPECT_DIGEST:-}" ]; then
    [ "$(jq -r '.source.target.manifestDigest // empty' "$json")" = "$GATE_EXPECT_DIGEST" ] \
      || { echo "gate $label: scanned manifest digest is not the expected $GATE_EXPECT_DIGEST; refusing" >&2; return 2; }
  fi
  for r in "$@"; do
    IFS='|' read -r id pkg ver fix rc ex _ <<<"$r"
    [ -n "$id" ] && [ -n "$pkg" ] && [ -n "$ver" ] && [ -n "$fix" ] && [[ "$rc" =~ ^[0-9a-f]{40}$ ]] && [[ "$ex" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] \
      || { echo "gate $label: malformed exception row (needs id|package|version|fix|40-hex commit|YYYY-MM-DD); refusing" >&2; return 64; }
    rows=$(jq -c --arg id "$id" --arg pkg "$pkg" --arg ver "$ver" --arg fix "$fix" --arg c "$rc" --arg e "$ex" \
      '. + [{id: $id, pkg: $pkg, ver: $ver, fix: $fix, commit: $c, expires: $e}]' <<<"$rows")
  done
  echo "-- grype gate $label commit ${commit:0:12}, DB built $built ($age d): Critical, or High with a fix, all listed; exception rows: $(jq 'length' <<<"$rows")"
  jq -r "$GATE_SEL"' | "  GATE \(.vulnerability.severity) \(.vulnerability.id) \(.artifact.name)@\(.artifact.version) fix=\(.vulnerability.fix.state)"' "$json" | sort -u
  n=$(jq --argjson rows "$rows" --arg commit "$commit" --arg today "$today" \
    "[$GATE_SEL | . as \$m | select(\$rows | any(.id == \$m.vulnerability.id and .pkg == \$m.artifact.name and .ver == \$m.artifact.version and .fix == \$m.vulnerability.fix.state and .commit == \$commit and .expires >= \$today) | not)] | length" "$json") \
    || return 2
  echo "   gate hits without a valid exception for this commit: $n"
  [ "$n" = 0 ] && echo "grype gate $label PASS" && return 0
  return 1
}

pp_e2e_gate() { pp_e2e_gate_eval "$1" "$2" "$3" "$(date -u +%Y-%m-%d)" "$(date -u +%s)" "${GX_ROWS[@]+"${GX_ROWS[@]}"}"; }

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  [ $# = 3 ] || { echo "usage: $0 <grype.json> <label> <full-40-char-source-commit>" >&2; exit 64; }
  pp_e2e_gate "$1" "$2" "$3"
fi
