#!/usr/bin/env bash
# chg-2026-12-14-004 (Larry 070713, AGR-126, route (b) of chg-2026-11-22-005): install WITHOUT marketplace/HACS
#   powercalc  v1.27.1  (replaces on-disk v1.27.0; 37 non-ignored entries not_loaded since HA 2026.12.2)
#   localthings v0.41.0 (new; washer + dryer local API, SmartThings cloud integration stays in parallel, untouched)
#
#   --dry-run                          download, verify, extract, compat check, baseline, PVC tar backup, stage. NO swap/restart.
#   --live                             as above + HA backup (official WS API), swap, ONE restart, gate, auto-rollback.
#   --add-entries <washer-ip> <dryer-ip>
#                                      after a passed --live: create the two LocalThings config entries via the official
#                                      config-flow REST API (host only). Any credential/PSK/CA/token step = abort flow + report.
#   --rollback                         restore powercalc v1.27.0 dir, remove localthings dir + its entries, ONE restart.
#
# Lessons from chg-2026-11-22-005 carried here:
#   L1 noclobber: every re-written file uses >| ; every new file gets a unique name.
#   L2 ERR trap under set -E fires inside $(...): only the main shell may roll back (BASH_SUBSHELL guard), self-tested in dry-run.
#   L3 gate C1 failed on powercalc entities whose SOURCE entity is gone/unavailable: gate on entries loaded + entities whose
#      source is usable, never on the raw entity total.
#   L4 token never in argv (Argus C7): curl reads the header from a process-substitution fd.
# Downloaded content is untrusted: never executed locally, only hashed, parsed (python -I, zipfile) and copied.
# No rm / unlink / find -delete anywhere: leftovers (stage dirs, .old dirs, backups) are kept on purpose (AGR-121).
# RUNBOOK: HA runs from the venv /config/.venv (VIRTUAL_ENV, PATH), root fs is read-only. The venv is rebuilt on every HA
#   image change, so AFTER EVERY HA IMAGE BUMP redo the smartthings-local pre-install + RECORD readback (pin_dependency).
set -Eeuo pipefail
set -o noclobber

CHG="chg-2026-12-14-004"
NS=home-automation
DEPLOY=deploy/home-assistant
CTR=app
CC=/config/custom_components
BAK="/config/custom_components.bak-${CHG}"
HA_BASE="${HA_BASE:-http://172.16.2.237:8123}"
TOKEN_FILE="${HA_TOKEN_FILE:-$HOME/Code/homelab-migration/config/hasskey}"
HACLI="$HOME/Code/homelab-migration/ha-cli.sh"
REPO="$HOME/Code/homelab-migration/vdhinfra"
GATE_SECONDS=600
ENT_GATE_SECONDS=900          # 15-min canary window, poll every 30 s after RUNNING
HA_TARGET_YEAR=2026; HA_TARGET_MONTH=12
MIN_TOTAL_LOADED=144          # 107 loaded today + 37 non-ignored powercalc (Atlas, Argus F4)
MIN_PC_LOADED=37              # non-ignored powercalc entries
WASHER_MAC="50:fd:d5:14:27:e2"; DRYER_MAC="50:fd:d5:17:ec:ed"
# Argus C1: reviewed PyPI wheel, pinned in the staged manifest and pre-installed with --require-hashes before the first flow
STL_PIN="smartthings-local==0.1.27"
STL_WHL="smartthings_local-0.1.27-py3-none-any.whl"
STL_SHA="a144ad7ac92c4f48b454793cab6eff83332d95a1ae0c55a73d74e018dfff802e"

# ---- pinned values, recorded 2026-12-14 from the GitHub release API -------------------------------
# name | repo | tag | asset | sha256 of asset (== GitHub asset digest) | tag commit (lightweight tag) | manifest version | mode
PINS=(
  "powercalc|bramstroker/homeassistant-powercalc|v1.27.1|powercalc.zip|58f29108cdbf1c1a3eeeaa50a49c06f63cd53c908cd7b41ff69a083bac6dea58|5bcd72efcf017fb33ae602557c650172aafa780c|v1.27.1|replace"
  "localthings|mbillow/localthings|v0.41.0|localthings.zip|e39ae5ec94bdc72f9ad6fc2e8e92733fffeab9c8009eb8f9be506f8f2b5b277d|0e85f8a306f67cd14e82cc12dadcf0462d7039f4|0.41.0|new"
)

MODE=""
case "${1:-}" in
  --dry-run) MODE=dry ;;
  --live) MODE=live ;;
  --add-entries) MODE=entries; WASHER_IP="${2:?washer ip}"; DRYER_IP="${3:?dryer ip}"
    for ip in "$WASHER_IP" "$DRYER_IP"; do [[ "$ip" =~ ^172\.16\.[23]\.[0-9]{1,3}$ ]] || { echo "not a CLIENT-VLAN IPv4: $ip" >&2; exit 2; }; done ;;
  --rollback) MODE=rollback ;;
  *) echo "usage: $0 --dry-run | --live | --add-entries <washer-ip> <dryer-ip> | --rollback" >&2; exit 2 ;;
esac

ts()  { date -u +%Y%m%dT%H%M%SZ; }
log() { echo "[$(date -u +%H:%M:%SZ)] $*"; }
die() { echo "FATAL: $*" >&2; exit 1; }
KX()  { (cd "$REPO" && mise exec -- kubectl exec -n "$NS" "$DEPLOY" -c "$CTR" -- env PYTHONDONTWRITEBYTECODE=1 "$@"); }
KXI() { (cd "$REPO" && mise exec -- kubectl exec -i -n "$NS" "$DEPLOY" -c "$CTR" -- env PYTHONDONTWRITEBYTECODE=1 "$@"); }
authhdr() { printf 'Authorization: Bearer %s\n' "$(cat "$TOKEN_FILE")"; }   # builtin printf: token never in argv (L4)
api() { curl -fsS -H @<(authhdr) -H "Content-Type: application/json" "$@"; }

cd "$REPO"
RUN_TS="$(ts)-$$"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/${CHG}.XXXXXX")"
[ -d "$WORK" ] && [ -z "$(ls -A "$WORK")" ] || die "scratch dir not fresh/empty"
log "mode=$MODE chg=$CHG scratch=$WORK run=$RUN_TS"

# ---- live-HA helpers (counts only, no entity names in output) ------------------------------------
ha_started() { api "$HA_BASE/api/states/sensor.uptime" | jq -r .state; }
entries_json() { "$HACLI" ws config_entries/get '{}' 2>/dev/null | jq -c '[.result[]|{id:.entry_id,d:.domain,s:.state,src:.source}]'; }
total_loaded() { jq '[.[]|select(.s=="loaded")]|length' <<<"$1"; }
pc_nonign_ids() { jq -r '.[]|select(.d=="powercalc" and .src!="ignore")|.id' <<<"$1" | sort; }
pc_loaded_ids() { jq -r '.[]|select(.d=="powercalc" and .src!="ignore" and .s=="loaded")|.id' <<<"$1" | sort; }
lt_entry_ids() { jq -r '.[]|select(.d=="localthings")|.id' <<<"$1" | sort; }
st_line() { jq -r '[.[]|select(.d=="smartthings")|"\(.id):\(.s)"]|sort|join(",")' <<<"$1"; }
st_entities() { # smartthings registry entity count + how many have a usable state
  local ids
  ids="$("$HACLI" ws config/entity_registry/list 2>/dev/null | jq -r '.result[]|select(.platform=="smartthings" and .disabled_by==null)|.entity_id')"
  api "$HA_BASE/api/states" | jq -r --arg ids "$ids" '($ids|split("\n")|map(select(length>0))) as $i
    | [.[]|select(.entity_id as $e|$i|index($e))|select(.state!="unavailable")] as $ok | "\($i|length) \($ok|length)"'
}
ELN=0
fetch_errlog() { # Argus C2: non-blind. Returns 1 unless /api/error_log answers HTTP 200 with a non-empty body.
  local code; ELN=$((ELN + 1)); ELF="$WORK/errlog-$ELN.txt"
  code="$(curl -s -o "$ELF" -w '%{http_code}' -H @<(authhdr) "$HA_BASE/api/error_log" || echo 000)"
  [ "$code" = 200 ] && [ -s "$ELF" ] || { log "error_log fetch FAILED (http $code)"; return 1; }
}
err_lines() { grep -c -E ' (ERROR|CRITICAL) ' "$ELF" || true; }
err_loggers() { # sorted unique logger names of ERROR/CRITICAL lines; returns 1 if the log could not be fetched
  fetch_errlog || return 1
  { grep -E ' (ERROR|CRITICAL) ' "$ELF" || true; } | sed -E 's/^[^[]*\[([^]]*)\].*/\1/' | sort -u
}
cc_errors() { # ERROR/CRITICAL lines that mention the components; returns 1 if the log could not be fetched
  fetch_errlog || return 1
  { grep -E ' (ERROR|CRITICAL) ' "$ELF" || true; } | grep -c -i -E 'powercalc|localthings|smartthings_local' || true
}
new_err_classes() { # new_err_classes <baseline file> -> prints new classes; returns 1 if log not fetchable
  local now="$WORK/err_loggers-now-$(date -u +%s)-$RANDOM.txt"   # name fixed BEFORE the call (fix: ELN moved inside err_loggers)
  err_loggers >| "$now" || return 1
  [ -f "$now" ] || return 1
  comm -13 "$1" "$now" || return 1   # a failed compare is a FAIL, never "0 new classes"
}
SRC_PY='
import json
d = json.load(open("/config/.storage/core.config_entries"))
out = {}
for e in d["data"]["entries"]:
    if e.get("domain") == "powercalc":
        s = (e.get("data") or {}).get("entity_id")
        if isinstance(s, str):
            out[e["entry_id"]] = s
print(json.dumps(out))
'
ent_gate() { # L3: read-only; gated = powercalc entities bound to an entry whose source entity exists and is usable
  KX python3 -I -c "$SRC_PY" >| "$WORK/src.json" || return 1
  "$HACLI" ws config/entity_registry/list 2>/dev/null | jq -c '[.result[]|select(.platform=="powercalc")|{e:.entity_id,c:.config_entry_id}]' >| "$WORK/reg.json" || return 1
  api "$HA_BASE/api/states" | jq -c --slurpfile r "$WORK/reg.json" --slurpfile sr "$WORK/src.json" '
    (reduce .[] as $s ({}; .[$s.entity_id]=$s.state)) as $m
    | $sr[0] as $src | $r[0] as $reg
    | def ok($x): ($x != null and $x != "unavailable" and $x != "unknown");
    [$reg[]|select(.c!=null)|. + {s:$src[.c]}] as $bound
    | [$bound[]|select(.s!=null and ok($m[.s]))] as $gated
    | {total:($reg|length), bound:($bound|length), gated:($gated|length),
       gated_ok:([$gated[]|select(ok($m[.e]))]|length), with_value:([$reg[]|select(ok($m[.e]))]|length)}'
}
num() { case "$1" in ''|*[!0-9]*) echo 0 ;; *) echo "$1" ;; esac; }
machine_states() { for e in select.wasmachine select.droger binary_sensor.wasmachine_vermogen binary_sensor.droger_vermogen; do
  printf '%s=%s ' "$e" "$(api "$HA_BASE/api/states/$e" | jq -r .state)"; done; echo; }

gate_running() { # /api/config 200 + RUNNING, 10-min give-up
  local t0=$SECONDS code state
  while [ $((SECONDS - t0)) -lt $GATE_SECONDS ]; do
    code="$(curl -s -o "$WORK/cfg-$t0.json" -w '%{http_code}' -H @<(authhdr) "$HA_BASE/api/config" || true)"
    if [ "$code" = 200 ]; then
      state="$(jq -r .state "$WORK/cfg-$t0.json" 2>/dev/null || true)"
      [ "$state" = RUNNING ] && { log "RUNNING after $((SECONDS - t0))s"; return 0; }
    fi
    sleep 5
  done
  log "RUNNING gate FAILED after ${GATE_SECONDS}s (last http=${code:-none})"; return 1
}
restart_ha() { # returns non-zero if HA did not actually restart (sensor.uptime start stamp unchanged)
  local before after t0=$SECONDS
  before="$(ha_started 2>/dev/null || echo unknown)"
  api -X POST -d '{}' "$HA_BASE/api/services/homeassistant/restart" >/dev/null || log "restart POST returned an error (checking start stamp anyway)"
  sleep 20
  while [ $((SECONDS - t0)) -lt 300 ]; do
    after="$(ha_started 2>/dev/null || echo "")"
    if [ -n "$after" ] && [ "$after" != unknown ] && [ "$after" != unavailable ] && [ "$after" != "$before" ]; then
      log "HA restarted: start stamp $before -> $after"; sleep 5; return 0
    fi
    sleep 5
  done
  log "HA did NOT restart (start stamp still $before)"; return 1
}

TREEHASH_PY='
import hashlib, os, sys
root = sys.argv[1]
out = []
for dp, dn, fn in os.walk(root):
    dn[:] = [d for d in dn if d != "__pycache__"]
    for f in sorted(fn):
        p = os.path.join(dp, f)
        if os.path.islink(p):
            print("SYMLINK", p); sys.exit(3)
        out.append(hashlib.sha256(open(p, "rb").read()).hexdigest() + "  " + os.path.relpath(p, root))
out.sort(key=lambda s: s.split("  ", 1)[1])
print(hashlib.sha256("\n".join(out).encode()).hexdigest(), len(out))
'
tree_local() { python3 -I -c "$TREEHASH_PY" "$1"; }
tree_pod()   { KX python3 -I -c "$TREEHASH_PY" "$1"; }
pod_absent() { ! KX test -e "$1"; }

# ======================================================================================================
# --rollback (standalone, e.g. after --add-entries trouble or a later regression): entries first, then dirs, ONE restart
# ======================================================================================================
restore_dirs() { # shared by auto-rollback and --rollback; set +e context; returns 0 if trees are back to pre-change
  local ok=0
  if KX test -e "$BAK/powercalc.old-$CHG"; then
    KX test -e "$CC/powercalc" && KX mv "$CC/powercalc" "$BAK/powercalc.failed-$CHG-$RUN_TS"
    KX mv "$BAK/powercalc.old-$CHG" "$CC/powercalc"
  fi
  if KX test -e "$CC/localthings"; then KX mv "$CC/localthings" "$BAK/localthings.failed-$CHG-$RUN_TS"; fi
  [ -n "${PRE_PC:-}" ] || PRE_PC="$(KX cat "$BAK/pre_pc.tree" 2>/dev/null || true)"
  [ -n "$PRE_PC" ] || return 1
  [ "$(tree_pod "$CC/powercalc")" = "$PRE_PC" ] || ok=1
  pod_absent "$CC/localthings" || ok=1
  return $ok
}
delete_lt_entries() { local id
  for id in $(lt_entry_ids "$(entries_json)"); do
    api -X DELETE "$HA_BASE/api/config/config_entries/entry/$id" >/dev/null && log "deleted localthings entry (count only)" || log "could not delete a localthings entry"
  done
}
if [ "$MODE" = rollback ]; then
  set +e
  delete_lt_entries
  if restore_dirs; then log "ROLLBACK: powercalc tree == pre-change, localthings dir moved aside"; else log "ROLLBACK FAILED: trees differ; NOT restarting"; exit 1; fi
  restart_ha && gate_running && log "RESULT manual-rollback=PASS" || { log "RESULT manual-rollback restart/gate FAILED"; exit 1; }
  exit 0
fi

# ======================================================================================================
# --add-entries: official config-flow REST API, host only; never a credential step
# ======================================================================================================
add_entry() { # add_entry <label> <ip> <mac>
  local label="$1" ip="$2" mac="$3" fid r typ step eid conn
  r="$(api -X POST -d '{"handler":"localthings","show_advanced_options":false}' "$HA_BASE/api/config/config_entries/flow")"
  fid="$(jq -r .flow_id <<<"$r")"; step="$(jq -r .step_id <<<"$r")"
  # user_reuse = same host-only form, reuses the CA of the 1st entry (localthings config_flow.py:1278/1591)
  case "$step" in user|user_reuse) ;; *) false ;; esac || { api -X DELETE "$HA_BASE/api/config/config_entries/flow/$fid" >/dev/null || true; log "[$label] unexpected first step $step: aborted"; return 1; }
  r="$(api -X POST -d "{\"host\":\"$ip\"}" "$HA_BASE/api/config/config_entries/flow/$fid")"
  typ="$(jq -r .type <<<"$r")"; step="$(jq -r '.step_id // .reason // ""' <<<"$r")"
  if [ "$typ" != create_entry ]; then
    api -X DELETE "$HA_BASE/api/config/config_entries/flow/$fid" >/dev/null 2>&1 || true
    case "$step" in credential|credential_psk|ca_rejected|fallback_ca|psk_owner|psk_peer|legacy_token*)
      log "[$label] REPORT-NOW: appliance refused the certificate / needs credentials (step=$step); flow aborted, nothing stored"; return 2 ;;
    *) log "[$label] flow ended at type=$typ step=$step errors=$(jq -c '.errors // {}' <<<"$r"); flow aborted" ;; esac
    return 1
  fi
  eid="$(jq -r .result.entry_id <<<"$r")"
  conn="$("$HACLI" ws config/device_registry/list 2>/dev/null | jq -r --arg e "$eid" '[.result[]|select(.config_entries|index($e))|.connections[]?|select(.[0]=="mac")|.[1]|ascii_downcase]|unique|join(",")')"
  case ",$conn," in *",$mac,"*) log "[$label] entry created, device MAC matches" ;;
    *) log "[$label] entry created but device MAC (${conn:-none}) != expected; deleting entry"
       api -X DELETE "$HA_BASE/api/config/config_entries/entry/$eid" >/dev/null || true; return 1 ;; esac
  echo "$eid" >> "$WORK/lt_new_ids.txt"
}
RECORD_PY='
import base64, hashlib, importlib.metadata as md, os, sys
want = {}
for line in sys.stdin.read().splitlines():
    parts = line.rsplit(",", 2)
    if len(parts) == 3 and parts[1].startswith("sha256="):
        want[parts[0]] = parts[1][7:]
d = md.distribution("smartthings-local")
print("version", d.version)
bad = 0; n = 0
for path, h in sorted(want.items()):
    f = d.locate_file(path)
    if not os.path.isfile(f):
        bad += 1; print("MISSING", path); continue
    got = base64.urlsafe_b64encode(hashlib.sha256(open(f, "rb").read()).digest()).rstrip(b"=").decode()
    n += 1
    if got != h:
        bad += 1; print("DIFF", path)
print("record_files", len(want), "checked", n, "bad", bad)
sys.exit(1 if bad or d.version != "0.1.27" else 0)
'
pin_dependency() { # Argus C1(b,c): reviewed wheel, hash-required, PyPI only; read back version + every RECORD hash
  local W="$WORK/wheel" req
  mkdir "$W"
  curl -fsSL --proto '=https' --proto-redir '=https' -o "$W/$STL_WHL" \
    "$(curl -fsS https://pypi.org/pypi/smartthings-local/0.1.27/json | jq -r --arg f "$STL_WHL" '.urls[]|select(.filename==$f)|.url')"
  [ "$(shasum -a 256 "$W/$STL_WHL" | cut -d' ' -f1)" = "$STL_SHA" ] || die "C1: local wheel hash != reviewed"
  python3 -I -c 'import zipfile,sys;z=zipfile.ZipFile(sys.argv[1]);print(z.read("smartthings_local-0.1.27.dist-info/RECORD").decode())' "$W/$STL_WHL" >| "$W/RECORD"
  req="/tmp/$CHG-req-$RUN_TS.txt"   # pod /tmp, not /config
  printf '%s --hash=sha256:%s\n' "$STL_PIN" "$STL_SHA" | KXI sh -c "set -C; cat > '$req'"
  KX env -u UV_EXTRA_INDEX_URL -u PIP_EXTRA_INDEX_URL uv pip install --python /config/.venv/bin/python --no-deps --require-hashes \
    --index-url https://pypi.org/simple -r "$req" 2>&1 | sed 's/^/[C1 uv] /'
  KXI /config/.venv/bin/python -I -c "$RECORD_PY" < "$W/RECORD" | sed 's/^/[C1 readback] /' || die "C1: installed smartthings-local != reviewed wheel"
}
if [ "$MODE" = entries ]; then
  KX test -e "$CC/localthings" || die "localthings not installed (run --live first)"
  [ "$(KX python3 -I -c 'import json;print(json.load(open("/config/custom_components/localthings/manifest.json"))["requirements"])')" = "['cbor2>=5.4.6', '$STL_PIN']" ] \
    || die "C1: live localthings manifest is not pinned to $STL_PIN"
  EJ0="$(entries_json)"
  [ "$(lt_entry_ids "$EJ0" | grep -c . || true)" = 0 ] || die "localthings entries already exist; resolve by hand"
  err_loggers >| "$WORK/err_loggers0.txt" || die "C2: error log not fetchable; refusing a blind gate"
  [ "$(err_lines)" -gt 0 ] || die "C2: baseline log has 0 ERROR/CRITICAL lines: blind"
  log "baseline ERROR/CRITICAL lines $(err_lines), logger classes $(grep -c . "$WORK/err_loggers0.txt" || true)"
  pin_dependency
  log "machines before: $(machine_states)"
  ST0="$(st_line "$EJ0")"; read -r STN0 STOK0 <<<"$(st_entities || echo "0 0")"
  log "smartthings before: entries=$ST0 entities=$STN0 usable=$STOK0"
  rc=0
  trap '[ "${LT_PASS:-0}" = 1 ] || delete_lt_entries' EXIT   # Argus D1: any exit before PASS removes the entries
  add_entry washer "$WASHER_IP" "$WASHER_MAC" || rc=$?
  if [ "$rc" != 2 ]; then add_entry dryer "$DRYER_IP" "$DRYER_MAC" || rc=$?; fi   # certificate refused -> stop at once
  sleep 60
  EJ1="$(entries_json)"
  log "localthings entries: $(jq -r '[.[]|select(.d=="localthings")|.s]|group_by(.)|map("\(.[0])=\(length)")|join(",")' <<<"$EJ1")"
  ltn="$("$HACLI" ws config/entity_registry/list 2>/dev/null | jq -r '[.result[]|select(.platform=="localthings" and .disabled_by==null)|.entity_id]|join("\n")')"
  log "localthings entities: total=$(grep -c . <<<"$ltn" || true) usable=$(api "$HA_BASE/api/states" | jq -r --arg ids "$ltn" '($ids|split("\n")) as $i|[.[]|select(.entity_id as $e|$i|index($e))|select(.state!="unavailable")]|length')"
  read -r STN1 STOK1 <<<"$(st_entities || echo "-1 -1")"
  log "smartthings after: entries=$(st_line "$EJ1") entities=$STN1 usable=$STOK1 (must equal before)"
  [ "$(st_line "$EJ1")" = "$ST0" ] && [ "$STN1" = "$STN0" ] && [ "$STOK1" -ge "$STOK0" ] || { log "SmartThings changed"; rc=1; }
  [ "$(jq '[.[]|select(.d=="localthings" and .s=="loaded")]|length' <<<"$EJ1")" = 2 ] || rc=1
  [ "$(grep -c . <<<"$ltn" || true)" -gt 0 ] || rc=1
  if NEWCLS="$(new_err_classes "$WORK/err_loggers0.txt")"; then   # Argus C3
    log "new ERROR/CRITICAL logger classes: $(grep -c . <<<"$NEWCLS" || true) [$(tr '\n' ' ' <<<"$NEWCLS")]"; [ -z "$NEWCLS" ] || rc=1
  else log "C2: error log not fetchable -> FAIL"; rc=1; fi
  if E1="$(cc_errors)"; then log "ERROR lines mentioning localthings|smartthings_local|powercalc: $E1"; [ "$E1" = 0 ] || rc=1; else rc=1; fi
  log "machines after: $(machine_states)"
  if [ "$rc" != 0 ]; then   # Argus C3: auto-rollback of the entries; dir stays (--live passed)
    delete_lt_entries; sleep 10
    log "after entry rollback: localthings entries=$(lt_entry_ids "$(entries_json)" | grep -c . || true); smartthings=$(st_line "$(entries_json)")"
  fi
  if [ "$rc" = 0 ]; then LT_PASS=1; fi   # D1: only a full pass (both loaded, no new error types, SmartThings unchanged) keeps them
  log "RESULT add-entries=$(case $rc in (0) echo PASS ;; (2) echo STOP-CERT-REFUSED ;; (*) echo FAIL ;; esac) (no machine command sent; remote-start rewiring is a separate, approved step)"
  exit $rc
fi

# ======================================================================================================
# --dry-run / --live : 1. download + verify + extract + manifest check (local scratch, never executed)
# ======================================================================================================
EXTRACT_PY='
import json, os, sys, zipfile
zpath, dest, domain, version = sys.argv[1:5]
dest = os.path.realpath(dest)
z = zipfile.ZipFile(zpath)
n = 0
for i in z.infolist():
    name = i.filename
    if name.startswith("/") or ".." in name.replace("\\", "/").split("/") or "\\" in name or ":" in name.split("/")[0]:
        sys.exit("path traversal guard: " + name)
    if (i.external_attr >> 16) & 0o170000 == 0o120000:
        sys.exit("symlink entry refused: " + name)
    target = os.path.realpath(os.path.join(dest, name))
    if target != dest and not target.startswith(dest + os.sep):
        sys.exit("escapes dest: " + name)
    if i.is_dir():
        os.makedirs(target, exist_ok=True)
    else:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "xb") as fh:
            fh.write(z.read(i))
        n += 1
m = json.load(open(os.path.join(dest, "manifest.json")))
if m.get("domain") != domain:
    sys.exit("manifest domain %r != %r" % (m.get("domain"), domain))
if m.get("version") != version:
    sys.exit("manifest version %r != %r" % (m.get("version"), version))
print("extracted", n, "files; manifest domain=%s version=%s requirements=%s" % (m["domain"], m["version"], m.get("requirements")))
'
HACS_PY='
import json, sys
need = tuple(int(x) for x in json.load(open(sys.argv[1])).get("homeassistant", "0").split(".")[:2])
tgt = (int(sys.argv[2]), int(sys.argv[3]))
print("hacs.json homeassistant min =", ".".join(map(str, need)), "target", sys.argv[2] + "." + sys.argv[3])
sys.exit(0 if need <= tgt else 1)
'
for pin in "${PINS[@]}"; do
  IFS='|' read -r NAME REPOSLUG TAG ASSET SHA COMMIT MVER PMODE <<<"$pin"
  D="$WORK/$NAME"; mkdir -p "$D/dl" "$D/x"
  gh api "repos/$REPOSLUG/releases/tags/$TAG" >| "$D/release.json"
  [ "$(jq -r '.draft,.prerelease' "$D/release.json" | tr '\n' ' ')" = "false false " ] || die "[$NAME] release is draft/prerelease"
  PUB="$(jq -r .published_at "$D/release.json")"
  age_h=$(( ( $(date -u +%s) - $(date -u -j -f '%Y-%m-%dT%H:%M:%SZ' "$PUB" +%s) ) / 3600 ))
  [ "$age_h" -ge 48 ] || die "[$NAME] two-day rule: published $PUB, only ${age_h}h old"
  URL="$(jq -r --arg a "$ASSET" '.assets[]|select(.name==$a)|.browser_download_url' "$D/release.json")"
  case "$URL" in "https://github.com/$REPOSLUG/releases/download/$TAG/$ASSET") ;; *) die "[$NAME] unexpected asset URL" ;; esac
  log "[$NAME] $REPOSLUG $TAG published $PUB (${age_h}h) -> curl $ASSET"
  curl -fsSL --proto '=https' --proto-redir '=https' -o "$D/dl/$ASSET" "$URL"
  got="$(shasum -a 256 "$D/dl/$ASSET" | cut -d' ' -f1)"
  [ "$got" = "$SHA" ] || die "[$NAME] sha256 mismatch: got $got pinned $SHA"
  api_digest="$(jq -r --arg a "$ASSET" '.assets[]|select(.name==$a)|.digest' "$D/release.json")"
  [ "$api_digest" = "sha256:$SHA" ] || die "[$NAME] GitHub asset digest $api_digest != pinned"
  gh api "repos/$REPOSLUG/git/ref/tags/$TAG" >| "$D/tagref.json"
  [ "$(jq -r .object.type "$D/tagref.json")" = commit ] || die "[$NAME] tag object is not a commit (annotated?) - re-pin by hand"
  [ "$(jq -r .object.sha "$D/tagref.json")" = "$COMMIT" ] || die "[$NAME] tag $TAG moved, pinned $COMMIT"
  log "[$NAME] sha256 $got == pin == GitHub asset digest; tag commit $COMMIT OK"
  python3 -I -c "$EXTRACT_PY" "$D/dl/$ASSET" "$D/x" "$NAME" "$MVER" | sed "s/^/[$NAME] /"
  gh api "repos/$REPOSLUG/contents/hacs.json?ref=$TAG" --jq .content | base64 -d >| "$D/hacs.json"
  python3 -I -c "$HACS_PY" "$D/hacs.json" "$HA_TARGET_YEAR" "$HA_TARGET_MONTH" | sed "s/^/[$NAME] /" \
    || die "[$NAME] hacs.json requires newer HA than $HA_TARGET_YEAR.$HA_TARGET_MONTH"
  if [ "$NAME" = localthings ]; then   # Argus C1(a)
    log "[$NAME] release tree hash $(tree_local "$D/x")"
    python3 -I -c '
import json, sys
p, old, new = sys.argv[1:4]
m = json.load(open(p))
req = m["requirements"]
if old not in req: sys.exit("requirement %r not found: %r" % (old, req))
m["requirements"] = [new if r == old else r for r in req]
open(p, "w").write(json.dumps(m, indent=2) + "\n")
print("manifest requirements %r -> %r" % (req, m["requirements"]))
' "$D/x/manifest.json" "smartthings-local>=0.1.25" "$STL_PIN" | sed "s/^/[$NAME] C1 /"
  fi
  tree_local "$D/x" >| "$D/treehash"
  log "[$NAME] tree hash to stage $(cat "$D/treehash")"
done

# ---- 2. baseline ---------------------------------------------------------------------------------
HA_VER="$(api "$HA_BASE/api/config" | jq -r .version)"
case "$HA_VER" in "$HA_TARGET_YEAR.$HA_TARGET_MONTH".*) log "live HA $HA_VER" ;; *) die "HA is $HA_VER, expected $HA_TARGET_YEAR.$HA_TARGET_MONTH.x" ;; esac
EJ0="$(entries_json)"
TL0="$(total_loaded "$EJ0")"; pc_nonign_ids "$EJ0" >| "$WORK/pc_nonign0.txt"
log "baseline: entries loaded=$TL0 powercalc non-ignored=$(wc -l < "$WORK/pc_nonign0.txt" | tr -d ' ') of which loaded=$(pc_loaded_ids "$EJ0" | grep -c . || true) localthings entries=$(lt_entry_ids "$EJ0" | grep -c . || true)"
[ "$(lt_entry_ids "$EJ0" | grep -c . || true)" = 0 ] || die "localthings entries already exist"
ST0="$(st_line "$EJ0")"; read -r STN0 STOK0 <<<"$(st_entities || echo "0 0")"
log "baseline smartthings: entries=$ST0 entities=$STN0 usable=$STOK0"
err_loggers >| "$WORK/err_loggers0.txt" || die "C2: error log not fetchable; refusing a blind gate"
[ "$(err_lines)" -gt 0 ] || die "C2: baseline log has 0 ERROR/CRITICAL lines (known non-empty): regex or fetch is blind"
log "baseline ERROR/CRITICAL lines $(err_lines), logger classes $(grep -c . "$WORK/err_loggers0.txt" || true)"
log "baseline machines: $(machine_states)"
HASTART0="$(ha_started)"; log "baseline HA start: $HASTART0"
OLDV_PC="$(KX python3 -I -c 'import json;print(json.load(open("/config/custom_components/powercalc/manifest.json"))["version"])')"
log "on disk now: powercalc $OLDV_PC; localthings dir present=$(KX test -e "$CC/localthings" && echo yes || echo no)"
pod_absent "$CC/localthings" || die "$CC/localthings already exists"

# ---- 3. PVC tar backup of powercalc + verify -----------------------------------------------------
KX mkdir -p "$BAK"
BTAR="$BAK/custom_components-$RUN_TS.tar"
KX tar -C "$CC" -cf "$BTAR" powercalc
PRE_PC="$(tree_pod "$CC/powercalc")"; log "[backup] live powercalc tree: $PRE_PC"
VER="$BAK/verify-$RUN_TS"; KX mkdir "$VER"; KX tar -C "$VER" -xf "$BTAR"
[ "$(tree_pod "$VER/powercalc")" = "$PRE_PC" ] || die "backup verify failed (powercalc)"
if KX test -e "$BAK/pre_pc.tree"; then [ "$(KX cat "$BAK/pre_pc.tree")" = "$PRE_PC" ] || die "recorded pre-change tree differs from live (earlier run?)"
else printf '%s\n' "$PRE_PC" | KXI sh -c "set -C; cat > '$BAK/pre_pc.tree'"; fi
log "backup verified: $BTAR (extract hash == live hash)"

# ---- 4. stage on the PVC (hidden dir, same filesystem, not scanned by HA) ------------------------
STAGE="/config/.cc-stage-$CHG-$RUN_TS"
KX mkdir "$STAGE"
for pin in "${PINS[@]}"; do
  IFS='|' read -r NAME _ _ _ _ _ _ _ <<<"$pin"
  KX mkdir "$STAGE/$NAME"
  (cd "$WORK/$NAME/x" && COPYFILE_DISABLE=1 tar -cf - .) | KXI tar -C "$STAGE/$NAME" --no-same-owner -xf -
  [ "$(cat "$WORK/$NAME/treehash")" = "$(tree_pod "$STAGE/$NAME")" ] || die "[$NAME] staged tree differs from verified extract"
  log "[$NAME] staged + verified at $STAGE/$NAME"
done

if [ "$MODE" = dry ]; then
  # L2 self-test: poll body under the live trap regime; forced failure in $(...) must not reach the main-shell handler
  selftest_err() { [ "${BASH_SUBSHELL:-0}" = 0 ] || exit 1; log "SELFTEST: ERR reached the main shell"; exit 1; }
  trap selftest_err ERR
  for i in 1 2 3; do
    GJ1="$(ent_gate || true)"; EJ1="$(entries_json || true)"
    pc_loaded_ids "${EJ1:-[]}" >| "$WORK/pc_loaded1.txt" || true
    err_loggers >| "$WORK/err_loggers1.txt" || true
    log "SELFTEST poll $i: ent=${GJ1:-none} pc_loaded=$(wc -l < "$WORK/pc_loaded1.txt" | tr -d ' ') total_loaded=$(total_loaded "${EJ1:-[]}") logger_classes=$(grep -c . "$WORK/err_loggers1.txt" || true)"
  done
  x="$(false; echo unreachable)" || true
  case "$x" in *SELFTEST*|*unreachable*) log "SELFTEST FAIL: subshell ran the handler or continued"; exit 1 ;; esac
  ST_HITS=0
  selftest_err() { if [ "${BASH_SUBSHELL:-0}" = 0 ]; then ST_HITS=$((ST_HITS + 1)); return 0; fi; exit 1; }
  set +e; { false; } | cat >/dev/null; set -e
  [ "$ST_HITS" = 1 ] || { log "SELFTEST FAIL: expected main-shell handler once, got $ST_HITS"; exit 1; }
  trap - ERR
  log "SELFTEST ok (subshell isolation + single main-shell hit)"
  log "DRY-RUN complete: no HA backup, no swap, no restart. Staged: $STAGE  PVC backup: $BTAR"
  log "RESULT dry-run=PASS"; exit 0
fi

# ---- 5. live: HA backup via official WS API, then swap, ONE restart, canary, auto-rollback ---------
"$HACLI" ws backup/info 2>/dev/null | jq -r '[.result.backups[].backup_id]|sort|.[]' >| "$WORK/bk0.txt"
"$HACLI" ws backup/generate_with_automatic_settings 2>/dev/null | jq -e '.success' >/dev/null || die "HA backup could not be started"
NEWBK=""; t0=$SECONDS
while [ $((SECONDS - t0)) -lt 900 ]; do
  sleep 20
  "$HACLI" ws backup/info 2>/dev/null >| "$WORK/bk1.json" || continue
  NEWBK="$(jq -r '.result.backups[].backup_id' "$WORK/bk1.json" | sort | comm -13 "$WORK/bk0.txt" - | head -1)"
  [ -n "$NEWBK" ] && [ "$(jq -r '.result.state' "$WORK/bk1.json")" = idle ] && break
done
[ -n "$NEWBK" ] || die "no new HA backup within 15 min; nothing swapped"
log "HA backup $NEWBK agents=$(jq -c --arg b "$NEWBK" '.result.backups[]|select(.backup_id==$b)|.agents|keys' "$WORK/bk1.json") agent_errors=$(jq -c '.result.agent_errors' "$WORK/bk1.json")"

ROLLED=0; LIVE_OK=0; SWAP_STARTED=0; RESTART_ISSUED=0
rollback() {
  [ "${BASH_SUBSHELL:-0}" = 0 ] || exit 1   # L2: only the main shell (bash 3.2 has no BASHPID)
  set +e; trap - ERR
  [ "$ROLLED" = 0 ] || return 0; ROLLED=1
  log "ROLLBACK: restoring powercalc v1.27.0 dir, moving localthings dir aside"
  delete_lt_entries
  if restore_dirs; then log "ROLLBACK: trees back to pre-change"; else log "ROLLBACK FAILED: trees differ; NOT restarting. Backups: $BTAR, HA $NEWBK"; log "RESULT rolled-back-FAILED"; exit 1; fi
  if [ "$RESTART_ISSUED" = 1 ]; then restart_ha; gate_running || log "ROLLBACK RUNNING gate FAILED - manual action; HA backup $NEWBK"
  else log "ROLLBACK: HA never restarted, no restart needed"; fi
  log "RESULT rolled-back"; exit 1
}
on_exit() { local rc=$?; if [ "$SWAP_STARTED" = 1 ] && [ "$LIVE_OK" = 0 ] && [ "$ROLLED" = 0 ]; then rollback; fi; exit "$rc"; }

KX test -e "$BAK/powercalc.old-$CHG" && die "$BAK/powercalc.old-$CHG exists (earlier live run); resolve by hand"
SWAP_STARTED=1; trap rollback ERR; trap on_exit EXIT
KX mv "$CC/powercalc" "$BAK/powercalc.old-$CHG"; KX mv "$STAGE/powercalc" "$CC/powercalc"; log "[powercalc] swapped"
KX mv "$STAGE/localthings" "$CC/localthings"; log "[localthings] placed (new)"
RESTART_ISSUED=1; restart_ha || rollback
gate_running || rollback

log "canary: polling every 30s up to ${ENT_GATE_SECONDS}s"
t1=$SECONDS; fail=1; green_since=""
while :; do
  EJ1="$(entries_json || true)"; [ -n "$EJ1" ] || EJ1='[]'
  TL1="$(num "$(total_loaded "$EJ1")")"
  pc_loaded_ids "$EJ1" >| "$WORK/pc_loaded1.txt" || true
  PCL1="$(grep -c . "$WORK/pc_loaded1.txt" || true)"
  set_ok=0; cmp -s "$WORK/pc_nonign0.txt" "$WORK/pc_loaded1.txt" && set_ok=1
  GJ1="$(ent_gate || true)"; [ -n "$GJ1" ] || GJ1='{}'
  G=$(num "$(jq -r .gated <<<"$GJ1" 2>/dev/null)"); GO=$(num "$(jq -r .gated_ok <<<"$GJ1" 2>/dev/null)")
  ok=0; [ "$set_ok" = 1 ] && [ "$PCL1" -ge "$MIN_PC_LOADED" ] && [ "$TL1" -ge "$MIN_TOTAL_LOADED" ] && [ "$TL1" -ge $((TL0 + MIN_PC_LOADED)) ] && [ "$G" -gt 0 ] && [ "$GO" = "$G" ] && ok=1
  log "canary t=$((SECONDS - t1))s total_loaded=$TL1 pc_loaded=$PCL1 all_nonignored_loaded=$set_ok ent=$GJ1 ok=$ok"
  if [ "$ok" = 1 ]; then [ -n "$green_since" ] || green_since=$SECONDS; else green_since=""; fi   # Argus C4: reset on any red
  if [ -n "$green_since" ] && [ $((SECONDS - green_since)) -ge 300 ]; then fail=0; log "canary green continuously $((SECONDS - green_since))s"; break; fi
  [ $((SECONDS - t1)) -lt "$ENT_GATE_SECONDS" ] || break
  sleep 30
done
cc="$(api -X POST -d '{}' "$HA_BASE/api/config/core/check_config" | jq -r .result)" || cc=error
log "check_config: $cc"; [ "$cc" = valid ] || fail=1
LTM="$("$HACLI" ws manifest/get '{"integration":"localthings"}' 2>/dev/null | jq -r '.result.version // "none"')"
log "localthings manifest seen by HA loader: $LTM"; [ "$LTM" = 0.41.0 ] || fail=1
EJ2="$(entries_json || echo "[]")"; read -r STN1 STOK1 <<<"$(st_entities || echo "-1 -1")"
log "smartthings after: entries=$(st_line "$EJ2") entities=$STN1 usable=$STOK1 (before $ST0 / $STN0 / $STOK0)"
{ [ "$(st_line "$EJ2")" = "$ST0" ] && [ "$STN1" = "$STN0" ] && [ "$STOK1" -ge "$STOK0" ]; } || { log "SmartThings changed"; fail=1; }
if NEWCLS="$(new_err_classes "$WORK/err_loggers0.txt")"; then
  log "new ERROR/CRITICAL logger classes since restart: $(grep -c . <<<"$NEWCLS" || true) [$(tr '\n' ' ' <<<"$NEWCLS")]"
  [ -z "$NEWCLS" ] || fail=1
else log "C2: error log not fetchable after restart -> FAIL"; fail=1; fi
if E1="$(cc_errors)"; then log "ERROR lines mentioning powercalc|localthings: $E1"; [ "$E1" = 0 ] || fail=1
else log "C2: error log not fetchable -> FAIL"; fail=1; fi
log "machines: $(machine_states)"
log "on disk now: powercalc $(KX python3 -I -c 'import json;print(json.load(open("/config/custom_components/powercalc/manifest.json"))["version"])'), localthings $(KX python3 -I -c 'import json;print(json.load(open("/config/custom_components/localthings/manifest.json"))["version"])')"
[ "$fail" = 0 ] || rollback
LIVE_OK=1; trap - ERR EXIT
log "RESULT live=PASS (old powercalc at $BAK/powercalc.old-$CHG; PVC tar $BTAR; HA backup $NEWBK; stage leftovers $STAGE). Next: --add-entries after fixed leases."
