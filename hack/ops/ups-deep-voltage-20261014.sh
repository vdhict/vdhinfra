#!/usr/bin/env bash
# BR900GI deep battery test, option A (chg-2026-10-14-001). Voltage-only guard; the
# charge gauge is a voltage estimate (chg-2026-10-13-011) and is logged, never used to stop.
#
# Usage: hack/ops/ups-deep-voltage-20261014.sh        (DRY_RUN=1 checks preconditions, skips the time gate, never starts)
#
# Refuses to start unless: local time 09:00-15:39 (20 min cap ends inside the 09-16 window),
# battery.charge 100, ups.status has OL and not OB, battery.voltage >= 26.0,
# driver.parameter.pollfreq <= 5, and no NUT clients are logged in (upsc -c empty).
#
# Sends test.battery.stop on the first of:
#   - battery.voltage < 22.0 on two consecutive samples
#   - ups.status carries a token outside {OL OB DISCHRG CHRG LB}
#   - input power lost: input.voltage < 176 (input.transfer.low) on 2 consecutive samples, or OB on 3
#     consecutive samples, both only after the first 6 s (the test transfer itself shows OB and
#     input.voltage 165 on its first sample; the 07:00Z run false-stopped on that at 3 s)
#   - NUT silent for 20 s
#   - 1200 s (20 min)
# Then waits (max 180 s) for OL without OB/DISCHRG. Poll every 2 s; driver refresh 5 s.
# Write-once CSV + log under ops/evidence/chg-2026-10-14-001/. No deletes.
set -uo pipefail

repo=/Users/sheijden/Code/homelab-migration/vdhinfra
ev="$repo/ops/evidence/chg-2026-10-14-001"
ts=$(date -u +%Y%m%dT%H%M%SZ)
csv="$ev/deep-voltage-${ts}.csv"
log="$ev/deep-voltage-${ts}.log"
cmdtool="$repo/hack/ops/ups-cmd-20261013.sh"
ns=observability; interval=2; cap=1200

say() { echo "$(date -u +%FT%TZ) $*" | tee -a "$log"; }
lt() { awk -v a="$1" -v b="$2" 'BEGIN{exit !(a+0 < b+0)}'; }
has() { case " $1 " in *" $2 "*) return 0 ;; *) return 1 ;; esac; }
status_ok() { local t; for t in $1; do case "$t" in OL|OB|DISCHRG|CHRG|LB) ;; *) return 1 ;; esac; done; return 0; }

pod=""
resolve_pod() {
  pod=$(kubectl -n "$ns" get pod -l app.kubernetes.io/name=network-ups-tools \
    --field-selector=status.phase=Running -o jsonpath='{.items[0].metadata.name}' 2>/dev/null)
}
read_ups() {
  local out
  out=$(kubectl -n "$ns" exec "$pod" --request-timeout=8s -- upsc kubernetes@localhost 2>/dev/null) || { resolve_pod; return 1; }
  g() { printf '%s\n' "$out" | awk -F': ' -v k="$1" '$1==k{print $2}'; }
  st=$(g ups.status); chg=$(g battery.charge); volt=$(g battery.voltage); rt=$(g battery.runtime)
  load=$(g ups.load); vin=$(g input.voltage); res=$(g ups.test.result); pf=$(g driver.parameter.pollfreq)
  [ -n "$st" ] && [ -n "$volt" ]
}
row() { echo "$(date -u +%FT%TZ),$1,$st,$volt,$chg,$rt,$load,$vin,\"$res\"" >> "$csv"; }

send_stop() {
  local i
  for i in 1 2 3; do
    if "$cmdtool" test.battery.stop >>"$log" 2>&1; then say "test.battery.stop sent (attempt $i)"; return 0; fi
    say "test.battery.stop attempt $i failed"; sleep 2
  done
  return 1
}

echo "utc,elapsed_s,status,voltage,charge,runtime_s,load_pct,input_v,test_result" > "$csv"
hm=$(date +%H%M)
if [ "${DRY_RUN:-0}" != 1 ] && { [ "$hm" -lt 0900 ] || [ "$hm" -gt 1539 ]; }; then say "ABORT-PRE: local time $hm outside 09:00-15:39"; exit 9; fi
resolve_pod
[ -n "$pod" ] || { say "ABORT-PRE: no running NUT pod"; exit 10; }
read_ups || { say "ABORT-PRE: NUT not answering"; exit 11; }
clients=$(kubectl -n "$ns" exec "$pod" -- upsc -c kubernetes@localhost 2>/dev/null | grep -v 'Init SSL' | grep -c . || true)
say "BEFORE status='$st' charge=$chg voltage=$volt runtime=$rt load=$load input_v=$vin result='$res' pollfreq=$pf clients=$clients pod=$pod"
if [ "$chg" != "100" ] || ! has "$st" OL || has "$st" OB || lt "$volt" 26.0; then
  say "ABORT-PRE: need charge 100, OL, not OB, V>=26.0"; exit 12; fi
if [ -z "$pf" ] || [ "$pf" -gt 5 ]; then say "ABORT-PRE: pollfreq '$pf' > 5"; exit 14; fi
if [ "$clients" != "0" ]; then say "ABORT-PRE: $clients NUT client(s) logged in"; exit 15; fi
base_res="$res"
if [ "${DRY_RUN:-0}" = 1 ]; then say "DRY-RUN: all preconditions passed; not starting"; exit 0; fi

say "START test.battery.start.deep"
"$cmdtool" test.battery.start.deep >>"$log" 2>&1 || { say "ABORT: start command failed"; exit 13; }

start=$(date +%s); last_ok=$start; seen_dis=0; stop_reason=""; stopped=0
lowv=0; obrun=0; vinlow=0; t23=""; t225=""; t22=""
while :; do
  now=$(date +%s); el=$((now - start))
  if read_ups; then
    last_ok=$now; row "$el"
    { has "$st" OB || has "$st" DISCHRG || [ "$res" = "In progress" ]; } && seen_dis=1
    [ -z "$t23" ]  && lt "$volt" 23.0 && { t23=$el;  say "MILESTONE V<23.0 at ${el}s (V=$volt load=$load)"; }
    [ -z "$t225" ] && lt "$volt" 22.5 && { t225=$el; say "MILESTONE V<22.5 at ${el}s (V=$volt load=$load)"; }
    [ -z "$t22" ]  && lt "$volt" 22.0 && { t22=$el;  say "MILESTONE V<22.0 at ${el}s (V=$volt load=$load)"; }
    if lt "$volt" 22.0; then lowv=$((lowv + 1)); else lowv=0; fi
    if [ -n "$vin" ] && lt "$vin" 176 && [ "$el" -ge 6 ]; then vinlow=$((vinlow + 1)); else vinlow=0; fi
    if has "$st" OB && [ "$el" -ge 6 ]; then obrun=$((obrun + 1)); else obrun=0; fi
    if [ "$lowv" -ge 2 ]; then stop_reason="voltage < 22.0 on $lowv consecutive samples ($volt)"
    elif ! status_ok "$st"; then stop_reason="unexpected status '$st'"
    elif [ "$vinlow" -ge 2 ]; then stop_reason="input power lost (input.voltage $vin on $vinlow consecutive samples)"
    elif [ "$obrun" -ge 3 ]; then stop_reason="input power lost (OB on $obrun consecutive samples)"
    fi
    if [ -z "$stop_reason" ] && ! has "$st" OB && ! has "$st" DISCHRG && [ "$el" -ge 6 ]; then
      if [ "$seen_dis" = 0 ] && [ "$el" -ge 20 ]; then
        say "END no-start: test never showed OB/DISCHRG/In progress in ${el}s (result='$res')"; break
      fi
      if [ "$res" != "In progress" ] && [ "$seen_dis" = 1 ]; then
        say "END natural (UPS ended the test): status='$st' result='$res' after ${el}s"; break
      fi
    fi
  else
    echo "$(date -u +%FT%TZ),$el,NO-ANSWER,,,,,," >> "$csv"
    [ $((now - last_ok)) -ge 20 ] && stop_reason="NUT silent for $((now - last_ok))s"
  fi
  [ -z "$stop_reason" ] && [ "$el" -ge "$cap" ] && stop_reason="cap ${cap}s reached"
  if [ -n "$stop_reason" ]; then say "STOP at ${el}s: $stop_reason"; send_stop; stopped=1; break; fi
  sleep "$interval"
done

t0=$(date +%s); back=0
while [ $(( $(date +%s) - t0 )) -lt 180 ]; do
  if read_ups; then row "$(( $(date +%s) - start ))"
    if has "$st" OL && ! has "$st" OB && ! has "$st" DISCHRG; then back=1; break; fi
  fi
  sleep 2
done
sleep 10; read_ups && row "$(( $(date +%s) - start ))"
say "AFTER status='$st' charge=$chg voltage=$volt runtime=$rt load=$load result='$res' back_on_OL=$back stopped_by_watcher=$stopped t23=${t23:-none} t22.5=${t225:-none} t22=${t22:-none}"
say "evidence: $csv"
[ "$back" = 1 ] || { say "ALERT: UPS not confirmed back on OL"; exit 20; }
exit 0
