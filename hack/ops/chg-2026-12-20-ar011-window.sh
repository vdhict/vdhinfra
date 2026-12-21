#!/usr/bin/env bash
# ar-011 window driver (Argus verdict GO WITH CONDITIONS 2026-12-20, tsk-2026-11-20-119, conditions V2 and V3).
# One window = key back -> GET-only first step that must show K4 -> work steps -> final readback -> key out.
#
#   CHG=chg-... chg-2026-12-20-ar011-window.sh dry                    render + server dry-run only; no key, no write
#   CHG=...     chg-2026-12-20-ar011-window.sh open                   night gate, CronJob suspended, key back (key-out.sh restore)
#   CHG=...     chg-2026-12-20-ar011-window.sh step readback          GET-only (the first step of every window, V3)
#   CHG=...     chg-2026-12-20-ar011-window.sh step plan              GET-only
#   CHG=...     chg-2026-12-20-ar011-window.sh step regrant --expect <sha>        (interim path, night gate only)
#   CHG=...     chg-2026-12-20-ar011-window.sh step cut --expect <sha> [--state <sha>]
#   CHG=...     chg-2026-12-20-ar011-window.sh step link-owners-dry [--expect-count N] [--expect-ids a,b]   (GET-only; needs LINK_OWNERS_IMAGE)
#   CHG=...     chg-2026-12-20-ar011-window.sh step link-owners --plan-sha <hex> --expect-links N [--expect-ids a,b]  (writes; night gate)
#   CHG=...     chg-2026-12-20-ar011-window.sh close                  final GET-only readback, key out (remove) with readback
#   CHG=...     chg-2026-12-20-ar011-window.sh reap                   for the morning run: a window older than 4 h is closed, a key
#                                                                     without a window is removed (nothing to do = exit 0)
#
# What it enforces (every one has a test in chg-2026-12-20-ar011-window.test.sh):
#   - opens only in the night gate 00:00-03:59 Europe/Amsterdam, and only while CronJob devtenant-refresh-contractor-new
#     is suspend=true and no window is open; a window lasts at most 4 hours: no step starts that could end after it
#     (a Job may run 25 min), and `reap` closes a window that is older (the morning run calls it);
#   - regrant, the one step that adds roles, needs the gate too; cut and close may run later (runbook);
#   - V3: the FIRST step of a window is readback or plan; nothing else runs before it. It must succeed, report no failure
#     or refusal, write nothing, and show `stateSha256` starting with efd5106f (K4). Anything else: STOP, active Jobs
#     deleted, key out at once, no write, an incident is for the team (exit 6);
#   - Jobs come from chg-2026-12-20-ar011-window-job.yaml: key mounted only in the Job, ttl, egress only graph.microsoft.com
#     and login.microsoftonline.com (devtenant-entra, no connect label), no extra RBAC;
#   - one change-log line per step, via ./ops/ops change event (the opslog route);
#   - close deletes any still-active window Job, runs one more GET-only readback, and ALWAYS removes the key (key-out.sh
#     remove reads back ES and Secret NotFound), whatever the readback, the logging or the polling did (C6). If removal
#     itself fails the window state is kept, so close can be run again;
#   - one window command at a time (flock on $STATE/lock; freed by the kernel on SIGKILL or power loss, W3).
# link-owners (D2, own Job template chg-2026-12-21-...): OFF by default. It runs the image step `window-link-owners` and needs
# LINK_OWNERS_IMAGE=<repo>@sha256:<64 hex> in the environment (a tag is refused, unset refuses both link-owners steps and
# the render check in `dry` is skipped). It never runs as the first step (V3), needs CHG=chg-YYYY-MM-DD-NNN, and the write
# step needs the night gate plus the plan-sha and link count that the dry run of THIS window stored (anything else is
# refused); the image repeats those checks. A failed step closes the window itself: active Jobs deleted, final readback, key out.
# Never prints Secret data or the key; only names, hashes and RESULT lines (which the image already keeps secret-free).
set -euo pipefail
NS=devtenant-build
HERE="$(cd "$(dirname "$0")" && pwd)"
KEYOUT="${KEYOUT:-$HERE/chg-2026-11-18-001-ar011-key-out.sh}"
K4_FILE="${K4_FILE:-$HERE/chg-2026-11-18-001-ar011-k4.mjs}"
TEMPLATE="${TEMPLATE:-$HERE/chg-2026-12-20-ar011-window-job.yaml}"
LO_TEMPLATE="${LO_TEMPLATE:-$HERE/chg-2026-12-21-ar011-window-link-owners-job.yaml}"
LO_IMAGE_REPO="forge.bluejungle.net/palamedes/passkey-point-devtenant"
OPS="${OPS:-$HERE/../../ops/ops}"
STATE="${AR011_STATE_DIR:-$HOME/.local/state/ar011-window}"
KC="${KUBECTL:-kubectl}"
CHG="${CHG:?set CHG=<the change id this window belongs to>}"
K4_STATE_PREFIX=efd5106f
MAX_WINDOW_S=14400
JOB_DEADLINE_S=1500
umask 077
LOCKFILE="$STATE/lock"

die() { echo "ar011-window: $*" >&2; exit 2; }
stop() { echo "ar011-window: STOP: $*" >&2; exit 6; }
# Lock: flock on fd 9 of $STATE/lock (python3 fcntl, the Mini has no flock(1)). W3 (Argus 2026-12-20): the former lock
# directory survived SIGKILL or power loss and then close and reap both refused while the key could sit in the cluster.
# A flock is held by the open file description, so the kernel drops it when the last process holding fd 9 is gone:
# SIGKILL, power loss and reboot need no stale-lock logic, and there is no check-then-remove race. Children inherit
# fd 9, so an orphaned child of a killed command (for example key-out restore) keeps the lock until it is gone too.
# The lock file is never removed (removing it would reopen a race); it holds the last holder's pid for diagnosis only.
lock() {
  mkdir -p "$STATE"
  exec 9>>"$LOCKFILE"
  python3 -I -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)' 2>/dev/null \
    || die "another window command is running ($LOCKFILE is held)"
  printf '%s\n' "$$" > "$LOCKFILE"
}
hour_amsterdam() { TZ=Europe/Amsterdam date +%H; }
in_gate() { local h; h="$(hour_amsterdam)"; (( 10#$h < 4 )); }
log_event() { "$OPS" change event "$CHG" executed --actor heph --payload-json "$1" >/dev/null; }
now_s() { date -u +%s; }
state_get() { sed -n "s/^$1=//p" "$STATE/window" 2>/dev/null | head -1; }
state_set() { grep -v "^$1=" "$STATE/window" > "$STATE/window.new" 2>/dev/null || true; echo "$1=$2" >> "$STATE/window.new"; mv -f "$STATE/window.new" "$STATE/window"; }
suspended() { [[ "$($KC -n "$NS" get cronjob devtenant-refresh-contractor-new -o jsonpath='{.spec.suspend}')" == "true" ]]; }

render() { # name, configmap, args (already validated), regrant flag
  local name="$1" cm="$2" args="$3" rg="$4" out
  out="$(sed -e "s|@NAME@|$name|g" -e "s|@CHG@|$CHG|g" -e "s|@CM@|$cm|g" -e "s|@ARGS@|$args|g" -e "s|@K4REGRANT@|$rg|g" "$TEMPLATE")"
  if grep -q '@[A-Z0-9]*@' <<<"$out"; then die "template placeholder left over"; fi
  printf '%s\n' "$out"
}

cm_name() { local h; h="$(shasum -a 256 "$K4_FILE" | cut -c1-10)"; echo "chg-2026-11-18-001-ar011-k4-$h"; }
ensure_cm() {
  local cm; cm="$(cm_name)"
  $KC -n "$NS" get configmap "$cm" >/dev/null 2>&1 || $KC -n "$NS" create configmap "$cm" --from-file=k4.mjs="$K4_FILE" >/dev/null
  echo "$cm"
}

lo_image() { # the digest is an explicit value: unset or a tag refuses
  local img="${LINK_OWNERS_IMAGE:-}"
  [[ -n "$img" ]] || die "link-owners is off: LINK_OWNERS_IMAGE is unset (digest of the image with window-link-owners, tsk-2026-12-21-133)"
  [[ "$img" =~ ^forge\.bluejungle\.net/palamedes/passkey-point-devtenant@sha256:[0-9a-f]{64}$ ]] || die "LINK_OWNERS_IMAGE must be $LO_IMAGE_REPO@sha256:<64 hex>, never a tag"
  echo "$img"
}
lo_render() { # name, args
  local out img; img="$(lo_image)" || exit $?
  out="$(sed -e "s|@NAME@|$1|g" -e "s|@CHG@|$CHG|g" -e "s|@IMAGE@|$img|g" -e "s|@ARGS@|$2|g" "$LO_TEMPLATE")"
  if grep -q '@[A-Z0-9]*@' <<<"$out"; then die "link-owners template placeholder left over"; fi
  printf '%s\n' "$out"
}
# lo_args mode flags... -> YAML items; sets LO_PLAN and LO_LINKS for the write step. Refuses every other flag.
lo_args() {
  local mode="$1"; shift
  local items="\"--window-id\", \"$CHG\"" plan="" links="" cnt="" ids=""
  while [[ $# -gt 0 ]]; do
    [[ $# -ge 2 ]] || die "link-owners: $1 needs a value"
    case "$1" in
      --plan-sha) [[ "$mode" == link-owners && "$2" =~ ^[0-9a-f]{64}$ ]] || die "--plan-sha <64 hex> only on the write step"; plan="$2";;
      --expect-links) [[ "$mode" == link-owners && "$2" =~ ^[0-9]{1,4}$ ]] || die "--expect-links N only on the write step"; links="$2";;
      --expect-count) [[ "$2" =~ ^[0-9]{1,4}$ ]] || die "--expect-count must be a whole number"; cnt="$2";;
      --expect-ids) [[ "$2" =~ ^[0-9a-fA-F-]{36}(,[0-9a-fA-F-]{36})*$ ]] || die "--expect-ids must be comma-separated object ids"; ids="$2";;
      *) die "link-owners: unknown argument $1";;
    esac
    shift 2
  done
  if [[ "$mode" == link-owners ]]; then
    [[ -n "$plan" && -n "$links" ]] || die "link-owners (write) needs --plan-sha and --expect-links from the dry run"
    items="$items, \"--yes\", \"--plan-sha256\", \"$plan\", \"--expect-links\", \"$links\""
  fi
  [[ -z "$cnt" ]] || items="$items, \"--expect-count\", \"$cnt\""
  [[ -z "$ids" ]] || items="$items, \"--expect-ids\", \"$ids\""
  LO_PLAN="$plan"; LO_LINKS="$links"
  echo "$items"
}
lo_parse() { # file -> "mode|exit|planSha256|links|result|written" from the last window-evidence line (fixed fields, sanitized)
  python3 -I - "$1" <<'PYEND'
import json, re, sys
d = {}
for line in open(sys.argv[1]):
    if line.startswith("window-evidence "):
        try: d = json.loads(line[16:])
        except ValueError: d = {}
res = re.sub(r"[^A-Za-z0-9 :_,-]", "", str(d.get("result", "-")))[:60]
sha = d.get("planSha256", "-"); sha = sha if re.fullmatch(r"[0-9a-f]{64}", str(sha)) else "-"
mode = d.get("mode", "-"); mode = mode if mode in ("dry-run", "write") else "-"
print("|".join([mode, str(d.get("exit", "-")) if isinstance(d.get("exit"), int) else "-", sha, str(d.get("links")) if isinstance(d.get("links"), int) else "-", (res or "-").replace("|", ""), str(d.get("written")) if isinstance(d.get("written"), int) else "-"]))
PYEND
}
# Any failure of a link-owners step ends the window at once (Argus 2026-12-21): do_close deletes active Jobs, reads back and
# takes the key out, so the key never waits for a hand or the morning reap. Always exits 6.
lo_fail() {
  echo "ar011-window: $1; closing the window" >&2
  log_event "{\"step\":\"ar011 link-owners stop\",\"result\":\"window closes now\"}" || true
  ( do_close ) || true
  stop "$1; the window close has run, see above whether the key is out"
}
lo_step() { # mode flags...; called from cmd_step after the window, first-step, gate and suspend checks
  local mode="$1"; shift
  [[ "$CHG" =~ ^chg-[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{3}$ ]] || die "link-owners needs CHG=chg-YYYY-MM-DD-NNN"
  lo_image >/dev/null || exit $?
  local args name res file emode ecode esha elinks eres ewritten
  LO_PLAN=""; LO_LINKS=""
  args="$(lo_args "$mode" "$@")" || exit $?
  # lo_args ran in a subshell: take plan and links again for the write-step check
  if [[ "$mode" == link-owners ]]; then
    local plan="" links="" a; set -- "$@"
    while [[ $# -ge 2 ]]; do case "$1" in --plan-sha) plan="$2";; --expect-links) links="$2";; esac; shift 2; done
    [[ -n "$plan" && "$(state_get lo_plan)" == "$plan" ]] || die "plan-sha is not the one the dry run of this window stored; run link-owners-dry first"
    [[ "$(state_get lo_links)" == "$links" ]] || die "--expect-links is not the link count the dry run of this window stored"
  fi
  if [[ "$mode" == link-owners ]]; then name="ar011-lo-write-$(date -u +%H%M%S)"; else name="ar011-lo-dry-$(date -u +%H%M%S)"; fi
  lo_render "$name" "$args" | $KC apply --dry-run=server -f - >/dev/null || die "server dry-run refused the Job"
  [[ "$mode" != link-owners ]] || state_set wrote 1
  lo_render "$name" "$args" | $KC apply -f - >/dev/null || lo_fail "$mode: the Job could not be created"
  res="$(wait_job "$name")"
  file="$STATE/$name.log"
  $KC -n "$NS" logs "job/$name" 2>/dev/null | grep '^window-evidence ' > "$file" || true
  cat "$file"
  IFS='|' read -r emode ecode esha elinks eres ewritten < <(lo_parse "$file")
  log_event "{\"step\":\"ar011 $mode\",\"job\":\"$name\",\"job_result\":\"$res\",\"mode\":\"$emode\",\"exit\":\"$ecode\",\"links\":\"$elinks\",\"written\":\"$ewritten\",\"planSha256_prefix\":\"${esha:0:8}\",\"result\":\"$eres\"}"
  if [[ "$res" != ok || "$ecode" != 0 ]]; then
    lo_fail "$mode: job $name ended $res, evidence exit $ecode ($eres), links written $ewritten; see $file"
  fi
  if [[ "$mode" == link-owners-dry ]]; then
    [[ "$emode" == dry-run && "$esha" != - && "$elinks" != - ]] || lo_fail "link-owners-dry gave no usable plan evidence"
    state_set lo_plan "$esha"; state_set lo_links "$elinks"
    echo "ar011-window: link-owners-dry ok: $elinks link(s), plan-sha256 $esha (use both on the write step)"
  else
    [[ "$emode" == write ]] || lo_fail "link-owners gave no write evidence"
    state_set lo_plan ""; state_set lo_links ""
    echo "ar011-window: link-owners ok (job $name); run close for the final readback"
  fi
}

args_for() { # mode [--expect sha] [--state sha] -> prints the YAML flow list items; refuses anything else
  local mode="$1"; shift
  local items="\"$mode\""
  case "$mode" in
    readback|plan) [[ $# -eq 0 ]] || die "$mode takes no arguments";;
    regrant) [[ $# -eq 2 && "$1" == --expect && "$2" =~ ^[0-9a-f]{64}$ ]] || die "regrant needs --expect <64 hex>"; items="$items, \"--expect\", \"$2\"";;
    cut)
      [[ $# -ge 2 && "$1" == --expect && "$2" =~ ^[0-9a-f]{64}$ ]] || die "cut needs --expect <64 hex>"
      items="$items, \"--expect\", \"$2\""; shift 2
      if [[ $# -gt 0 ]]; then [[ $# -eq 2 && "$1" == --state && "$2" =~ ^[0-9a-f]{64}$ ]] || die "cut: only --state <64 hex> may follow"; items="$items, \"--state\", \"$2\""; fi;;
    *) die "unknown step $mode (readback | plan | regrant | cut | link-owners-dry | link-owners)";;
  esac
  echo "$items"
}

wait_job() { # name -> prints ok|failed|timeout
  local name="$1" s f
  for _ in $(seq 1 "${AR011_POLLS:-300}"); do
    IFS=, read -r s f < <($KC -n "$NS" get job "$name" -o jsonpath='{.status.succeeded},{.status.failed}')
    s="${s:-0}"; f="${f:-0}"
    if (( s >= 1 )); then echo ok; return; fi
    if (( f >= 1 )); then echo failed; return; fi
    sleep "${AR011_POLL_S:-5}"
  done
  echo timeout
}

remove_key() { "$KEYOUT" remove; }

stop_active_jobs() { # a window Job must not outlive its window: it holds the key mount
  local n
  for n in $($KC -n "$NS" get job -l vdhinfra.io/ar011-window=true -o jsonpath='{range .items[?(@.status.active)]}{.metadata.name}{"\n"}{end}' 2>/dev/null); do
    $KC -n "$NS" delete job "$n" --wait=true >/dev/null 2>&1 || true
    log_event "{\"step\":\"ar011 stop active job\",\"job\":\"$n\"}" || true
  done
}

parse_results() { # file -> "stateSha ok written failed"; python for safe JSON handling
  python3 - "$1" <<'PY'
import json, sys
state, ok, written, failed = "", "", "", "0"
for line in open(sys.argv[1]):
    if not line.startswith("RESULT "):
        continue
    try:
        d = json.loads(line[7:])
    except ValueError:
        failed = "1"
        continue
    if d.get("step") == "readback":
        state, ok = d.get("stateSha256", ""), str(d.get("ok"))
    if d.get("step") == "done":
        written = str(d.get("written", ""))
    if "failed" in d or "refused" in d:
        failed = "1"
print(state or "-", ok or "-", written or "-", failed)
PY
}

cmd_dry() {
  [[ "$CHG" =~ ^chg-[A-Za-z0-9-]+$ ]] || die "CHG must be a change id"
  local args
  args="$(args_for readback)"
  render "ar011-readback-dry" "chg-2026-11-18-001-ar011-k4-dry" "$args" 0 | $KC apply --dry-run=server -f - >/dev/null
  if [[ -n "${LINK_OWNERS_IMAGE:-}" ]]; then
    lo_render "ar011-lo-dry-check" "\"--window-id\", \"$CHG\"" | $KC apply --dry-run=server -f - >/dev/null
    echo "ar011-window: link-owners template also accepted by the server"
  else
    echo "ar011-window: link-owners step is off (LINK_OWNERS_IMAGE unset)"
  fi
  echo "ar011-window: dry ok (template renders, server accepts; nothing created)"
}

cmd_open() {
  lock
  in_gate || die "outside the night gate (00:00-03:59 Europe/Amsterdam): no window"
  [[ ! -e "$STATE/window" ]] || die "a window is already open ($STATE/window); close it first"
  suspended || die "CronJob devtenant-refresh-contractor-new is not suspend=true"
  { echo "opened_s=$(now_s)"; echo "opened_utc=$(date -u +%FT%TZ)"; echo "first_done=0"; echo "wrote=0"; } > "$STATE/window"
  log_event "{\"step\":\"ar011 window open\",\"gate\":\"night 00:00-03:59 Europe/Amsterdam\",\"max_hours\":4,\"result\":\"key restore next\"}"
  if ! "$KEYOUT" restore; then
    remove_key || true; rm -f "$STATE/window"
    log_event "{\"step\":\"ar011 window open\",\"result\":\"key restore failed, key removed, window not opened\"}" || true
    stop "key restore failed"
  fi
  log_event "{\"step\":\"ar011 key back\",\"result\":\"ok\"}"
  echo "ar011-window: open. First step must be: step readback"
}

cmd_step() {
  local mode="${1:-}"; [[ -n "$mode" ]] || die "step needs a mode"; shift
  lock
  [[ -e "$STATE/window" ]] || die "no window open (run open first)"
  local opened elapsed first
  opened="$(state_get opened_s)"; elapsed=$(( $(now_s) - opened ))
  # a Job may run up to its activeDeadlineSeconds: never start one that could end after the 4 h are up
  (( elapsed + JOB_DEADLINE_S <= MAX_WINDOW_S )) || die "window is $((elapsed/60)) min old; a new step could outlive the 4 h (max 240); run close"
  first="$(state_get first_done)"
  if [[ "$first" != 1 && "$mode" != readback && "$mode" != plan ]]; then
    die "V3: the first step of a window is GET-only (readback or plan); $mode refused"
  fi
  [[ "$mode" != regrant && "$mode" != link-owners ]] || in_gate || die "$mode only in the night gate (00:00-03:59 Europe/Amsterdam)"
  suspended || die "CronJob devtenant-refresh-contractor-new is not suspend=true"
  case "$mode" in link-owners-dry|link-owners) lo_step "$mode" "$@"; return;; esac
  local args cm name rg=0 res file st ok written failed
  args="$(args_for "$mode" "$@")"
  [[ "$mode" != regrant ]] || rg=1
  cm="$(ensure_cm)"
  name="ar011-$mode-$(date -u +%H%M%S)"
  render "$name" "$cm" "$args" "$rg" | $KC apply --dry-run=server -f - >/dev/null || die "server dry-run refused the Job"
  render "$name" "$cm" "$args" "$rg" | $KC apply -f - >/dev/null
  res="$(wait_job "$name")"
  file="$STATE/$name.log"
  $KC -n "$NS" logs "job/$name" 2>/dev/null | grep '^RESULT ' > "$file" || true
  cat "$file"
  read -r st ok written failed < <(parse_results "$file")
  log_event "{\"step\":\"ar011 $mode\",\"job\":\"$name\",\"job_result\":\"$res\",\"stateSha256_prefix\":\"${st:0:8}\",\"readback_ok\":\"$ok\",\"written\":\"$written\",\"failed\":\"$failed\",\"cm\":\"$cm\"}"
  if [[ "$mode" == regrant || "$mode" == cut ]]; then state_set wrote 1; fi
  if [[ "$first" != 1 ]]; then
    # V3: the first GET-only step must succeed cleanly, write nothing and show K4
    if [[ "$res" != ok || "${st:0:8}" != "$K4_STATE_PREFIX" || "$ok" != True || "$written" != 0 || "$failed" != 0 ]]; then
      stop_active_jobs
      if remove_key; then rm -f "$STATE/window"; else echo "ar011-window: KEY REMOVAL FAILED after the V3 stop; window state kept, run close" >&2; fi
      log_event "{\"step\":\"ar011 V3 stop\",\"result\":\"first step did not show K4 cleanly (stateSha ${st:0:8}); key out, nothing written; incident for the team\"}" || true
      stop "V3: the first GET-only step did not show stateSha $K4_STATE_PREFIX (K4) cleanly; key removed, nothing written. Open an incident."
    fi
    state_set first_done 1
  fi
  [[ "$res" == ok ]] || stop "job $name ended $res (see $file); run close"
  echo "ar011-window: step $mode ok (job $name)"
}

# Key removal never depends on the readback, the logging or the polling: every step before it may fail.
do_close() {
  set +e
  local name cm res file st ok written failed rc=0
  stop_active_jobs
  name="ar011-readback-final-$(date -u +%H%M%S)"
  cm="$(ensure_cm)"
  render "$name" "$cm" "$(args_for readback)" 0 | $KC apply -f - >/dev/null || rc=6
  res="$(wait_job "$name")"; file="$STATE/$name.log"
  $KC -n "$NS" logs "job/$name" 2>/dev/null | grep '^RESULT ' > "$file"
  cat "$file"
  read -r st ok written failed < <(parse_results "$file")
  log_event "{\"step\":\"ar011 final readback\",\"job\":\"$name\",\"job_result\":\"$res\",\"stateSha256_prefix\":\"${st:0:8}\",\"readback_ok\":\"$ok\"}"
  [[ "$res" == ok && "${st:0:8}" == "$K4_STATE_PREFIX" && "$ok" == True && "$failed" == 0 ]] || rc=6
  stop_active_jobs
  # key out in the same session whatever happened above (C6); the window state stays if removal failed, so close can run again
  if remove_key; then
    log_event "{\"step\":\"ar011 key out\",\"result\":\"ES and Secret NotFound\"}"
    rm -f "$STATE/window"
  else
    log_event "{\"step\":\"ar011 key out\",\"result\":\"FAILED, window state kept\"}"
    echo "ar011-window: KEY REMOVAL FAILED: run close again or key-out.sh remove by hand" >&2
    exit 6
  fi
  if (( rc != 0 )); then echo "ar011-window: STOP: close ended with problems (final readback not K4): the key is out, open an incident" >&2; exit 6; fi
  log_event "{\"step\":\"ar011 window closed\",\"result\":\"K4 readback ok, key out\"}"
  echo "ar011-window: closed. Key out, K4 readback ok."
}

cmd_close() {
  lock
  [[ -e "$STATE/window" ]] || die "no window open"
  do_close
}

cmd_reap() { # morning run: close an expired window; remove a key that sits without a window
  lock
  if [[ -e "$STATE/window" ]]; then
    local opened elapsed; opened="$(state_get opened_s)"; elapsed=$(( $(now_s) - opened ))
    if (( elapsed > MAX_WINDOW_S )); then
      log_event "{\"step\":\"ar011 reap\",\"result\":\"window older than 4 h ($((elapsed/60)) min): closing\"}" || true
      do_close
    else
      echo "ar011-window: window open for $((elapsed/60)) min, within 4 h: nothing to reap"
    fi
    return 0
  fi
  if $KC -n "$NS" get externalsecret atlas-devtenant-build-key >/dev/null 2>&1 || $KC -n "$NS" get secret atlas-devtenant-build-key >/dev/null 2>&1; then
    log_event "{\"step\":\"ar011 reap\",\"result\":\"build key present without an open window: removing\"}" || true
    stop_active_jobs
    remove_key || { echo "ar011-window: KEY REMOVAL FAILED" >&2; exit 6; }
    log_event "{\"step\":\"ar011 reap\",\"result\":\"key out\"}" || true
    echo "ar011-window: key was present without a window; removed"
  else
    echo "ar011-window: no window and no key: nothing to do"
  fi
}

case "${1:-}" in
  dry) cmd_dry;;
  open) cmd_open;;
  step) shift; cmd_step "$@";;
  close) cmd_close;;
  reap) cmd_reap;;
  *) die "usage: dry | open | step <readback|plan|regrant|cut|link-owners-dry|link-owners> [--expect sha] [--state sha] | close | reap";;
esac
