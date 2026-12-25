#!/usr/bin/env bash
# Offline test harness for chg-2026-11-22-010-ha-updates.sh (wq-086, v6: Argus F3/F4/F5/F6/F10).
# Touches nothing: no token, no kubectl, no HA, no network. It runs only the script's `selftest` batch
# (whose HA/pod/network helpers are abort-stubs) and static checks. Scratch goes to a fresh mktemp dir.
#
#   usage: hack/ops/chg-2026-11-22-010-ha-updates.test.sh [path-to-script]
#
#   T1 bash -n under /bin/bash (3.2 on the Mini, the shell the night runs use)
#   T2 shellcheck -S warning: no warning code above the v5 baseline counts
#   T3 `selftest` batch: RESULT selftest=PASS
#   T4 mutation tests: each guard broken on purpose in a scratch copy -> the selftest must FAIL
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
S="${1:-$HERE/chg-2026-11-22-010-ha-updates.sh}"
T="$(mktemp -d "${TMPDIR:-/tmp}/chg-2026-11-22-010-test.XXXXXX")"
PASS=0; FAIL=0
ok()  { PASS=$((PASS + 1)); echo "ok   $*"; }
bad() { FAIL=$((FAIL + 1)); echo "FAIL $*"; }

# T1
if /bin/bash -n "$S"; then ok "T1 /bin/bash -n ($(/bin/bash -c 'echo $BASH_VERSION'))"; else bad "T1 /bin/bash -n"; fi

# T2 (v5 sha 2f85e8c7 baseline, -f gcc: SC2010=1 SC2034=4 SC2155=3; every other code 0)
SC="$(command -v shellcheck || true)"
[ -n "$SC" ] || SC="$(cd "$HERE/../.." && mise which shellcheck 2>/dev/null || true)"
[ -n "$SC" ] || SC="$(ls "$HOME"/.local/share/mise/installs/shellcheck/*/shellcheck*/shellcheck 2>/dev/null | tail -1 || true)"
if [ -z "$SC" ]; then bad "T2 shellcheck not found"
else
  "$SC" -s bash -S warning -f gcc "$S" >| "$T/sc.txt" || true
  grep -o -E '\[SC[0-9]+\]' "$T/sc.txt" | tr -d '[]' | sort | uniq -c >| "$T/sc-counts.txt" || true
  t2=0
  while read -r cnt code; do
    case "$code" in SC2010) base=1 ;; SC2034) base=4 ;; SC2155) base=3 ;; *) base=0 ;; esac
    if [ "$cnt" -gt "$base" ]; then bad "T2 $code count $cnt > baseline $base"; grep "$code" "$T/sc.txt" | head -5; t2=1; fi
  done < "$T/sc-counts.txt"
  [ "$t2" = 0 ] && ok "T2 shellcheck: no warning above the v5 baseline ($(tr -s ' ' < "$T/sc-counts.txt" | tr '\n' ';'))"
fi

# T3
run_selftest() { # run_selftest <script> <log> -> rc
  local rc=0; TMPDIR="$T" /bin/bash "$1" selftest >| "$2" 2>&1 || rc=$?; return "$rc"
}
if run_selftest "$S" "$T/selftest.txt" && grep -q 'RESULT selftest=PASS' "$T/selftest.txt"; then
  ok "T3 selftest: $(grep -E 'GUARDSELFTEST PASS|FWSELFTEST PASS' "$T/selftest.txt" | sed -E 's/^\[[^]]*\] //' | tr '\n' ';')"
else bad "T3 selftest"; grep -E 'MISMATCH|TOUCHED|FATAL|RESULT' "$T/selftest.txt" | head -10; fi

# T4 mutations: python writes one broken copy per guard (anchor must occur exactly once), then each must FAIL
MUT_PY='
import sys, os
src, outdir = sys.argv[1:3]
s = open(src).read()
M = [
 ("F3 default back to plain HTTP", "HA_BASE=\"${HA_BASE:-https://hass.bluejungle.net}\"", "HA_BASE=\"${HA_BASE:-http://172.16.2.237:8123}\""),
 ("F3 api() without TLS_ONLY", "api()  { curl -fsS \"${TLS_ONLY[@]}\" -H", "api()  { curl -fsS -H"),
 ("F4 case-sensitive again (lc() is a no-op)", "lc() { printf \x27%s\x27 \"$1\" | tr \x27A-Z\x27 \x27a-z\x27; }", "lc() { printf \x27%s\x27 \"$1\"; }"),
 ("F4 is_ups without IEEE match", "  for x in \"${UPS_IEEE[@]}\"; do ieee_hit \"$e\" \"$x\" && return 0; done\n  return 1\n}\nups_registry_hit", "  return 1\n}\nups_registry_hit"),
 ("F4 registry binding off", "[ \"${GUARD_NO_REG:-0}\" = 1 ] || ! ups_registry_hit \"$e\" || die", "true || die"),
 ("F5 ws() without ws_guard", "  ws_guard \"$1\"\n  { printf", "  { printf"),
 ("F5 skip allow-list off", "[ \"$ok\" = 1 ] || die \"REFUSED: update.skip on", "true || die \"REFUSED: update.skip on"),
 ("F5 restart batch check off", "case \"$BATCH\" in b1|remove) ;; *) die \"REFUSED: homeassistant.restart outside b1/remove\";; esac ;;", ";;"),
 ("F6 lv_wait does not poll (single read)", "    [ $((SECONDS - t0)) -ge \"$max\" ] && break\n    sleep 3\n", "    break\n"),
 ("F6 LV_SAVED marking removed", "    LV_SAVED=\"$LV_SAVED $d\"\n    ws \"[", "    ws \"["),
 ("HA line pin off for b3/b5/remove", "2026.12.*) case \"$1\" in b1|b2|b4) return 0 ;; *) return 1 ;; esac ;;", "2026.12.*) return 0 ;;"),
 ("backup gate accepts any age", "sys.exit(0 if 0 <= int(sys.argv[2])-t <= int(sys.argv[3])*3600 else 1)", "sys.exit(0)"),
 ("F10 rollback regex loosened", "RB_DIR_RE=\x27^/config/\\.trash-chg-2026-11-22-010/[0-9]{8}T[0-9]{6}Z-[0-9]+$\x27", "RB_DIR_RE=\x27^/config/\x27"),
]
for i, (name, old, new) in enumerate(M, 1):
    n = s.count(old)
    dst = os.path.join(outdir, "mut-%02d.sh" % i)
    if n != 1:
        print("%s\t%s\tANCHOR-%d" % (dst, name, n)); continue
    open(dst, "x").write(s.replace(old, new))
    print("%s\t%s\tOK" % (dst, name))
'
python3 -I -c "$MUT_PY" "$S" "$T" >| "$T/muts.tsv"
while IFS=$'\t' read -r m name st; do
  [ "$st" = OK ] || { bad "T4 $name: mutation anchor $st"; continue; }
  if run_selftest "$m" "$m.txt"; then bad "T4 $name: selftest still PASSES with the guard broken"
  else ok "T4 $name -> selftest FAIL as required ($(grep -c MISMATCH "$m.txt" || true) mismatch, $(grep -c 'exit 2\|must be https' "$m.txt" || true) start-refusal)"; fi
done < "$T/muts.tsv"

echo "RESULT test: $PASS ok, $FAIL fail (scratch $T)"
[ "$FAIL" = 0 ]
