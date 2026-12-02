#!/usr/bin/env bash
# wq-204 (chg-2026-11-06-005): osv-scanner pre-load in the golden image, mounted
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

# --- pass 2 check (preload_ok via --check-preload)
check() { printf '%s' "$2" > "$T/a"; if bash "$G" --check-preload "$T/a"; then r=0; else r=1; fi; [[ "$r" == "$1" ]]; }
good="root:root 755"$'\n'"root:root 755"$'\n'"${pin}  ${F}"
check 0 "$good" && ok "pre-load: dir+file root:root 755 and pinned sha256 -> green" || bad "good pre-load refused"
check 1 "${good/${pin:0:8}/00000000}" && ok "pre-load: other sha256 -> red" || bad "other sha256 accepted"
check 1 "root:root 755"$'\n'"root:root 777"$'\n'"${pin}  ${F}" && ok "pre-load: file 777 -> red" || bad "file 777 accepted"
check 1 "root:root 755"$'\n'"fr:fr 755"$'\n'"${pin}  ${F}" && ok "pre-load: file owned by fr -> red" || bad "fr-owned file accepted"
check 1 "fr:docker 775"$'\n'"root:root 755"$'\n'"${pin}  ${F}" && ok "pre-load: dir not root -> red" || bad "non-root dir accepted"
check 1 "root:root 755"$'\n'"root:root 755" && ok "pre-load: no hash line -> red" || bad "missing hash accepted"
check 1 "$good"$'\n'"extra" && ok "pre-load: extra line -> red" || bad "extra line accepted"
check 1 "" && ok "pre-load: empty answer -> red" || bad "empty answer accepted"
check 1 "root:root 755"$'\n'"root:root 755"$'\n'"${pin}  /tmp/osv-scanner_linux_amd64" && ok "pre-load: other path -> red" || bad "other path accepted"

# --- cloud-init: fetch, verify, then rename; the pass 2 check is wired in
grep -qF 'OSV_URL="https://github.com/google/osv-scanner/releases/download/v${OSV_VERSION}/osv-scanner_linux_amd64"' "$G" \
  && ok "OSV_URL is the upstream release asset" || bad "OSV_URL changed"
grep -qF "sha256sum -c - && chmod 0755 \${PRELOAD_DIR}/.osv.part && mv -f \${PRELOAD_DIR}/.osv.part \${PRELOAD_DIR}/osv-scanner_linux_amd64" "$G" \
  && ok "cloud-init renames the file into place only after sha256sum -c" || bad "rename not gated on sha256sum -c"
grep -qE '^if ! preload_ok "\$pre"; then log "FAIL' "$G" && ok "pass 2 fails the build on a bad pre-load" || bad "pass 2 pre-load check not wired"

# --- cross-repo: the pin is the one run.ts checks (skipped when the repo is not here)
pp="${PP_REPO:-$HOME/Code/pka-wires/passkey-point}"
if [[ -r "$pp/compliance/compliance.yaml" ]]; then
  # shellcheck disable=SC2016  # awk program
  ppin="$(awk '/^  osv-scanner:/{f=1} f && /linux_amd64:/{print $2; exit}' "$pp/compliance/compliance.yaml")"
  pver="$(awk '/^  osv-scanner:/{f=1} f && /version:/{print $2; exit}' "$pp/compliance/compliance.yaml")"
  [[ "$ppin" == "$pin" ]] && ok "pin equals passkey-point compliance.yaml osv-scanner linux_amd64" || bad "pin ${pin:0:16} != passkey-point ${ppin:0:16}"
  [[ "$pver" == "$(sed -n 's/^OSV_VERSION=//p' "$G")" ]] && ok "version equals passkey-point ($pver)" || bad "version differs from passkey-point ($pver)"
else echo "(passkey-point compliance.yaml not here: cross-repo pin not compared)"; fi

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

# --- step_golden keeps the old golden only when the recipe file matches
sg="$(fn_body step_golden)"
grep -qF '&& [[ -f "$recipe_file" && "$(cat "$recipe_file")" == "$recipe" ]]; then' <<<"$sg" \
  && ok "step_golden skips only on a matching recipe" || bad "step_golden skip ignores the recipe"
grep -qF 'printf '"'"'%s\n'"'"' "$recipe" | write_file "$recipe_file" 0644 root:root' <<<"$sg" \
  && ok "step_golden records the recipe after promotion" || bad "recipe not recorded"

mv "$T" "${TMPDIR:-/tmp}/.trash-wq204-$$" 2>/dev/null || true
echo "wq204 tests: ${pass} passed, ${fail} failed"
(( fail == 0 ))
