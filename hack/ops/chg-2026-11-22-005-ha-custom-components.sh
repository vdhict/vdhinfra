#!/usr/bin/env bash
# chg-2026-11-22-005 (tsk-2026-11-22-101, team choice b): install the HACS custom integrations
# powercalc v1.27.0 and flightradar24 v2.6.0 WITHOUT HACS (no HACS install, no admin account, no user change).
#
#   --dry-run   download, verify, extract, compat check, backup, stage on the PVC, baseline readback.
#               NO swap, NO restart.
#   (no flag)   as above, then swap per component, restart HA, gate, readback, auto-rollback on failure.
#
# Downloaded content is untrusted: it is never executed, only hashed, parsed (python -I) and copied.
# No rm / unlink / find -delete anywhere: leftovers (stage dirs, .old dirs, backups) are kept on purpose.
set -Eeuo pipefail
set -o noclobber

CHG="chg-2026-11-22-005"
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
ENT_GATE_SECONDS=900   # C1: entity/entry gate, poll every 30 s after RUNNING
HA_TARGET_YEAR=2026; HA_TARGET_MONTH=11   # HA 2026.11.x running

# ---- pinned values, recorded 2026-11-22 from the GitHub release API ------------------------------
# name | repo | tag | asset | sha256 of asset (GitHub release asset digest == local hash) | tag commit
PINS=(
  "powercalc|bramstroker/homeassistant-powercalc|v1.27.0|powercalc.zip|6ed15a34e2eb4ab776a2ed5f48afdece1fa74a30badf54044e74e93b75376cb3|ae00fbf404fac08fb7ec3e2083136d0be4517bc0"
  "flightradar24|AlexandrErohin/home-assistant-flightradar24|v2.6.0|flightradar24.zip|c61f574052ac21f2f0129c50adc4dc969a737f74979efb938917767df1a86721|8df82f5d4b35eaa4abb2dc769a221e6203c5226d"
)

DRY=0
case "${1:-}" in
  --dry-run) DRY=1 ;;
  "") ;;
  *) echo "usage: $0 [--dry-run]" >&2; exit 2 ;;
esac

ts()  { date -u +%Y%m%dT%H%MZ; }
log() { echo "[$(date -u +%H:%M:%SZ)] $*"; }
die() { echo "FATAL: $*" >&2; exit 1; }
KX()  { (cd "$REPO" && mise exec -- kubectl exec -n "$NS" "$DEPLOY" -c "$CTR" -- "$@"); }
KXI() { (cd "$REPO" && mise exec -- kubectl exec -i -n "$NS" "$DEPLOY" -c "$CTR" -- "$@"); }
tok() { cat "$TOKEN_FILE"; }
api() { curl -fsS -H "Authorization: Bearer $(tok)" -H "Content-Type: application/json" "$@"; }

cd "$REPO"
RUN_TS="$(ts)-$$"
MAIN_PID=$$
WORK="$(mktemp -d "${TMPDIR:-/tmp}/${CHG}.XXXXXX")"
[ -d "$WORK" ] && [ -z "$(ls -A "$WORK")" ] || die "scratch dir not fresh/empty"
log "mode=$([ $DRY = 1 ] && echo DRY-RUN || echo LIVE) chg=$CHG scratch=$WORK run=$RUN_TS"

# ---- tree-hash helper (same code runs locally and in the pod) -----------------------------------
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
        h = hashlib.sha256(open(p, "rb").read()).hexdigest()
        out.append(h + "  " + os.path.relpath(p, root))
out.sort(key=lambda s: s.split("  ", 1)[1])
body = "\n".join(out)
print(hashlib.sha256(body.encode()).hexdigest(), len(out))
'
tree_local() { python3 -I -c "$TREEHASH_PY" "$1"; }
tree_pod()   { KX python3 -I -c "$TREEHASH_PY" "$1"; }

# ---- 1. download + verify + extract + manifest check ---------------------------------------------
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
print("extracted", n, "files; manifest domain=%s version=%s" % (m["domain"], m["version"]))
'
HACS_PY='
import json, sys
need = tuple(int(x) for x in json.load(open(sys.argv[1])).get("homeassistant", "0").split(".")[:2])
tgt = (int(sys.argv[2]), int(sys.argv[3]))
print("hacs.json homeassistant min =", ".".join(map(str, need)), "target", sys.argv[2] + "." + sys.argv[3])
sys.exit(0 if need <= tgt else 1)
'

for pin in "${PINS[@]}"; do
  IFS='|' read -r NAME REPOSLUG TAG ASSET SHA COMMIT <<<"$pin"
  D="$WORK/$NAME"; mkdir -p "$D/dl" "$D/x"
  log "[$NAME] download $REPOSLUG $TAG $ASSET"
  gh release download "$TAG" -R "$REPOSLUG" -p "$ASSET" -D "$D/dl"
  got="$(shasum -a 256 "$D/dl/$ASSET" | cut -d' ' -f1)"
  [ "$got" = "$SHA" ] || die "[$NAME] sha256 mismatch: got $got pinned $SHA"
  log "[$NAME] sha256 OK $got"
  api_digest="$(gh api "repos/$REPOSLUG/releases/tags/$TAG" --jq ".assets[]|select(.name==\"$ASSET\")|.digest")"
  [ "$api_digest" = "sha256:$SHA" ] || die "[$NAME] GitHub asset digest $api_digest != pinned"
  api_commit="$(gh api "repos/$REPOSLUG/git/ref/tags/$TAG" --jq '.object.sha')"
  api_type="$(gh api "repos/$REPOSLUG/git/ref/tags/$TAG" --jq '.object.type')"
  [ "$api_type" = commit ] || die "[$NAME] tag object type $api_type (annotated?) - re-pin by hand"
  [ "$api_commit" = "$COMMIT" ] || die "[$NAME] tag $TAG now points at $api_commit, pinned $COMMIT"
  log "[$NAME] GitHub asset digest + tag commit $COMMIT OK"
  python3 -I -c "$EXTRACT_PY" "$D/dl/$ASSET" "$D/x" "$NAME" "$TAG" | sed "s/^/[$NAME] /"
  # compatibility with HA 2026.11 (hacs.json minimum) + release-note record
  gh api "repos/$REPOSLUG/contents/hacs.json?ref=$TAG" --jq .content | base64 -d > "$D/hacs.json"
  python3 -I -c "$HACS_PY" "$D/hacs.json" "$HA_TARGET_YEAR" "$HA_TARGET_MONTH" | sed "s/^/[$NAME] /" \
    || die "[$NAME] hacs.json requires newer HA than $HA_TARGET_YEAR.$HA_TARGET_MONTH"
  gh api "repos/$REPOSLUG/releases/tags/$TAG" --jq .body | grep -i -E 'home ?assistant|2026\.|breaking|python|requires' | head -5 | sed "s/^/[$NAME] release-note: /" || true
  log "[$NAME] manifest requirements: $(python3 -I -c 'import json,sys;print(json.load(open(sys.argv[1])).get("requirements"))' "$D/x/manifest.json")"
  read -r TH TN <<<"$(tree_local "$D/x")"
  echo "$TH $TN" > "$D/treehash"
  log "[$NAME] local tree hash $TH ($TN files)"
done

# ---- 2. baseline from live HA ---------------------------------------------------------------------
HA_VER="$(api "$HA_BASE/api/config" | jq -r '.version')"
log "live HA version: $HA_VER"
case "$HA_VER" in "$HA_TARGET_YEAR.$HA_TARGET_MONTH".*) ;; *) die "HA is $HA_VER, expected $HA_TARGET_YEAR.$HA_TARGET_MONTH.x" ;; esac

entries() { # entries <domain>  -> "title:state" lines
  "$HACLI" ws config_entries/get "{\"domain\":\"$1\"}" | jq -r '.result[]|"\(.title):\(.state)"'
}
pc_counts() { # powercalc entities: total ok bad
  local ids
  ids="$("$HACLI" ws config/entity_registry/list | jq -r '.result[]|select(.platform=="powercalc")|.entity_id')"
  api "$HA_BASE/api/states" | jq -r --arg ids "$ids" '
    ($ids|split("\n")|map(select(length>0))) as $i
    | [.[]|select(.entity_id as $e|$i|index($e))] as $s
    | "\($i|length) \([$s[]|select(.state!="unavailable" and .state!="unknown")]|length) \($i|length - ([$s[]|select(.state!="unavailable" and .state!="unknown")]|length))"'
}
cc_errors() { # C2: case-insensitive ERROR lines mentioning powercalc|flightradar24 (blind-spot fix: not limited to logger-name forms)
  api "$HA_BASE/api/error_log" | grep -i -E ' error ' | grep -c -i -E 'powercalc|flightradar24' || true
}
cc_errors_by_logger() { # counts only, no entity names
  api "$HA_BASE/api/error_log" | grep -i -E ' error ' | grep -i -E 'powercalc|flightradar24' \
    | sed -E 's/^[^[]*\[([^]]*)\].*/\1/' | sort | uniq -c | sort -rn | head -8 || true
}
ha_started() { api "$HA_BASE/api/states/sensor.uptime" | jq -r .state; }  # HA start timestamp (changes on every HA restart)
loaded_ids() { "$HACLI" ws config_entries/get "{\"domain\":\"$1\"}" | jq -r '.result[]|select(.state=="loaded")|.entry_id' | sort; }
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
ent_gate() { # A1: recompute the gated set on EVERY call. Prints one JSON line (counts only, no entity names).
  # gated = powercalc entity bound to an entry whose source entity (core.config_entries data.entity_id) exists and is not unavailable/unknown
  KX python3 -I -c "$SRC_PY" >| "$WORK/src.json" || return 1
  "$HACLI" ws config/entity_registry/list | jq -c '[.result[]|select(.platform=="powercalc")|{e:.entity_id,c:.config_entry_id}]' >| "$WORK/reg.json" || return 1
  api "$HA_BASE/api/states" | jq -c --slurpfile r "$WORK/reg.json" --slurpfile sr "$WORK/src.json" '
    (reduce .[] as $s ({}; .[$s.entity_id]=$s.state)) as $m
    | $sr[0] as $src | $r[0] as $reg
    | def ok($x): ($x != null and $x != "unavailable" and $x != "unknown");
      def dom: split(".")[0];
      def cnt: group_by(.)|map({key:.[0],value:length})|from_entries;
    [$reg[]|select(.c!=null)|. + {s:$src[.c]}] as $bound
    | [$bound[]|select(.s==null)] as $nosrc
    | [$bound[]|select(.s!=null and $m[.s]==null)] as $miss
    | [$bound[]|select(.s!=null and $m[.s]!=null and ($m[.s]=="unavailable" or $m[.s]=="unknown"))] as $una
    | [$bound[]|select(.s!=null and ok($m[.s]))] as $gated
    | {total:($reg|length), bound:($bound|length), gated:($gated|length),
       gated_ok:([$gated[]|select(ok($m[.e]))]|length),
       with_value:([$reg[]|select(ok($m[.e]))]|length),
       nosrc:($nosrc|length),
       excl_missing:([$miss[]|.s|dom]|cnt), excl_unavail:([$una[]|.s|dom]|cnt)}'
}
EJ='{}'
gfield() { jq -r ".$2" <<<"$1"; }
gate_eval() { # gate_eval <json>  -> sets G_* ; returns 0 if numeric gate (A1+A2) holds
  local j="$1"
  G_GATED="$(gfield "$j" gated 2>/dev/null || echo 0)"; G_OK="$(gfield "$j" gated_ok 2>/dev/null || echo 0)"; G_WV="$(gfield "$j" with_value 2>/dev/null || echo 0)"
  case "$G_GATED" in ''|*[!0-9]*) G_GATED=0 ;; esac; case "$G_OK" in ''|*[!0-9]*) G_OK=0 ;; esac; case "$G_WV" in ''|*[!0-9]*) G_WV=0 ;; esac
  [ "$G_OK" = "$G_GATED" ] && [ "$G_GATED" -ge 58 ] && [ "$G_WV" -ge 60 ]
}
gate_line() { jq -r '"gated=\(.gated) gated_with_value=\(.gated_ok) with_value=\(.with_value)/\(.total) bound=\(.bound) nosrc=\(.nosrc) excluded_missing_by_domain=\(.excl_missing|tojson) excluded_unavailable_by_domain=\(.excl_unavail|tojson)"' <<<"$1"; }
log "baseline powercalc entries: $(entries powercalc | tr '\n' ' ')"
log "baseline flightradar24 entries: $(entries flightradar24 | tr '\n' ' ')"
PCL0="$(entries powercalc | grep -c ':loaded$' || true)"; log "baseline powercalc entries loaded: $PCL0"
read -r PC_TOTAL0 PC_OK0 PC_BAD0 <<<"$(pc_counts)"
log "baseline powercalc entities: total=$PC_TOTAL0 usable=$PC_OK0 unavailable_or_unknown=$PC_BAD0"
ERR0="$(cc_errors)"; log "baseline ERROR lines (case-insensitive, powercalc|flightradar24) in current log: $ERR0"
[ "$ERR0" -gt 0 ] || die "C2: error regex counts 0 on the current log, which is known to contain errors - regex is blind"
cc_errors_by_logger | sed 's/^/[C2 baseline by logger] /'
loaded_ids powercalc > "$WORK/pc_loaded0.txt"; loaded_ids flightradar24 > "$WORK/fr_loaded0.txt"
"$HACLI" ws config_entries/get '{"domain":"powercalc"}' | jq -r '.result[]|select(.state!="loaded")|.entry_id' | sort > "$WORK/pc_notloaded0.txt"
log "baseline loaded entry ids: powercalc=$(wc -l < "$WORK/pc_loaded0.txt" | tr -d ' ') flightradar24=$(wc -l < "$WORK/fr_loaded0.txt" | tr -d ' '); pre-existing not loaded powercalc entries: $(wc -l < "$WORK/pc_notloaded0.txt" | tr -d ' ')"
GJ0="$(ent_gate)" || GJ0='{}'
log "baseline entity gate: $(gate_line "$GJ0" 2>/dev/null || echo unparseable)"
HASTART0="$(ha_started)"; log "baseline HA start (sensor.uptime): $HASTART0"
KX ls -d "$CC/powercalc" "$CC/flightradar24" >/dev/null || die "live component dirs missing"
OLDV_PC="$(KX python3 -I -c 'import json;print(json.load(open("/config/custom_components/powercalc/manifest.json"))["version"])')"
OLDV_FR="$(KX python3 -I -c 'import json;print(json.load(open("/config/custom_components/flightradar24/manifest.json"))["version"])')"
log "installed now: powercalc $OLDV_PC, flightradar24 $OLDV_FR"

# ---- 3. backup (tarball on the PVC) + verify ------------------------------------------------------
KX mkdir -p "$BAK"
BTAR="$BAK/custom_components-$RUN_TS.tar"
KX tar -C "$CC" -cf "$BTAR" powercalc flightradar24
KX test -s "$BTAR"
list_n="$(KX tar -tf "$BTAR" | grep -c -v '/$' || true)"
pre_pc="$(tree_pod "$CC/powercalc")"; pre_fr="$(tree_pod "$CC/flightradar24")"
echo "$pre_pc" | sed "s/^/[backup] live powercalc tree: /"; echo "$pre_fr" | sed "s/^/[backup] live flightradar24 tree: /"
# verify the tarball by extracting it to a scratch dir on the PVC and hashing
VER="$BAK/verify-$RUN_TS"; KX mkdir "$VER"
KX tar -C "$VER" -xf "$BTAR"
[ "$(tree_pod "$VER/powercalc")" = "$pre_pc" ] || die "backup verify failed (powercalc)"
[ "$(tree_pod "$VER/flightradar24")" = "$pre_fr" ] || die "backup verify failed (flightradar24)"
log "backup verified: $BTAR ($list_n files; extract hash == live hash for both)"

# ---- 4. stage on the PVC (same filesystem, hidden dir, not scanned by HA) ------------------------
STAGE="/config/.cc-stage-$CHG-$RUN_TS"
KX mkdir "$STAGE"
for pin in "${PINS[@]}"; do
  IFS='|' read -r NAME _ _ _ _ _ <<<"$pin"
  KX mkdir "$STAGE/$NAME"
  (cd "$WORK/$NAME/x" && COPYFILE_DISABLE=1 tar -cf - .) | KXI tar -C "$STAGE/$NAME" --no-same-owner -xf -
  want="$(cat "$WORK/$NAME/treehash")"; have="$(tree_pod "$STAGE/$NAME")"
  [ "$want" = "$have" ] || die "[$NAME] staged tree differs from verified extract ($want vs $have)"
  log "[$NAME] staged + verified at $STAGE/$NAME ($have)"
done

if [ "$DRY" = 1 ]; then
  # self-test of the C1 poll body under the live trap regime (noclobber + ERR trap propagated by set -E):
  # three iterations, plus one forced failure inside a $(...) that must NOT reach the main-shell handler
  selftest_err() { [ "${BASH_SUBSHELL:-0}" = 0 ] || exit 1; log "SELFTEST: ERR reached the main shell"; exit 1; }
  trap selftest_err ERR
  for i in 1 2 3; do
    loaded_ids powercalc >| "$WORK/pc_loaded1.txt" || true; loaded_ids flightradar24 >| "$WORK/fr_loaded1.txt" || true
    GJ1="$(ent_gate || true)"
    if gate_eval "${GJ1:-$EJ}"; then gv=PASS; else gv="FAIL(expected on old v1.26 state)"; fi
    log "SELFTEST poll $i: $(gate_line "${GJ1:-$EJ}" 2>/dev/null || echo unparseable) numeric_gate=$gv"
  done
  x="$(false; echo unreachable)" || true
  case "$x" in *SELFTEST*|*unreachable*) log "SELFTEST FAIL: subshell ran the handler or continued (got '${x}')"; exit 1 ;; esac
  log "SELFTEST forced subshell failure: handler exited the subshell only (got '${x}'), main shell untouched"
  # Argus nit: forced failure inside a pipeline element, no `|| true` on the element; pipefail makes the pipeline fail,
  # the handler must run in the main shell exactly ONCE (child copy exits silently)
  ST_HITS=0
  selftest_err() { if [ "${BASH_SUBSHELL:-0}" = 0 ]; then ST_HITS=$((ST_HITS + 1)); return 0; fi; exit 1; }
  set +e
  { false; } | cat >/dev/null; ST_RC=$?
  set -e
  log "SELFTEST forced pipeline-element failure (no || true): main-shell handler hits=$ST_HITS pipeline rc=$ST_RC"
  [ "$ST_HITS" = 1 ] || { log "SELFTEST FAIL: expected the main-shell handler exactly once, got $ST_HITS"; exit 1; }
  trap - ERR
  log "DRY-RUN complete: no swap, no restart. Staged: $STAGE  Backup: $BTAR"
  log "RESULT dry-run=PASS"
  exit 0
fi

# ---- 5. swap, restart, gate, readback, rollback ---------------------------------------------------
gate() { # wait for /api/config 200 and state RUNNING, 10-min give-up
  local t0=$SECONDS code state
  while [ $((SECONDS - t0)) -lt $GATE_SECONDS ]; do
    code="$(curl -s -o "$WORK/cfg.json" -w '%{http_code}' -H "Authorization: Bearer $(tok)" "$HA_BASE/api/config" || true)"
    if [ "$code" = 200 ]; then
      state="$(jq -r .state "$WORK/cfg.json" 2>/dev/null || true)"
      [ "$state" = RUNNING ] && { log "gate OK after $((SECONDS - t0))s"; return 0; }
    fi
    sleep 5
  done
  log "gate FAILED after ${GATE_SECONDS}s (last http=${code:-none})"; return 1
}
RESTART_ISSUED=0
restart_ha() { # C3: returns non-zero if HA did not actually restart (sensor.uptime start stamp unchanged)
  local before after t0=$SECONDS
  before="$(ha_started 2>/dev/null || echo "$HASTART0")"
  RESTART_ISSUED=1
  api -X POST -d '{}' "$HA_BASE/api/services/homeassistant/restart" >/dev/null || log "restart POST returned an error (checking start stamp anyway)"
  sleep 20
  while [ $((SECONDS - t0)) -lt 300 ]; do
    after="$(ha_started 2>/dev/null || echo "")"
    if [ -n "$after" ] && [ "$after" != "unknown" ] && [ "$after" != "unavailable" ] && [ "$after" != "$before" ]; then
      log "HA restarted: start stamp $before -> $after"; sleep 5; return 0
    fi
    sleep 5
  done
  log "HA did NOT restart (start stamp still $before)"; return 1
}
SWAPPED=(); ROLLED=0; LIVE_OK=0; SWAP_STARTED=0
rollback() { # C3: runs once, never aborts midway (set +e), verifies restored trees before restart
  # set -E propagates the ERR trap into $(...) subshells: only the main shell may roll back
  [ "${BASH_SUBSHELL:-0}" = 0 ] || exit 1   # bash 3.2 (macOS) has no BASHPID
  set +e; trap - ERR
  [ "$ROLLED" = 0 ] || return 0
  ROLLED=1
  log "ROLLBACK: restoring previous component dirs"
  local pin n
  for pin in "${PINS[@]}"; do
    IFS='|' read -r n _ _ _ _ _ <<<"$pin"
    if KX test -e "$BAK/$n.old-$CHG"; then
      if KX test -e "$CC/$n"; then KX mv "$CC/$n" "$BAK/$n.failed-$CHG-$RUN_TS"; fi
      KX mv "$BAK/$n.old-$CHG" "$CC/$n"
    fi
  done
  if [ "$(tree_pod "$CC/powercalc")" = "$pre_pc" ] && [ "$(tree_pod "$CC/flightradar24")" = "$pre_fr" ]; then
    log "ROLLBACK: restored trees hash-identical to pre-change (both components)"
  else
    log "ROLLBACK FAILED: restored trees differ from pre-change; NOT restarting. Manual action needed; backup $BTAR"
    log "RESULT rolled-back-FAILED"; exit 1
  fi
  if [ "$RESTART_ISSUED" = 1 ]; then
    restart_ha; gate || log "ROLLBACK GATE FAILED - manual action needed; backup $BTAR"
  else
    log "ROLLBACK: HA was never restarted, old code still loaded; no restart needed"
  fi
  log "RESULT rolled-back"; exit 1
}
on_exit() { local rc=$?; if [ "$SWAP_STARTED" = 1 ] && [ "$LIVE_OK" = 0 ] && [ "$ROLLED" = 0 ]; then rollback; fi; exit "$rc"; }

for pin in "${PINS[@]}"; do
  IFS='|' read -r NAME _ _ _ _ _ <<<"$pin"
  if KX test -e "$BAK/$NAME.old-$CHG"; then die "$BAK/$NAME.old-$CHG already exists (earlier live run); resolve by hand"; fi
done
SWAP_STARTED=1; trap rollback ERR; trap on_exit EXIT
for pin in "${PINS[@]}"; do
  IFS='|' read -r NAME _ _ _ _ _ <<<"$pin"
  KX mv "$CC/$NAME" "$BAK/$NAME.old-$CHG"
  SWAPPED+=("$NAME")
  KX mv "$STAGE/$NAME" "$CC/$NAME"
  log "[$NAME] swapped (old kept as $BAK/$NAME.old-$CHG)"
done
restart_ha || rollback
gate || rollback

# C1: poll every 30 s up to ENT_GATE_SECONDS after RUNNING
log "C1 gate: polling every 30s up to ${ENT_GATE_SECONDS}s"
t1=$SECONDS; fail=1
while :; do
  loaded_ids powercalc >| "$WORK/pc_loaded1.txt" || true; loaded_ids flightradar24 >| "$WORK/fr_loaded1.txt" || true
  GJ1="$(ent_gate || true)"; [ -n "$GJ1" ] || GJ1="$EJ"
  num_ok=0; gate_eval "$GJ1" && num_ok=1
  set_ok=0; cmp -s "$WORK/pc_loaded0.txt" "$WORK/pc_loaded1.txt" && set_ok=1
  fr_ok=0; [ -s "$WORK/fr_loaded1.txt" ] && cmp -s "$WORK/fr_loaded0.txt" "$WORK/fr_loaded1.txt" && fr_ok=1
  [ -s "$WORK/fr_loaded0.txt" ] || { [ -s "$WORK/fr_loaded1.txt" ] && fr_ok=1; }
  log "C1 t=$((SECONDS - t1))s $(gate_line "$GJ1" 2>/dev/null || echo unparseable) entry_set_equal=$set_ok fr24_loaded=$fr_ok numeric_gate=$num_ok"
  if [ "$num_ok" = 1 ] && [ "$set_ok" = 1 ] && [ "$fr_ok" = 1 ]; then fail=0; break; fi
  [ $((SECONDS - t1)) -lt "$ENT_GATE_SECONDS" ] || break
  sleep 30
done
[ "$fail" = 0 ] && log "C1 PASS" || log "C1 FAIL"
log "pre-existing not-loaded powercalc entries (report only): $(wc -l < "$WORK/pc_notloaded0.txt" | tr -d ' '); their states now: $("$HACLI" ws config_entries/get '{"domain":"powercalc"}' | jq -r '[.result[]|select(.state!="loaded")|.state]|group_by(.)|map("\(.[0])=\(length)")|join(",")')"
cc="$(api -X POST -d '{}' "$HA_BASE/api/config/core/check_config" | jq -r .result)" || cc=error
log "check_config: $cc"; [ "$cc" = valid ] || fail=1
ERR1="$(cc_errors)" || ERR1=-1
log "C2 ERROR lines (case-insensitive, powercalc|flightradar24) since restart: $ERR1"; [ "$ERR1" = 0 ] || fail=1
cc_errors_by_logger | sed 's/^/[C2 after by logger] /' || true
inst_pc="$(KX python3 -I -c 'import json;print(json.load(open("/config/custom_components/powercalc/manifest.json"))["version"])')" || inst_pc=?
inst_fr="$(KX python3 -I -c 'import json;print(json.load(open("/config/custom_components/flightradar24/manifest.json"))["version"])')" || inst_fr=?
log "installed now: powercalc $inst_pc, flightradar24 $inst_fr"

if [ "$fail" != 0 ]; then rollback; fi
LIVE_OK=1; trap - ERR EXIT
log "RESULT live=PASS (old dirs kept at $BAK/*.old-$CHG; backup $BTAR; stage leftovers: $STAGE)"
