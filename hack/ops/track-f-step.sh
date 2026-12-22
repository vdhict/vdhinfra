#!/usr/bin/env bash
# track-f-step.sh: one production step of track F (tsk-2026-12-06-301), with its own gates.
# Runbook: docs/runbooks/talos-k8s-upgrade-track-f.md. Plan: docs/design/track-f-cluster-update-plan-20261212.md.
#
# Usage (from the Mini, repo checkout or worktree at origin/main):
#   track-f-step.sh [--dry-run] F2 --from v1.35.3  --to v1.35.12                 # Kubernetes patch, auto rollback
#   track-f-step.sh [--dry-run] F3 --node <hostname> --from v1.12.6 --to v1.12.12  # Talos, one node, auto rollback
#                   [--cnpg-switchover]                                         #   allow a CNPG switchover off the node
#   track-f-step.sh [--dry-run] F4 --from v1.35.12 --to v1.36.8                  # Kubernetes minor, halt (no auto rollback)
#   track-f-step.sh snapshot <label>                                             # etcd snapshot + readback only
#
# --dry-run: pre-checks only (read-only: kubectl/talosctl reads, `upgrade-k8s --dry-run`, `apply-config --dry-run`).
#            No lock, no snapshot, no change, no notification. Evidence file only.
# Exit: 0 green | 2 usage | 3 pre-check red (nothing changed) | 4 rolled back | 5 halted (needs a human) | 6 snapshot red
#
# Rules kept here: no rm (AGR-121); no secret printed (HA token via curl -K stdin, Talos render only to a 0700 dir,
# config diffs counted, never shown); evidence names are write-once (noclobber); night notifications silent
# (AGR-074: priority 1 between 23:00 and 07:00); one production step at a time (ops lock cluster-track-f).
set -uo pipefail

# ---------- config (override by env) ----------
REPO="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
MAINREPO="${TRACKF_MAINREPO:-$HOME/Code/homelab-migration/vdhinfra}"            # owner of ops/locks
BK="${TRACKF_BACKUP_DIR:-$HOME/Code/homelab-migration/config/talos-backups}"    # 0700, outside any repo
OPSLOG="${OPSLOG:-$HOME/Code/homelab-migration/vdhinfra-opslog/hack/ops/opslog.sh}"
NIGHTLOCK="$REPO/hack/ops/atlas-night-lock.sh"
HA_URL="${HA_URL:-http://172.16.2.237:8123}"
HA_TOKEN_FILE="${HA_TOKEN_FILE:-$HOME/Code/homelab-migration/config/hasskey}"
NTFY_ENV="${NTFY_ENV:-$HOME/.config/aiops/ntfy.env}"
SCHEMATIC="4b3cd373a192c8469e859b7a0cfbed3ecc3577c4a2d346a37b0aeff9cd17cdb0"
# evidence is private (Argus C3, 12-12): never in the public repo tree
# etcd snapshots are age-encrypted for this public key right after the readback (C4 v2, 12-12: FileVault stays off).
# Missing: F2 runs with a WARN (plaintext only); F3/F4 refuse. Only `snapshot` (self-test) may override it.
RECIPIENT_FILE="$BK/RECIPIENT.age-pub"
# Talos renders (full machine configs + keys) never land in $BK: rendered in WORK, moved to ASIDE on exit,
# deleted by hack/ops/track-f-backup-retention.sh. Literal paths, no rm here.
TF_STATE="$HOME/.local/state/track-f"; WORK="$TF_STATE/work"; ASIDE="$TF_STATE/aside"
EVDIR="${TRACKF_EVIDENCE_DIR:-$HOME/backups/vdhinfra-private-20261206/ops/evidence/tsk-2026-12-06-301}"
export TALOSCONFIG="${TALOSCONFIG:-$HOME/.talos/config}"
[ -f "${SOPS_AGE_KEY_FILE:-}" ] || export SOPS_AGE_KEY_FILE="$HOME/Code/homelab-migration/config/age.key"
CPS="172.16.2.84 172.16.2.85 172.16.2.86"
ALL_NODES="vdhclu01master01 vdhclu01master02 vdhclu01master03 vdhclu01node01 vdhclu01node02 vdhclu01node03"
NIGHT_STATIC="vdhclu01node01 vdhclu01node03"           # plan §1.1; placement can add more, never remove
HOME_PODS="home-assistant zigbee2mqtt mosquitto zwave-js-ui"
HOME_RS="home-assistant zigbee2mqtt zwave-js-ui node-red esphome"   # VolSync sources, hourly schedule
CEPH_OK_WARN="BLUESTORE_SLOW_OP_ALERT DB_DEVICE_STALLED_READ_ALERT"   # chronic, accepted
FREEZE_FROM=""; FREEZE_TO=""   # date stop (YYYYMMDD, inclusive); both empty = no stop (owner withdrew the holiday stop 22-12-2026)

# ---------- args ----------
DRY=0; STEP=""; NODE=""; FROM=""; TO=""; LABEL=""; SWITCHOVER=0
[ "${1:-}" = "--dry-run" ] && { DRY=1; shift; }
STEP="${1:-}"; shift || true
case "$STEP" in
  F2|F3|F4) ;;
  snapshot) LABEL="${1:?snapshot <label>}"; shift
            if [ -n "${TRACKF_TEST_RECIPIENT_FILE:-}" ]; then RECIPIENT_FILE="$TRACKF_TEST_RECIPIENT_FILE"; TEST_RCPT=1; fi ;;
  *) sed -n '2,14p' "$0"; exit 2 ;;
esac
while [ $# -gt 0 ]; do
  case "$1" in
    --node) NODE="$2"; shift 2 ;;
    --from) FROM="${2#v}"; shift 2 ;;
    --to)   TO="${2#v}"; shift 2 ;;
    --cnpg-switchover) SWITCHOVER=1; shift ;;
    *) echo "unknown arg $1" >&2; exit 2 ;;
  esac
done
if [ "$STEP" != snapshot ]; then
  [ -n "$FROM" ] && [ -n "$TO" ] || { echo "--from and --to are required" >&2; exit 2; }
  [ "$FROM" != "$TO" ] || { echo "--from equals --to" >&2; exit 2; }
fi
if [ "$STEP" = F3 ]; then
  case " $ALL_NODES " in *" $NODE "*) ;; *) echo "--node must be one of: $ALL_NODES" >&2; exit 2 ;; esac
fi

node_ip() { case "$1" in
  vdhclu01node01) echo 172.16.2.81 ;; vdhclu01node02) echo 172.16.2.82 ;; vdhclu01node03) echo 172.16.2.83 ;;
  vdhclu01master01) echo 172.16.2.84 ;; vdhclu01master02) echo 172.16.2.85 ;; vdhclu01master03) echo 172.16.2.86 ;;
  *) return 1 ;; esac; }
is_cp() { case "$1" in vdhclu01master0*) return 0 ;; *) return 1 ;; esac; }
minor() { echo "$1" | cut -d. -f1,2; }

# Talos endpoints: all CPs except the one being upgraded, so the API stays reachable during its reboot.
TEP=""; for ip in $CPS; do [ "$STEP" = F3 ] && [ "$ip" = "$(node_ip "$NODE")" ] && continue; TEP="${TEP:+$TEP,}$ip"; done
SNAP_NODE="${TEP%%,*}"

# ---------- evidence + output ----------
TS="$(date -u +%Y%m%dT%H%M%SZ)"
TAG="$STEP${NODE:+-$NODE}${TO:+-v$TO}${LABEL:+-$LABEL}"
case "$EVDIR" in "$REPO"/*) echo "refused: evidence dir inside the repo tree" >&2; exit 2 ;; esac
mkdir -p "$EVDIR"
EV="$EVDIR/track-f-$TAG-$([ $DRY = 1 ] && echo dryrun-)$TS.txt"
( set -o noclobber; : > "$EV" ) 2>/dev/null || { echo "evidence file exists already: $EV" >&2; exit 2; }
FAILS=0; WARNS=0; CHG=""
now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
say()  { printf '%s %s\n' "$(now)" "$*" | tee -a "$EV" >&2; }
pass() { say "PASS $*"; }
fail() { say "FAIL $*"; FAILS=$((FAILS+1)); }
warn() { say "WARN $*"; WARNS=$((WARNS+1)); }
info() { say "INFO $*"; }
# timeout without coreutils: SIGALRM survives exec
tmo() { local s="$1"; shift; perl -e 'alarm shift; exec @ARGV' "$s" "$@"; }
tctl() { tmo "${TCTL_TMO:-60}" talosctl -e "$TEP" "$@"; }
# redaction for anything copied from talosctl output into evidence (names only; values never reach output)
redact() { sed -E 's/bootstrap-token-[a-z0-9]{6}/bootstrap-token-<id>/g'; }

local_hour() { TZ=Europe/Amsterdam date +%H | sed 's/^0//'; }
is_night_silence() { local h; h=$(local_hour); [ "$h" -ge 23 ] || [ "$h" -lt 7 ]; }

notify() {  # only when a human must act; never loud at night
  [ $DRY = 1 ] && return 0
  [ -f "$NTFY_ENV" ] || { warn "ntfy env missing, notification not sent: $1"; return 0; }
  # shellcheck disable=SC1090
  . "$NTFY_ENV"
  local pr=4; is_night_silence && pr=1
  curl -s -o /dev/null -w 'ntfy http=%{http_code}\n' --max-time 10 -H "Priority: $pr" -H "Title: track F $STEP" \
    -d "$1 (chg ${CHG:-none}, evidence $(basename "$EV"))" "$NTFY_SERVER/$NTFY_ALERT_TOPIC" 2>&1 | tee -a "$EV" >&2
}

olog() {  # one change-log line per action; best effort after the change record exists
  [ $DRY = 1 ] && return 0
  [ -n "$CHG" ] || return 0
  local ev="$1" summary="$2"
  "$OPSLOG" change event "$CHG" "$ev" --actor k8s-engineer \
    --payload-json "$(jq -cn --arg s "$summary" --arg e "${EV/#$HOME/~}" \
      --arg t "tsk-2026-12-06-301" '{summary:$s, evidence:$e, task:$t, note:"AGR-109: tests are the gate"}')" \
    >>"$EV" 2>&1 || warn "opslog event $ev failed (recorded here only)"
}

# ---------- reads ----------
nodes_json() { tmo 30 kubectl get nodes -o json; }
node_line() {  # name ready kubelet talos
  nodes_json | jq -r '.items[] | [.metadata.name,
    ([.status.conditions[]|select(.type=="Ready")|.status][0]),
    (.status.nodeInfo.kubeletVersion|ltrimstr("v")),
    (.status.nodeInfo.osImage|capture("\\(v(?<v>[^)]+)\\)").v)] | @tsv'
}
talenv_main() { git -C "$REPO" show "origin/main:kubernetes/main/talos/talenv.yaml" | yq -r ".$1" | sed 's/^v//'; }

check_nodes() {  # $1 = expected kubelet for all (or ""), $2 = talos expectation mode
  local lines notready
  lines="$(node_line)" || { fail "nodes: kubectl read failed"; return; }
  printf '%s\n' "$lines" | sed 's/^/      /' >>"$EV"
  [ "$(printf '%s\n' "$lines" | wc -l | tr -d ' ')" = 6 ] && pass "nodes: 6 present" || fail "nodes: not 6"
  notready="$(printf '%s\n' "$lines" | awk -F'\t' '$2!="True"{print $1}' | tr '\n' ' ')"
  [ -z "$notready" ] && pass "nodes: all Ready" || fail "nodes: NotReady: $notready"
  if [ -n "$1" ]; then
    local off; off="$(printf '%s\n' "$lines" | awk -F'\t' -v k="$1" '$3!=k{print $1"="$3}' | tr '\n' ' ')"
    [ -z "$off" ] && pass "kubelet: all $1" || fail "kubelet: not all $1: $off"
  fi
}

check_etcd() {
  local out rows
  out="$(TCTL_TMO=45 tctl -n "${CPS// /,}" etcd status 2>/dev/null)" || { fail "etcd: status read failed"; return; }
  rows="$(printf '%s\n' "$out" | awk 'NR>1')"
  printf '%s\n' "$rows" | awk '{print "      "$1, "leader="$8, "raft="$9, "learner="$12, "proto="$13, "fields="NF}' >>"$EV"
  printf '%s\n' "$rows" | awk '
    {n++; if (NF!=14) bad++; if ($12!="false") bad++; l[$8]=1; if (min==""||$9<min) min=$9; if ($9>max) max=$9}
    END {nl=0; for (k in l) nl++; exit !(n==3 && bad==0 && nl==1 && max-min<5000)}' \
    && pass "etcd: 3 members, no errors, one leader, raft index converged" \
    || fail "etcd: not 3 healthy members with one leader"
}

check_ceph() {
  local j bad
  j="$(tmo 60 kubectl -n rook-ceph exec deploy/rook-ceph-tools -- ceph status -f json 2>/dev/null)" || { fail "ceph: status read failed"; return; }
  printf '%s' "$j" | jq -r '"      health=\(.health.status) checks=\(.health.checks|keys|join(",")) pgs=\(.pgmap.num_pgs) osd=\(.osdmap.num_up_osds)/\(.osdmap.num_in_osds)/\(.osdmap.num_osds) quorum=\(.quorum_names|length)"' >>"$EV"
  bad="$(printf '%s' "$j" | jq -r --arg ok "$CEPH_OK_WARN" '
    ($ok|split(" ")) as $acc
    | [ (if .health.status=="HEALTH_OK" then empty
         elif .health.status=="HEALTH_WARN" and ([.health.checks|keys[]|select(. as $c|$acc|index($c)|not)]|length)==0 then empty
         else "health=\(.health.status):\(.health.checks|keys|join(","))" end),
        (if ([.pgmap.pgs_by_state[]|select(.state_name=="active+clean")|.count]|add // 0)==.pgmap.num_pgs then empty else "pgs not all active+clean" end),
        (if .osdmap.num_osds==3 and .osdmap.num_up_osds==3 and .osdmap.num_in_osds==3 then empty else "osds not 3 up/in" end),
        (if (.quorum_names|length)==3 then empty else "mon quorum not 3" end) ] | join("; ")')"
  [ -z "$bad" ] && pass "ceph: healthy, all PGs active+clean, 3 OSDs up/in, 3 mons" || fail "ceph: $bad"
}

flux_notready() { tmo 60 kubectl get kustomizations.kustomize.toolkit.fluxcd.io,helmreleases.helm.toolkit.fluxcd.io -A -o json 2>/dev/null \
  | jq -r '.items[]|select(.spec.suspend!=true)|select(([.status.conditions[]?|select(.type=="Ready")|.status][0] // "Unknown")!="True")|.kind+"/"+.metadata.namespace+"/"+.metadata.name' | tr '\n' ' '; }
check_flux() {  # every push to main (opslog lines too) starts a short reconcile wave: poll up to 10 min
  local nr susp end=$(( $(date +%s) + 600 ))
  while :; do
    nr="$(flux_notready)"
    [ -z "$nr" ] && break
    [ "$(date +%s)" -ge "$end" ] && break
    sleep 30
  done
  [ -z "$nr" ] && pass "flux: all Kustomizations and HelmReleases Ready" || fail "flux: not Ready after 10 min: $nr"
  susp="$(tmo 60 kubectl get kustomizations.kustomize.toolkit.fluxcd.io,helmreleases.helm.toolkit.fluxcd.io -A -o json \
    | jq -r '.items[]|select(.spec.suspend==true)|.metadata.namespace+"/"+.metadata.name' | tr '\n' ' ')"
  [ -z "$susp" ] || info "flux: suspended (unchanged by this step): $susp"
}

check_cnpg() {
  local s age
  s="$(tmo 30 kubectl -n database get cluster postgres16 -o json 2>/dev/null | jq -r '"\(.status.phase)|\(.status.readyInstances)|\(.status.instances)|\(.status.currentPrimary)"')" \
    || { fail "cnpg: read failed"; return; }
  case "$s" in "Cluster in healthy state|"*) ;; *) fail "cnpg: phase not healthy ($s)"; return ;; esac
  [ "$(echo "$s" | cut -d'|' -f2)" = "$(echo "$s" | cut -d'|' -f3)" ] && pass "cnpg: postgres16 healthy $(echo "$s" | cut -d'|' -f2)/$(echo "$s" | cut -d'|' -f3)" \
    || fail "cnpg: ready != instances ($s)"
  age="$(tmo 30 kubectl -n database get backups.postgresql.cnpg.io -o json | jq -r '[.items[]|select(.status.phase=="completed")|.status.stoppedAt|fromdateiso8601]|max // 0|now-.|floor')"
  [ "$age" -lt 86400 ] && pass "cnpg: last completed backup $((age/60)) min old" || fail "cnpg: last completed backup older than 24 h"
}

check_volsync() {
  local out
  out="$(tmo 30 kubectl -n home-automation get replicationsources -o json | jq -r --arg want "$HOME_RS" '
    ($want|split(" ")) as $w | .items[] | select(.metadata.name as $n|$w|index($n))
    | "\(.metadata.name) \((now - ((.status.lastSyncTime // "1970-01-01T00:00:00Z")|fromdateiso8601))/60|floor)"')"
  printf '%s\n' "$out" | sed 's/^/      age_min /' >>"$EV"
  [ "$(printf '%s\n' "$out" | grep -c .)" = "$(echo "$HOME_RS" | wc -w | tr -d ' ')" ] || fail "volsync: not all home sources found"
  printf '%s\n' "$out" | awk '$2>75{bad=bad" "$1"("$2"m)"} END{if(bad!=""){print bad; exit 1}}' >/dev/null \
    && pass "volsync: home sources synced within 75 min (hourly schedule) = pre-step backup" \
    || fail "volsync: stale home source(s): $(printf '%s\n' "$out" | awk '$2>75{printf "%s(%sm) ",$1,$2}')"
}

canary() {  # returns 0 when green; logs PASS/FAIL lines unless $1 = quiet
  local q="${1:-}" red=0 code z
  code="$(printf 'header = "Authorization: Bearer %s"\n' "$(cat "$HA_TOKEN_FILE" 2>/dev/null)" \
    | curl -s -o /dev/null -w '%{http_code}' --max-time 10 -K - "$HA_URL/api/")"
  [ "$code" = 200 ] || { red=1; [ -n "$q" ] || fail "canary: HA /api/ http=$code"; }
  z="$(printf 'header = "Authorization: Bearer %s"\n' "$(cat "$HA_TOKEN_FILE" 2>/dev/null)" \
    | curl -s --max-time 10 -K - "$HA_URL/api/states/binary_sensor.zigbee2mqtt_bridge_connection_state" | jq -r '.state // "none"' 2>/dev/null)"
  [ "$z" = on ] || { red=1; [ -n "$q" ] || fail "canary: zigbee2mqtt bridge state=$z"; }
  local p nr=""
  for p in $HOME_PODS; do
    tmo 20 kubectl -n home-automation get pods -l "app.kubernetes.io/name=$p" -o json 2>/dev/null \
      | jq -e '[.items[]|select(.metadata.deletionTimestamp==null)|.status.conditions[]?|select(.type=="Ready" and .status=="True")]|length>0' >/dev/null \
      || nr="$nr $p"
  done
  [ -z "$nr" ] || { red=1; [ -n "$q" ] || fail "canary: pod not Ready:$nr"; }
  tmo 20 kubectl -n database get cluster postgres16 -o jsonpath='{.status.phase}' 2>/dev/null | grep -q "healthy" \
    || { red=1; [ -n "$q" ] || fail "canary: postgres16 not healthy"; }
  [ $red = 0 ] && { [ -n "$q" ] || pass "canary: HA /api/ 200, zigbee2mqtt online, home pods Ready, postgres16 healthy"; }
  return $red
}

placement() {  # prints home workloads on node $1
  local n="$1" out="" p prim
  for p in $HOME_PODS; do
    tmo 20 kubectl -n home-automation get pods -l "app.kubernetes.io/name=$p" -o jsonpath='{.items[*].spec.nodeName}' 2>/dev/null | grep -qw "$n" && out="$out $p"
  done
  prim="$(tmo 20 kubectl -n database get cluster postgres16 -o jsonpath='{.status.currentPrimary}')"
  tmo 20 kubectl -n database get pod "$prim" -o jsonpath='{.spec.nodeName}' 2>/dev/null | grep -qx "$n" && out="$out cnpg-primary"
  echo "${out# }"
}

slot_class() {  # day|night for this step
  case "$STEP" in F2|F4) echo night; return ;; esac
  case " $NIGHT_STATIC " in *" $NODE "*) echo night; return ;; esac
  [ -n "$(placement "$NODE")" ] && echo night || echo day
}

check_window() {
  local cls h today why=""; cls="$(slot_class)"; h="$(local_hour)"; today="$(TZ=Europe/Amsterdam date +%Y%m%d)"
  # TRACKF_DAY_APPROVED="<who, when>": Sander approved this night-class step in daytime (AGR-082, user impact asked);
  # it then runs under the day window (07:00-19:59). A date stop (FREEZE_FROM/TO), when set, still applies.
  if [ "$cls" = night ] && [ -n "${TRACKF_DAY_APPROVED:-}" ]; then info "window: night class run by day, approved: $TRACKF_DAY_APPROVED"; cls=day; fi
  local ok=1
  if [ -n "$FREEZE_FROM$FREEZE_TO" ] && [ "$today" -ge "${FREEZE_FROM:-0}" ] && [ "$today" -le "${FREEZE_TO:-99999999}" ]; then ok=0; why="date stop $FREEZE_FROM-$FREEZE_TO"; fi
  if [ $ok = 1 ] && [ "$cls" = night ] && { [ "$h" -lt 1 ] || [ "$h" -gt 4 ]; }; then ok=0; why="night step, start must be 01:00-04:59 (now $h h)"; fi
  if [ $ok = 1 ] && [ "$cls" = day ] && { [ "$h" -lt 7 ] || [ "$h" -gt 19 ]; }; then ok=0; why="day step, start must be 07:00-19:59 (now $h h)"; fi
  if [ $ok = 1 ]; then pass "window: class=$cls, local hour $h, no freeze"
  elif [ $DRY = 1 ]; then info "window: class=$cls; a real run now would be refused: $why"
  else fail "window: $why"; fi
}

check_git() {
  git -C "$REPO" fetch -q origin main 2>/dev/null || warn "git fetch failed"
  local head main; head="$(git -C "$REPO" rev-parse HEAD)"; main="$(git -C "$REPO" rev-parse origin/main)"
  info "git: HEAD=${head:0:8} origin/main=${main:0:8}"
  local bad=""
  git -C "$REPO" diff --quiet "$main" -- kubernetes/main/talos || bad="talos dir differs"
  [ -z "$(git -C "$REPO" status --porcelain -- kubernetes/main/talos)" ] || bad="$bad; talos dir has local changes"
  [ "$(git -C "$REPO" rev-parse "$main:hack/ops/track-f-step.sh" 2>/dev/null)" = "$(git hash-object "$0")" ] || bad="$bad; this script is not the one on origin/main"
  if [ -z "$bad" ]; then pass "git: talos config and this script equal origin/main"
  elif [ $DRY = 1 ]; then warn "git: ${bad#; }"
  else fail "git: ${bad#; } (run from a checkout of origin/main)"; fi
}

check_talenv() {  # the downgrade footgun guard
  local kv tv; kv="$(talenv_main kubernetesVersion)"; tv="$(talenv_main talosVersion)"
  info "talenv on origin/main: talosVersion=$tv kubernetesVersion=$kv"
  case "$STEP" in
    F2|F4)
      if [ "$kv" = "$TO" ]; then pass "talenv: kubernetesVersion already $TO on main (the step's commit)"
      elif [ $DRY = 1 ]; then warn "talenv: kubernetesVersion=$kv; the real run needs the $TO commit on main first"
      else fail "talenv: kubernetesVersion=$kv on main, must be $TO (same change as $STEP)"; fi ;;
    F3)
      local live; live="$(node_line | awk -F'\t' 'NR==1{print $3}')"
      [ "$kv" = "$live" ] && pass "talenv: kubernetesVersion $kv equals live kubelet (no downgrade on apply)" \
        || fail "talenv: kubernetesVersion $kv differs from live kubelet $live: apply-config would change Kubernetes"
      if [ "$tv" = "$TO" ]; then pass "talenv: talosVersion $TO on main"
      elif [ $DRY = 1 ]; then warn "talenv: talosVersion=$tv; the real run needs the $TO commit on main first"
      else fail "talenv: talosVersion=$tv on main, must be $TO"; fi ;;
  esac
}

check_tools() {
  local t miss=""
  for t in kubectl talosctl jq yq curl git perl etcdutl talhelper age; do command -v "$t" >/dev/null || miss="$miss $t"; done
  [ -z "$miss" ] && pass "tools present (talosctl $(talosctl version --client 2>/dev/null | awk '/Tag:/{print $2; exit}'), etcdutl $(etcdutl version 2>/dev/null | awk 'NR==1{print $3}'))" \
    || fail "tools missing:$miss (run: eval \"\$(mise env -s bash)\")"
  [ -f "$TALOSCONFIG" ] && pass "talosconfig present" || fail "talosconfig missing at $TALOSCONFIG"
}

check_backup_dir() {
  local m free
  [ -d "$BK" ] || { fail "backup dir missing: $BK"; return; }
  m="$(stat -f '%Lp' "$BK")"; free="$(df -k "$BK" | awk 'NR==2{print int($4/1024/1024)}')"
  [ "$m" = 700 ] && [ "$free" -ge 5 ] && pass "backup dir 0700, ${free} GB free" || fail "backup dir mode=$m free=${free}GB (need 700 and >= 5 GB)"
  mkdir -p "$WORK" "$ASIDE" && chmod 700 "$TF_STATE" "$WORK" "$ASIDE" \
    && pass "render work/aside dirs 0700 outside the backup dir ($TF_STATE)" || fail "cannot prepare $WORK / $ASIDE"
}

RCPT=""
check_recipient() {
  local r=""
  [ -f "$RECIPIENT_FILE" ] && r="$(grep -vE '^\s*(#|$)' "$RECIPIENT_FILE" | head -1 | tr -d ' \r')"
  if printf '%s' "$r" | grep -qE '^age1[0-9a-z]{20,}$' && [ "$(grep -cvE '^\s*(#|$)' "$RECIPIENT_FILE")" = 1 ]; then
    RCPT="$r"; pass "age recipient ${r:0:12}... from $(basename "$RECIPIENT_FILE")${TEST_RCPT:+ (TEST recipient, self-test only)}"
  elif [ "$STEP" = F2 ] || [ "$STEP" = snapshot ]; then
    warn "age recipient missing or invalid ($RECIPIENT_FILE): snapshot stays plaintext (allowed for F2 only)"
  else
    fail "age recipient missing or invalid ($RECIPIENT_FILE): required from F3 on"
  fi
}

check_lock() {
  local l; l="$("$MAINREPO/ops/ops" lock list 2>/dev/null | grep '^cluster-track-f ' || true)"
  [ -z "$l" ] && pass "ops lock cluster-track-f free" || { [ $DRY = 1 ] && info "ops lock held: $l" || fail "ops lock held: $l"; }
}

# ---------- step-specific pre-checks ----------
pre_k8s() {
  check_nodes "$FROM"
  if [ "$STEP" = F2 ] && [ "$(minor "$FROM")" != "$(minor "$TO")" ]; then fail "F2 is a patch step; $FROM to $TO crosses a minor (use F4)"; fi
  if [ "$STEP" = F4 ]; then
    local a b; a="$(minor "$FROM" | cut -d. -f2)"; b="$(minor "$TO" | cut -d. -f2)"
    [ $((b - a)) = 1 ] && pass "F4: exactly one minor ($FROM to $TO)" || fail "F4: must be exactly one minor"
  fi
  local d="$BK/upgrade-k8s-dryrun-$TAG-$TS.txt"
  TCTL_TMO=600 tctl -n "${SNAP_NODE}" upgrade-k8s --from "$FROM" --to "$TO" --dry-run --pre-pull-images=false >"$d" 2>&1
  local rc=$?; chmod 600 "$d"
  redact <"$d" | grep -E "compatible|update (kube|kubelet)|prun|delet|error|Error" | sed 's/^/      /' >>"$EV"
  [ $rc = 0 ] && pass "upgrade-k8s --dry-run exit 0 (full output 0600 in backup dir)" || fail "upgrade-k8s --dry-run exit $rc"
  local np; np="$(grep -ciE "prun|delet" "$d")"
  [ "$np" = 0 ] && pass "upgrade-k8s --dry-run: 0 prune/delete lines (real run uses --manifests-no-prune anyway)" \
    || warn "upgrade-k8s --dry-run: $np prune/delete lines; real run keeps --manifests-no-prune"
  grep -q "is not compatible\|unsupported" "$d" && fail "upgrade-k8s: Talos reports an incompatibility"
}

render_dir=""
pre_talos() {
  local ip lines tnode others; ip="$(node_ip "$NODE")"
  check_nodes ""
  lines="$(node_line)"
  tnode="$(printf '%s\n' "$lines" | awk -F'\t' -v n="$NODE" '$1==n{print $4}')"
  [ "$tnode" = "$FROM" ] && pass "talos: $NODE on $FROM" || fail "talos: $NODE on $tnode, expected $FROM"
  others="$(printf '%s\n' "$lines" | awk -F'\t' -v f="$FROM" -v t="$TO" '$4!=f && $4!=t{print $1"="$4}' | tr '\n' ' ')"
  [ -z "$others" ] && pass "talos: every node on $FROM or $TO" || fail "talos: nodes outside {$FROM,$TO}: $others"
  local mf mt; mf="$(minor "$FROM")"; mt="$(minor "$TO")"
  if [ "$mf" != "$mt" ]; then
    [ $(( $(echo "$mt" | cut -d. -f2) - $(echo "$mf" | cut -d. -f2) )) = 1 ] && pass "talos: one minor ($mf to $mt)" || fail "talos: more than one minor"
  fi
  local img="factory.talos.dev/metal-installer/$SCHEMATIC:v$TO" code
  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.list.v2+json' \
    "https://factory.talos.dev/v2/metal-installer/$SCHEMATIC/manifests/v$TO")"
  [ "$code" = 200 ] && pass "factory: $img resolves" || fail "factory: $img http=$code"
  local pl; pl="$(placement "$NODE")"; info "placement on $NODE: ${pl:-none}"
  case "$pl" in *cnpg-primary*)
    [ $SWITCHOVER = 1 ] && info "cnpg primary on $NODE: switchover will run before the upgrade (--cnpg-switchover)" \
      || fail "cnpg primary on $NODE: rerun with --cnpg-switchover or switch over first" ;; esac
  # render from this checkout (must equal origin/main, check_git) into a 0700 dir; diff counted, never shown
  render_dir="$WORK/render-$TAG-$TS"; mkdir -m 700 "$render_dir"; RENDERS="${RENDERS:-} $render_dir"
  ( cd "$REPO/kubernetes/main/talos" && tmo 120 talhelper genconfig -o "$render_dir" >/dev/null 2>&1 ) \
    && pass "talhelper genconfig ok (0700 render dir in $WORK, moved to $ASIDE on exit)" || { fail "talhelper genconfig failed"; return; }
  local f="$render_dir/vdhinfra-$NODE.yaml" want_img got_img
  want_img="factory.talos.dev/metal-installer/$SCHEMATIC:v$TO"
  got_img="$(yq -r 'select(.machine) | .machine.install.image' "$f" | head -1)"
  [ "$got_img" = "$want_img" ] && pass "render: install image $want_img" || fail "render: install image $got_img, want $want_img"
  local dd="$render_dir/apply-dryrun-$NODE.txt" other
  TCTL_TMO=60 tctl -n "$ip" apply-config --dry-run -f "$f" >"$dd" 2>&1 || fail "apply-config --dry-run failed"
  chmod 600 "$dd"
  other="$(grep -E '^[+-][^+-]' "$dd" | grep -vcE '^[+-]\s+image: factory\.talos\.dev/(metal-)?installer/')"
  [ "$other" = 0 ] && pass "apply-config --dry-run: only the install image changes (0 other diff lines)" \
    || fail "apply-config --dry-run: $other diff lines besides the install image (not shown; inspect $ASIDE/$(basename "$render_dir")/$(basename "$dd") by hand)"
  if is_cp "$NODE" && [ "$mt" = 1.14 ] && [ "$mf" = 1.13 ]; then
    local cpdone; cpdone="$(printf '%s\n' "$lines" | awk -F'\t' -v n="$NODE" -v t="$TO" '$1 ~ /master/ && $1!=n && $4==t' | wc -l | tr -d ' ')"
    [ "$cpdone" = 2 ] && info "etcd 3.7: $NODE is the LAST control-plane node; after it etcd moves to 3.7 and a red post-check HALTS (no automatic rollback)"
  fi
}

precheck() {
  info "track-f-step $STEP ${NODE:+node=$NODE }from=$FROM to=$TO dry_run=$DRY repo=$REPO"
  check_tools; check_git; check_window; check_lock; check_backup_dir; check_recipient; check_talenv
  check_etcd; check_ceph; check_flux; check_cnpg; check_volsync; canary
  case "$STEP" in F2|F4) pre_k8s ;; F3) pre_talos ;; esac
  info "pre-check result: $FAILS fail, $WARNS warn"
}

# ---------- snapshot ----------
snapshot() {
  local f="$BK/etcd-track-f-$TAG-$TS.db" st
  TCTL_TMO=300 tctl -n "$SNAP_NODE" etcd snapshot "$f" >>"$EV" 2>&1 || { fail "etcd snapshot command failed"; return 1; }
  chmod 600 "$f"
  local sz; sz="$(stat -f %z "$f" 2>/dev/null || echo 0)"
  st="$(etcdutl snapshot status "$f" -w json 2>>"$EV")" || { fail "etcdutl snapshot status failed on $f"; return 1; }
  info "snapshot $(basename "$f") bytes=$sz status=$(printf '%s' "$st" | jq -c '{hash,revision,totalKey,totalSize,version}')"
  [ "$sz" -gt 104857600 ] && [ "$(printf '%s' "$st" | jq -r '.totalKey')" -gt 1000 ] \
    && pass "etcd snapshot readback: size and status OK ($f)" || { fail "etcd snapshot too small or empty"; return 1; }
  SNAPFILE="$f"
  if [ -z "$RCPT" ]; then
    warn "snapshot NOT encrypted (no recipient); plaintext stays until the retention script"
    return 0
  fi
  ( set -o noclobber; age -r "$RCPT" -o "$f.age" "$f" ) 2>>"$EV" || { fail "age encryption failed"; return 1; }
  chmod 600 "$f.age"
  local asz; asz="$(stat -f %z "$f.age" 2>/dev/null || echo 0)"
  if [ "$(head -c 21 "$f.age")" = "age-encryption.org/v1" ] && [ "$asz" -ge "$sz" ]; then
    pass "snapshot encrypted: $(basename "$f").age bytes=$asz sha256=$(shasum -a 256 "$f.age" | cut -c1-16) (plaintext retired by the retention script)"
    SNAPFILE_AGE="$f.age"
  else
    fail "encrypted snapshot looks wrong (header or size)"; return 1
  fi
}

# ---------- waits ----------
wait_for() {  # wait_for <seconds> <label> <command...>; polls every 30 s
  local s="$1" label="$2"; shift 2
  local end=$(( $(date +%s) + s ))
  while :; do
    if "$@" >/dev/null 2>&1; then pass "$label"; return 0; fi
    [ "$(date +%s)" -ge "$end" ] && { fail "$label: not reached within $((s/60)) min"; return 1; }
    sleep 30
  done
}
all_kubelets_at() { node_line | awk -F'\t' -v k="$1" '$2!="True"||$3!=k{bad=1} END{exit bad}'; }
cp_images_at() {
  local c; for c in kube-apiserver kube-controller-manager kube-scheduler; do
    kubectl -n kube-system get pods -l "k8s-app=$c" -o json | jq -e --arg v "v$1" \
      '(.items|length)==3 and all(.items[]; (.spec.containers[0].image|endswith(":"+$v)) and ([.status.conditions[]|select(.type=="Ready")|.status][0]=="True"))' >/dev/null || return 1
  done; }
readyz() { kubectl get --raw=/readyz | grep -qx ok; }
flux_ready() { [ -z "$(flux_notready)" ]; }
canary_q() { canary quiet; }
etcd_ok() { local f0=$FAILS; check_etcd; local r=$((FAILS - f0)); FAILS=$f0; [ $r = 0 ]; }
ceph_clean() { local f0=$FAILS; check_ceph; local r=$((FAILS - f0)); FAILS=$f0; [ $r = 0 ]; }
node_at() { node_line | awk -F'\t' -v n="$1" -v t="$2" '$1==n{ok=($2=="True" && $4==t)} END{exit !ok}'; }
osd_up_on() { kubectl -n rook-ceph exec deploy/rook-ceph-tools -- ceph osd tree -f json 2>/dev/null | jq -e --arg h "$1" \
  '([.nodes[]|select(.type=="host" and .name==$h)|.children[]] ) as $ids | [.nodes[]|select(.id as $i|$ids|index($i))|.status]|length>0 and all(.=="up")' >/dev/null; }

# ---------- rollback / halt ----------
halt() {
  say "HALT: $1"
  olog closed "HALT, no automatic rollback: $1"
  notify "HALT, human needed: $1"
  exit 5
}

rollback_k8s() {
  say "ROLLBACK: $1"
  local rlog="$BK/upgrade-k8s-rollback-$TAG-$TS.log"
  TCTL_TMO=3600 tctl -n "$SNAP_NODE" upgrade-k8s --from "$TO" --to "$FROM" --manifests-no-prune >"$rlog" 2>&1
  chmod 600 "$rlog"
  redact <"$rlog" | grep -E "update |error|Error" | tail -20 | sed 's/^/      /' >>"$EV"   # same filter as run_k8s
  # revert the talenv commit of this step on main (Git = what the cluster runs)
  local c wt; c="$(git -C "$REPO" log -1 --format=%H origin/main -- kubernetes/main/talos/talenv.yaml)"
  if git -C "$REPO" show "$c" -- kubernetes/main/talos/talenv.yaml | grep -q "^+kubernetesVersion: v$TO"; then
    wt="$(mktemp -d "${TMPDIR:-/tmp}/track-f-revert.XXXXXX")"
    ( git -C "$REPO" worktree add -q --detach "$wt" origin/main && cd "$wt" \
      && git revert --no-edit "$c" && git push -q origin HEAD:main ) >>"$EV" 2>&1 \
      && info "talenv commit ${c:0:8} reverted on main" || warn "talenv revert failed; revert ${c:0:8} by hand"
    git -C "$REPO" worktree remove --force "$wt" >/dev/null 2>&1 || true
  else warn "latest talenv commit ${c:0:8} is not this step's bump; nothing reverted"; fi
  local ok=1
  wait_for 1200 "rollback: all kubelets back on $FROM and Ready" all_kubelets_at "$FROM" || ok=0
  wait_for 600 "rollback: control-plane pods back on $FROM" cp_images_at "$FROM" || ok=0
  wait_for 1200 "rollback: home canary green" canary_q || ok=0
  if [ $ok = 1 ]; then olog rolled_back "rolled back to $FROM: $1"; notify "rolled back to v$FROM, cluster green: $1"; exit 4
  else halt "rollback to $FROM did not reach green: $1"; fi
}

rollback_node() {
  local ip; ip="$(node_ip "$NODE")"
  say "ROLLBACK node $NODE: $1"
  TCTL_TMO=120 tctl -n "$ip" rollback >>"$EV" 2>&1 || warn "talosctl rollback returned non-zero"
  if wait_for 900 "rollback: $NODE Ready on $FROM" node_at "$NODE" "$FROM"; then
    olog rolled_back "$NODE rolled back to Talos $FROM: $1"; notify "$NODE rolled back to Talos v$FROM: $1"; exit 4
  else halt "$NODE did not come back on $FROM after talosctl rollback (DR runbook §B.3)"; fi
}

# ---------- actions ----------
run_k8s() {
  local rc
  say "ACTION upgrade-k8s $FROM -> $TO (--manifests-no-prune)"
  TCTL_TMO=3600 tctl -n "$SNAP_NODE" upgrade-k8s --from "$FROM" --to "$TO" --manifests-no-prune >"$BK/upgrade-k8s-$TAG-$TS.log" 2>&1; rc=$?
  chmod 600 "$BK/upgrade-k8s-$TAG-$TS.log"
  if [ $rc != 0 ] && [ "$STEP" = F4 ]; then  # Sidero: safe to restart; once
    warn "upgrade-k8s exit $rc; restarting once"
    TCTL_TMO=3600 tctl -n "$SNAP_NODE" upgrade-k8s --from "$FROM" --to "$TO" --manifests-no-prune >>"$BK/upgrade-k8s-$TAG-$TS.log" 2>&1; rc=$?
  fi
  redact <"$BK/upgrade-k8s-$TAG-$TS.log" | grep -E "update |error|Error" | tail -20 | sed 's/^/      /' >>"$EV"
  olog executed "upgrade-k8s $FROM -> $TO exit $rc"
  local red=""
  [ $rc = 0 ] || red="upgrade-k8s exit $rc"
  [ -z "$red" ] && { wait_for 1200 "post: all 6 kubelets $TO and Ready" all_kubelets_at "$TO" || red="kubelets not on $TO within 20 min"; }
  [ -z "$red" ] && { wait_for 600 "post: apiserver/controller-manager/scheduler $TO on 3 CPs" cp_images_at "$TO" || red="control plane not on $TO within 10 min"; }
  [ -z "$red" ] && { wait_for 600 "post: apiserver /readyz ok" readyz || red="/readyz not ok within 10 min"; }
  [ -z "$red" ] && { wait_for 600 "post: etcd 3/3 healthy" etcd_ok || red="etcd not healthy within 10 min"; }
  [ -z "$red" ] && { wait_for 1200 "post: home canary green" canary_q || red="home canary red 20 min after kubelets"; }
  if [ -z "$red" ] && ! wait_for 900 "post: Flux all Ready" flux_ready; then
    # Argus C2: Flux can go red for reasons outside this step (e.g. an unrelated merge). Canary green = halt, no rollback.
    canary_q && halt "Flux not Ready within 15 min while the home canary is green: not rolled back. Not Ready: $(flux_notready)"
    red="Flux not Ready within 15 min and home canary red"
  fi
  if [ -n "$red" ]; then
    [ "$STEP" = F4 ] && halt "F4 red: $red. Restore = manual etcd restore from $SNAPFILE (runbook §F4)"
    rollback_k8s "$red"
  fi
  canary; check_ceph
  post_render_drift
  olog validated "Kubernetes $TO on all nodes; canary green; Flux Ready"
}

post_render_drift() {  # Git must render exactly what runs now (the downgrade guard, after the fact)
  local d="$WORK/render-post-$TAG-$TS" n ip cnt tot=0
  mkdir -m 700 "$d"; RENDERS="${RENDERS:-} $d"
  ( cd "$REPO/kubernetes/main/talos" && git -C "$REPO" fetch -q origin main && tmo 120 talhelper genconfig -o "$d" >/dev/null 2>&1 ) || { warn "post render failed"; return; }
  for n in $ALL_NODES; do
    ip="$(node_ip "$n")"
    TCTL_TMO=60 talosctl -e "$TEP" -n "$ip" apply-config --dry-run -f "$d/vdhinfra-$n.yaml" >"$d/apply-dryrun-$n.txt" 2>&1
    chmod 600 "$d/apply-dryrun-$n.txt"
    cnt="$(grep -cE '^[+-][^+-]' "$d/apply-dryrun-$n.txt")"; tot=$((tot + cnt))
    say "      render-vs-live $n diff_lines=$cnt"
  done
  [ $tot = 0 ] && pass "post: Git render equals live config on all 6 nodes (no downgrade on a later apply)" \
    || { warn "post: Git render differs from live on $tot lines; BLOCKS the next step until fixed (no rollback: service is green; lock kept)"; DRIFT=1; }
}

cnpg_switchover() {
  local tgt
  tgt="$(kubectl -n database get pods -l cnpg.io/cluster=postgres16,cnpg.io/instanceRole=replica -o json \
    | jq -r --arg n "$NODE" '[.items[]|select(.spec.nodeName!=$n)|select([.status.conditions[]|select(.type=="Ready")|.status][0]=="True")|.metadata.name][0] // empty')"
  [ -n "$tgt" ] || halt "no Ready CNPG replica off $NODE for switchover"
  say "ACTION cnpg switchover to $tgt (status.targetPrimary, as kubectl-cnpg promote does)"
  kubectl -n database patch cluster postgres16 --subresource=status --type=merge -p "{\"status\":{\"targetPrimary\":\"$tgt\"}}" >>"$EV" 2>&1
  wait_for 600 "cnpg: primary is $tgt and cluster healthy" sh -c \
    "kubectl -n database get cluster postgres16 -o jsonpath='{.status.currentPrimary} {.status.phase}' | grep -q '^$tgt Cluster in healthy state'" \
    || halt "cnpg switchover to $tgt not healthy within 10 min"
  olog executed "cnpg switchover off $NODE to $tgt"
}

run_talos() {
  local ip; ip="$(node_ip "$NODE")"
  case "$(placement "$NODE")" in *cnpg-primary*) cnpg_switchover ;; esac
  local last_cp=0
  if is_cp "$NODE" && [ "$(minor "$FROM")" = 1.13 ] && [ "$(minor "$TO")" = 1.14 ]; then
    [ "$(node_line | awk -F'\t' -v n="$NODE" -v t="$TO" '$1 ~ /master/ && $1!=n && $4==t' | wc -l | tr -d ' ')" = 2 ] && last_cp=1
  fi
  say "ACTION apply-config (no-reboot) + upgrade $NODE $FROM -> $TO"
  TCTL_TMO=120 tctl -n "$ip" apply-config --mode=no-reboot -f "$render_dir/vdhinfra-$NODE.yaml" >>"$EV" 2>&1 \
    || halt "apply-config on $NODE failed (no reboot happened)"
  TCTL_TMO=1500 tctl -n "$ip" upgrade -i "factory.talos.dev/metal-installer/$SCHEMATIC:v$TO" -m powercycle --timeout=20m \
    --progress plain >"$BK/talos-upgrade-$TAG-$TS.log" 2>&1
  local rc=$?; chmod 600 "$BK/talos-upgrade-$TAG-$TS.log"; tail -5 "$BK/talos-upgrade-$TAG-$TS.log" | sed 's/^/      /' >>"$EV"
  olog executed "talosctl upgrade $NODE $FROM -> $TO exit $rc"
  local red=""
  wait_for 900 "post: $NODE Ready on Talos $TO" node_at "$NODE" "$TO" || red="$NODE not Ready on $TO within 15 min"
  if [ -z "$red" ] && ! is_cp "$NODE"; then
    wait_for 900 "post: OSD on $NODE up" osd_up_on "$NODE" || red="OSD on $NODE not up within 15 min"
  fi
  if [ -z "$red" ] && is_cp "$NODE"; then
    wait_for 600 "post: etcd 3/3 healthy" etcd_ok || red="etcd not healthy within 10 min"
    [ -z "$red" ] && { wait_for 300 "post: apiserver /readyz ok" readyz || red="/readyz not ok"; }
  fi
  [ -z "$red" ] && { wait_for 1200 "post: home canary green" canary_q || red="home canary red 20 min after Ready"; }
  if [ -n "$red" ]; then
    [ $last_cp = 1 ] && halt "last CP on 1.14 (etcd 3.7): $red. Recovery = etcd restore from $SNAPFILE (runbook §F3.2)"
    rollback_node "$red"
  fi
  if ! is_cp "$NODE"; then  # a rollback here is one more reboot and more backfill: hold instead
    wait_for 3600 "post: Ceph back to all PGs active+clean" ceph_clean || halt "Ceph not clean 60 min after $NODE (hold; no rollback)"
  fi
  check_flux; check_cnpg
  olog validated "$NODE on Talos $TO; gates green"
}

# ---------- main ----------
cleanup() {
  local rc=$? d
  for d in ${RENDERS:-}; do  # plaintext machine configs: out of the work dir, retention script deletes them
    [ -d "$d" ] && mv "$d" "$ASIDE/" && info "render moved aside: $ASIDE/$(basename "$d")"
  done
  [ $DRY = 1 ] && { info "evidence: $EV"; return 0; }
  if [ "${LOCKED:-0}" = 1 ]; then
    if [ $rc = 5 ] || [ "${DRIFT:-0}" = 1 ]; then  # Argus C5: a halt or render drift keeps the lock; release by hand after review
      info "ops lock cluster-track-f KEPT (exit $rc, drift ${DRIFT:-0}); release: ops/ops lock release cluster-track-f"
    else "$MAINREPO/ops/ops" lock release cluster-track-f >>"$EV" 2>&1; fi
  fi
  [ "${NLOCKED:-0}" = 1 ] && "$NIGHTLOCK" clear >>"$EV" 2>&1
  info "evidence: $EV"
}
trap cleanup EXIT

if [ "$STEP" = snapshot ]; then
  check_tools; check_backup_dir; check_recipient
  [ $FAILS = 0 ] || exit 6
  snapshot || exit 6
  exit 0
fi

precheck
if [ $DRY = 1 ]; then
  [ $FAILS = 0 ] && { info "DRY RUN GREEN: a real run would start now (window aside)"; exit 0; }
  info "DRY RUN RED: $FAILS pre-check failure(s)"; exit 3
fi
[ $FAILS = 0 ] || { info "pre-check red, nothing changed"; exit 3; }

case "$STEP" in F2) risk=high ;; F3) risk=high ;; F4) risk=high ;; esac
CHG="$("$OPSLOG" change new cluster-track-f "$risk" --actor k8s-engineer --requested-by infra-ops \
  --summary "tsk-2026-12-06-301 track F $STEP ${NODE:+$NODE }v$FROM -> v$TO via hack/ops/track-f-step.sh; AGR-109: tests are the gate" 2>>"$EV" | grep -Eo 'chg-[0-9-]+' | tail -1)"
[ -n "$CHG" ] || { fail "opslog change new failed; not starting without a change record"; exit 3; }
info "change $CHG"
"$MAINREPO/ops/ops" lock acquire cluster-track-f --by k8s-engineer --reason "$CHG" >>"$EV" 2>&1 \
  && LOCKED=1 || { fail "ops lock cluster-track-f held"; olog closed "aborted: lock held"; exit 3; }
"$NIGHTLOCK" set "$CHG track-f $STEP" >>"$EV" 2>&1 && NLOCKED=1 || warn "night lock not set"
olog executed "pre-check green ($WARNS warn); lock + night lock taken"

SNAPFILE=""
snapshot || { olog closed "aborted: etcd snapshot readback red, nothing changed"; exit 6; }
olog executed "etcd snapshot $(basename "$SNAPFILE") taken and read back (etcdutl status ok)"

case "$STEP" in F2|F4) run_k8s ;; F3) run_talos ;; esac
olog closed "green: $STEP ${NODE:+$NODE }v$TO"
info "GREEN"
exit 0
