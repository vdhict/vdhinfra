#!/usr/bin/env bash
# wq-204 (chg-2026-11-06-005) + wq-260 syft: osv-scanner + semgrep-rules + syft pre-load in the golden image, mounted
# read-only into job containers, PP_COMPLIANCE_PRELOAD set by runner.yaml, and
# a golden rebuild whenever the golden recipe changes. Offline; no box needed.
# ok() always returns 0, so "check && ok || bad" is a safe if-then-else here.
# The greps match literal source text, so single quotes around $ are intended.
# shellcheck disable=SC2015,SC2016
set -euo pipefail
cd "$(dirname "$0")/.."
pass=0; fail=0
ok() { echo "ok   $1"; pass=$((pass + 1)); }
bad() { echo "FAIL $1" >&2; fail=$((fail + 1)); }
T="$(mktemp -d "${TMPDIR:-/tmp}/wq204.XXXXXX")"

G=src/vm-golden-build.sh
pin="$(sed -n 's/^OSV_SHA256=\([0-9a-f]\{64\}\)$/\1/p' "$G")"
[[ -n "$pin" ]] && ok "OSV_SHA256 is a 64-hex pin" || bad "OSV_SHA256 missing or not 64 hex"
F=/opt/vdh-preload/osv-scanner_linux_amd64
scommit="$(sed -n 's/^SEMGREP_RULES_COMMIT=\([0-9a-f]\{40\}\)$/\1/p' "$G")"
spin="$(sed -n 's/^SEMGREP_RULES_SHA256=\([0-9a-f]\{64\}\)$/\1/p' "$G")"
stree="$(sed -n 's/^SEMGREP_RULES_TREE_SHA256=\([0-9a-f]\{64\}\)$/\1/p' "$G")"
[[ -n "$scommit" ]] && ok "SEMGREP_RULES_COMMIT is a 40-hex commit" || bad "SEMGREP_RULES_COMMIT missing or not 40 hex"
[[ -n "$spin" ]] && ok "SEMGREP_RULES_SHA256 is a 64-hex pin" || bad "SEMGREP_RULES_SHA256 missing or not 64 hex"
[[ -n "$stree" ]] && ok "SEMGREP_RULES_TREE_SHA256 is 64 hex" || bad "SEMGREP_RULES_TREE_SHA256 missing or not 64 hex"
S="/opt/vdh-preload/semgrep-rules-${scommit}.tar.gz"
ypin="$(sed -n 's/^SYFT_SHA256=\([0-9a-f]\{64\}\)$/\1/p' "$G")"
yver="$(sed -n 's/^SYFT_VERSION=\([0-9.]*\)$/\1/p' "$G")"
[[ -n "$ypin" ]] && ok "SYFT_SHA256 is a 64-hex pin" || bad "SYFT_SHA256 missing or not 64 hex"
Y="/opt/vdh-preload/syft_${yver}_linux_amd64.tar.gz"

# --- pass 2 check (preload_ok via --check-preload)
check() { printf '%s' "$2" > "$T/a"; if bash "${3:-$G}" --check-preload "$T/a"; then r=0; else r=1; fi; [[ "$r" == "$1" ]]; }
ans() { # ans <dir> <osv> <rules> <osv hash line> <rules hash line> [<syft> <syft hash line>]
  printf '%s\n%s\n%s\n%s\n%s\n%s\n%s' "$1" "$2" "$3" "${6-$OKR}" "$4" "$5" "${7-$HY}"; }
OK="root:root 755"; OKR="root:root 644"; HO="${pin}  ${F}"; HS="${spin}  ${S}"; HY="${ypin}  ${Y}"
good="$(ans "$OK" "$OK" "$OKR" "$HO" "$HS")"
check 0 "$good" && ok "pre-load: dir+osv root:root 755, rules root:root 644, both pinned -> green" || bad "good pre-load refused"
check 1 "$(ans "$OK" "$OK" "$OKR" "${HO/${pin:0:8}/00000000}" "$HS")" && ok "pre-load: other osv sha256 -> red" || bad "other osv sha256 accepted"
check 1 "$(ans "$OK" "$OK" "$OKR" "$HO" "${HS/${spin:0:8}/00000000}")" && ok "pre-load: other rules sha256 -> red" || bad "other rules sha256 accepted"
check 1 "$(ans "$OK" "$OK" "$OKR" "$HS" "$HO")" && ok "pre-load: hash lines swapped -> red" || bad "swapped hash lines accepted"
check 1 "$(ans "$OK" "root:root 777" "$OKR" "$HO" "$HS")" && ok "pre-load: osv 777 -> red" || bad "osv 777 accepted"
check 1 "$(ans "$OK" "fr:fr 755" "$OKR" "$HO" "$HS")" && ok "pre-load: osv owned by fr -> red" || bad "fr-owned osv accepted"
check 1 "$(ans "$OK" "$OK" "root:root 666" "$HO" "$HS")" && ok "pre-load: rules 666 -> red" || bad "rules 666 accepted"
check 1 "$(ans "$OK" "$OK" "root:root 755" "$HO" "$HS")" && ok "pre-load: rules 755 -> red" || bad "rules 755 accepted"
check 1 "$(ans "$OK" "$OK" "fr:docker 644" "$HO" "$HS")" && ok "pre-load: rules owned by fr -> red" || bad "fr-owned rules accepted"
check 1 "$(ans "fr:docker 775" "$OK" "$OKR" "$HO" "$HS")" && ok "pre-load: dir not root -> red" || bad "non-root dir accepted"
check 1 "$OK"$'\n'"$OK"$'\n'"$HO" && ok "pre-load: osv only, no rules (the pre-semgrep answer) -> red" || bad "answer without rules accepted"
check 1 "$OK"$'\n'"$OK"$'\n'"$OKR"$'\n'"$HO"$'\n'"$HS" && ok "pre-load: osv + rules only, no syft (the pre-wq-260 answer) -> red" || bad "answer without syft accepted"
check 1 "$(ans "$OK" "$OK" "$OKR" "$HO" "$HS" "$OKR" "${HY/${ypin:0:8}/00000000}")" && ok "pre-load: other syft sha256 -> red" || bad "other syft sha256 accepted"
check 1 "$(ans "$OK" "$OK" "$OKR" "$HO" "$HS" "root:root 755")" && ok "pre-load: syft 755 -> red" || bad "syft 755 accepted"
check 1 "$(ans "$OK" "$OK" "$OKR" "$HO" "$HS" "fr:docker 644")" && ok "pre-load: syft owned by fr -> red" || bad "fr-owned syft accepted"
check 1 "$(ans "$OK" "$OK" "$OKR" "$HO" "$HS" "$OKR" "${ypin}  /opt/vdh-preload/syft.tar.gz")" && ok "pre-load: other syft file name -> red" || bad "other syft name accepted"
check 1 "$OK"$'\n'"$OK"$'\n'"$OKR" && ok "pre-load: no hash lines -> red" || bad "missing hashes accepted"
check 1 "$good"$'\n'"extra" && ok "pre-load: extra line -> red" || bad "extra line accepted"
check 1 "" && ok "pre-load: empty answer -> red" || bad "empty answer accepted"
check 1 "$(ans "$OK" "$OK" "$OKR" "${pin}  /tmp/osv-scanner_linux_amd64" "$HS")" && ok "pre-load: other osv path -> red" || bad "other osv path accepted"
check 1 "$(ans "$OK" "$OK" "$OKR" "$HO" "${spin}  /opt/vdh-preload/semgrep-rules.tar.gz")" && ok "pre-load: other rules file name -> red" || bad "other rules name accepted"
# wrong pin in the recipe: the same (real) answer must go red
sed 's/^SEMGREP_RULES_SHA256=.*/SEMGREP_RULES_SHA256=0000000000000000000000000000000000000000000000000000000000000000/' "$G" > "$T/g-badpin.sh"
check 1 "$good" "$T/g-badpin.sh" && ok "wrong SEMGREP_RULES_SHA256 in the recipe -> red" || bad "wrong rules pin still green"
sed 's/^OSV_SHA256=.*/OSV_SHA256=0000000000000000000000000000000000000000000000000000000000000000/' "$G" > "$T/g-badosv.sh"
check 1 "$good" "$T/g-badosv.sh" && ok "wrong OSV_SHA256 in the recipe -> red" || bad "wrong osv pin still green"
sed 's/^SYFT_SHA256=.*/SYFT_SHA256=0000000000000000000000000000000000000000000000000000000000000000/' "$G" > "$T/g-badsyft.sh"
check 1 "$good" "$T/g-badsyft.sh" && ok "wrong SYFT_SHA256 in the recipe -> red" || bad "wrong syft pin still green"

# --- cloud-init: fetch, verify, then rename; the pass 2 check is wired in
grep -qF 'OSV_URL="https://github.com/google/osv-scanner/releases/download/v${OSV_VERSION}/osv-scanner_linux_amd64"' "$G" \
  && ok "OSV_URL is the upstream release asset" || bad "OSV_URL changed"
grep -qF "sha256sum -c - && chmod 0755 \${PRELOAD_DIR}/.osv.part && mv -f \${PRELOAD_DIR}/.osv.part \${PRELOAD_DIR}/osv-scanner_linux_amd64" "$G" \
  && ok "cloud-init renames the file into place only after sha256sum -c" || bad "rename not gated on sha256sum -c"
grep -qF 'SEMGREP_RULES_URL="https://github.com/semgrep/semgrep-rules/archive/${SEMGREP_RULES_COMMIT}.tar.gz"' "$G" \
  && ok "SEMGREP_RULES_URL is the upstream archive (the URL sast.ts downloads)" || bad "SEMGREP_RULES_URL changed"
grep -qF "sha256sum -c - && chmod 0644 \${PRELOAD_DIR}/.semgrep-rules.part && mv -f \${PRELOAD_DIR}/.semgrep-rules.part \${PRELOAD_DIR}/\${SEMGREP_RULES_FILE}" "$G" \
  && ok "cloud-init renames the rules archive into place only after sha256sum -c" || bad "rules rename not gated on sha256sum -c"
grep -qF 'SEMGREP_RULES_FILE="semgrep-rules-${SEMGREP_RULES_COMMIT}.tar.gz"' "$G" \
  && ok "rules file name is semgrep-rules-<commit>.tar.gz (the name sast.ts looks for)" || bad "rules file name changed"
grep -qF 'SYFT_URL="https://github.com/anchore/syft/releases/download/v${SYFT_VERSION}/${SYFT_FILE}"' "$G" \
  && grep -qF 'SYFT_FILE="syft_${SYFT_VERSION}_linux_amd64.tar.gz"' "$G" \
  && ok "SYFT_URL is the upstream release asset under its own name (the name tool-preload.ts looks for)" || bad "SYFT_URL or SYFT_FILE changed"
grep -qF "sha256sum -c - && chmod 0644 \${PRELOAD_DIR}/.syft.part && mv -f \${PRELOAD_DIR}/.syft.part \${PRELOAD_DIR}/\${SYFT_FILE}" "$G" \
  && ok "cloud-init renames the syft archive into place only after sha256sum -c" || bad "syft rename not gated on sha256sum -c"
grep -qE '^if ! preload_ok "\$pre"; then log "FAIL' "$G" && ok "pass 2 fails the build on a bad pre-load" || bad "pass 2 pre-load check not wired"

# --- cross-repo: the pins are the ones run.ts / sast.ts check, read from the
# passkey-point commit this pre-load targets (PP_REV; skipped when the repo or
# the commit is not here). A clone at another HEAD does not change the answer.
pp="${PP_REPO:-$HOME/Code/pka-wires/passkey-point}"; prev="${PP_REV:-2d18851}"
if git -C "$pp" show "${prev}:compliance/compliance.yaml" > "$T/compliance.yaml" 2>/dev/null; then
  cy="$T/compliance.yaml"
  # shellcheck disable=SC2016  # awk programs
  ppin="$(awk '/^  osv-scanner:/{f=1} f && /linux_amd64:/{print $2; exit}' "$cy")"
  pver="$(awk '/^  osv-scanner:/{f=1} f && /version:/{print $2; exit}' "$cy")"
  [[ "$ppin" == "$pin" ]] && ok "pin equals passkey-point ${prev} compliance.yaml osv-scanner linux_amd64" || bad "pin ${pin:0:16} != passkey-point ${ppin:0:16}"
  [[ "$pver" == "$(sed -n 's/^OSV_VERSION=//p' "$G")" ]] && ok "version equals passkey-point ($pver)" || bad "version differs from passkey-point ($pver)"
  rsec="$(awk '/^  semgrep:/{f=1; next} f && /^  [a-z]/{exit} f' "$cy")"
  rcommit="$(sed -n 's/^ *commit: \([0-9a-f]\{40\}\).*/\1/p' <<<"$rsec")"
  rtree="$(sed -n 's/^ *tree_sha256: \([0-9a-f]\{64\}\).*/\1/p' <<<"$rsec")"
  rurl="$(sed -n 's/^ *url: "\([^"]*\)".*/\1/p' <<<"$rsec")"
  rdirs="$(sed -n 's/^ *dirs: \[\(.*\)\].*/\1/p' <<<"$rsec")"
  [[ "$rcommit" == "$scommit" ]] && ok "semgrep-rules commit equals passkey-point ${prev}" || bad "rules commit ${scommit:0:12} != passkey-point ${rcommit:0:12}"
  [[ "$rtree" == "$stree" ]] && ok "SEMGREP_RULES_TREE_SHA256 equals passkey-point ${prev} tree_sha256" || bad "tree ${stree:0:16} != passkey-point ${rtree:0:16}"
  [[ "${rurl/\{commit\}/$scommit}" == "https://github.com/semgrep/semgrep-rules/archive/${scommit}.tar.gz" ]] \
    && ok "passkey-point downloads from the same URL" || bad "passkey-point rules url differs: $rurl"
  yppin="$(awk '/^  syft:/{f=1} f && /linux_amd64:/{print $2; exit}' "$cy")"
  ypver="$(awk '/^  syft:/{f=1} f && /version:/{print $2; exit}' "$cy")"
  [[ "$yppin" == "$ypin" ]] && ok "SYFT_SHA256 equals passkey-point ${prev} compliance.yaml syft linux_amd64" || bad "syft pin ${ypin:0:16} != passkey-point ${yppin:0:16}"
  [[ "$ypver" == "$yver" ]] && ok "syft version equals passkey-point ($ypver)" || bad "syft version differs from passkey-point ($ypver)"
  [[ "$rdirs" == "javascript, typescript" ]] && ok "rule dirs are javascript, typescript" || bad "rule dirs differ: $rdirs"
else echo "(passkey-point ${prev} not here: cross-repo pins not compared)"; fi

# --- the archive itself (SEMGREP_RULES_ARCHIVE=<path to a copy>; skipped when unset):
# its bytes match SEMGREP_RULES_SHA256 and its rule tree, extracted the way
# sast.ts extracts it, is SEMGREP_RULES_TREE_SHA256. So the byte pin implies
# the tree pin passkey-point checks.
if [[ -n "${SEMGREP_RULES_ARCHIVE:-}" ]]; then
  a="$SEMGREP_RULES_ARCHIVE"
  [[ "$(shasum -a 256 "$a" | cut -d' ' -f1)" == "$spin" ]] && ok "archive sha256 equals SEMGREP_RULES_SHA256" || bad "archive sha256 differs from the pin"
  mkdir "$T/rules"
  if tar -xzf "$a" -C "$T/rules" --strip-components=1 "semgrep-rules-${scommit}/javascript" "semgrep-rules-${scommit}/typescript" "semgrep-rules-${scommit}/LICENSE"; then
    got="$(python3 -I tests/rule-tree-sha256.py "$T/rules" javascript typescript)" || got=""
    [[ "$got" == "$stree" ]] && ok "archive rule tree sha256 (sast.ts method) equals SEMGREP_RULES_TREE_SHA256" || bad "archive rule tree ${got:0:16} != ${stree:0:16}"
    printf 'x' >> "$(find "$T/rules/javascript" -name '*.yaml' | sort | head -n1)"
    got2="$(python3 -I tests/rule-tree-sha256.py "$T/rules" javascript typescript)" || got2=""
    [[ -n "$got2" && "$got2" != "$stree" ]] && ok "one changed rule file changes the tree sha256 (helper not constant)" || bad "tree sha256 blind to a changed rule"
  else bad "archive does not extract the way sast.ts extracts it"; fi
else echo "(SEMGREP_RULES_ARCHIVE not set: archive bytes and rule tree not checked)"; fi

# --- runner.yaml as provision.sh renders it
fn_body() { # fn_body <function name> : print the function definition from provision.sh
  awk -v f="$1() {" '$0 == f {p=1} p {print} p && /^}$/ {exit}' provision.sh
}
{ fn_body runner_yaml; echo 'FORGE_HOST=forge.example.test ENVOY_FORGE_IP=192.0.2.10 runner_yaml'; } > "$T/ry.sh"
bash "$T/ry.sh" > "$T/runner.yaml"
if command -v ruby >/dev/null; then
  out="$(ruby -ryaml -e 'y = YAML.safe_load(File.read(ARGV[0])); c = y["container"]
    puts y["runner"]["envs"].to_a.inspect, c["valid_volumes"].inspect, c["options"], c["network"].inspect, c["privileged"].inspect' "$T/runner.yaml")"
  exp='[["PP_COMPLIANCE_PRELOAD", "/opt/vdh-preload"]]
["/opt/vdh-preload"]
--add-host=forge.example.test:192.0.2.10 -v /opt/vdh-preload:/opt/vdh-preload:ro
""
false'
  [[ "$out" == "$exp" ]] && ok "runner.yaml: envs, valid_volumes, read-only mount, network and privileged exact" \
    || { bad "runner.yaml differs:"; printf '%s\n' "$out" >&2; }
else echo "(ruby not here: runner.yaml not parsed)"; fi
n="$(grep -c -- ' -v ' "$T/runner.yaml" || true)"
[[ "$n" == 1 ]] && ok "exactly one -v in runner.yaml" || bad "$n -v options in runner.yaml"

# --- golden recipe: stable, and changes with the build script or the base pin
{ fn_body golden_recipe
  awk '$0 == "payload_vm_golden_build() {" {p=1} p {print} p && /^}$/ && prev == "VDH_PAYLOAD_EOF" {exit} {prev=$0}' provision.sh
  sed -n 's/^\(BASE_SHA512=.*\)$/\1/p' provision.sh
  # shellcheck disable=SC2016  # literal code for the generated file
  echo 'command -v sha256sum >/dev/null || sha256sum() { shasum -a 256 "$@"; }'
} > "$T/gr.sh"
r1="$(bash -c ". '$T/gr.sh'; golden_recipe")" || r1=""; r2="$(bash -c ". '$T/gr.sh'; golden_recipe")" || r2=""
[[ "$r1" =~ ^[0-9a-f]{64}$ && "$r1" == "$r2" ]] && ok "golden_recipe is a stable sha256" || bad "golden_recipe unstable or malformed ($r1 / $r2)"
want="$( { cat "$G"; bash -c ". '$T/gr.sh'; printf '%s\\n' \"\$BASE_SHA512\""; } | shasum -a 256 | cut -d' ' -f1)"
[[ "$r1" == "$want" ]] && ok "golden_recipe = sha256(src/vm-golden-build.sh + BASE_SHA512)" || bad "golden_recipe is not over the build script + base pin"
r3="$(bash -c ". '$T/gr.sh'; BASE_SHA512=00; golden_recipe")" || r3=""
[[ -n "$r1" && "$r3" != "$r1" ]] && ok "golden_recipe changes with the base pin" || bad "base pin does not change the recipe"
sed 's/^OSV_SHA256=.*/OSV_SHA256=0000/' "$T/gr.sh" > "$T/gr2.sh"
r4="$(bash -c ". '$T/gr2.sh'; golden_recipe")" || r4=""
[[ -n "$r1" && "$r4" != "$r1" ]] && ok "golden_recipe changes with the pre-load pin" || bad "pre-load pin does not change the recipe"
sed 's/^SEMGREP_RULES_SHA256=.*/SEMGREP_RULES_SHA256=0000/' "$T/gr.sh" > "$T/gr3.sh"
r5="$(bash -c ". '$T/gr3.sh'; golden_recipe")" || r5=""
[[ -n "$r1" && "$r5" != "$r1" ]] && ok "golden_recipe changes with the semgrep-rules pin" || bad "rules pin does not change the recipe"
sed 's/^SYFT_SHA256=.*/SYFT_SHA256=0000/' "$T/gr.sh" > "$T/gr4.sh"
r6="$(bash -c ". '$T/gr4.sh'; golden_recipe")" || r6=""
[[ -n "$r1" && "$r6" != "$r1" ]] && ok "golden_recipe changes with the syft pin" || bad "syft pin does not change the recipe"

# --- step_golden keeps the old golden only when the recipe file matches
sg="$(fn_body step_golden)"
grep -qF '&& [[ -f "$recipe_file" && "$(cat "$recipe_file")" == "$recipe" ]]; then' <<<"$sg" \
  && ok "step_golden skips only on a matching recipe" || bad "step_golden skip ignores the recipe"
grep -qF 'printf '"'"'%s\n'"'"' "$recipe" | write_file "$recipe_file" 0644 root:root' <<<"$sg" \
  && ok "step_golden records the recipe after promotion" || bad "recipe not recorded"

mv "$T" "${TMPDIR:-/tmp}/.trash-wq204-$$" 2>/dev/null || true
echo "wq204 tests: ${pass} passed, ${fail} failed"
(( fail == 0 ))
