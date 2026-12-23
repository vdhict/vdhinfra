#!/usr/bin/env bash
# =============================================================================
# vdhwslin01: Forgejo Actions runner, one throwaway KVM VM per job
# chg-2026-10-05-031 (owner: k8s-engineer / Heph). GENERATED FILE: edit
# provision.in.sh + src/ and run ./build.sh; tests/run-all.sh checks it is
# in sync.
#
# Sander runs this ONCE with sudo on vdhwslin01. It is idempotent: a re-run
# skips what is already in place and prints every action it takes.
#
# Decisions it implements (Larry for the owner, 2026-10-13; AGR-114, AGR-115):
# - The box stays Sander's workstation on CLIENT-VLAN. CI isolation is
#   enforced ON THE HOST (KVM VM per job + nftables), not by LAB-VLAN 60.
#   This is a recorded deviation from Argus R4/R6 for Argus.
# - Registration scope = the token's scope: org VDHICT (owner 2026-11-03 via
#   Larry, reopening this change; Argus delta D1). No client data on the box.
# - Argus H2 (autologin opens the desktop on a team boot): OWNER RISK
#   ACCEPTANCE, Sander 2026-10-13 (machine is in his own office, low risk).
#   Autologin stays, and there is NO screen-lock hook. /run/team-boot is
#   still written: idle-poweroff needs it to tell team boots from his.
#
# What it sets up:
#   user `runner` (system, nologin, no sudo, groups: kvm)
#   forgejo-runner v13.2.1 vendor binary, sha256-pinned
#   qemu/KVM (qemu-base). libvirt is deliberately NOT used: qemu:///system
#     would make `runner` root-equivalent; qemu runs unprivileged as runner.
#   golden VM: Debian 13 cloud image (sha512-pinned) + docker, built once,
#     root-owned 0444, sha256-pinned; each job gets a fresh qcow2 overlay
#     that is destroyed after the job. No virtiofs/9p/vsock/USB, no host
#     docker socket, user-mode networking only (no bridge/tap).
#   runner mechanism: `forgejo-runner one-job --wait` on the HOST (token
#     stays on the host, 0600) against the VM's dockerd over an ssh-forwarded
#     socket; one job per VM.
#   nftables table inet vdh_runner (on top of the existing firewall):
#     inbound 22/2222 only from the Mini (the waker) and Sander's
#     MacBook (LAN + WireGuard peer, + --allow-ssh-from);
#     everything uid `runner` (qemu/VMs and the runner) sends: only tcp
#     80/443 to public addresses, tcp 443 to envoy-forge, DNS via the host
#     resolver; no RFC1918, no IPv6, no other host port.
#   vdh-runner-nft-guard.timer (every 1 min) + ExecStartPre: the runner stops
#     taking jobs as soon as table inet vdh_runner is missing or incomplete.
#   idle-poweroff.timer (every 5 min): powers off ONLY a team-started boot
#     (/run/team-boot with this boot_id), runner idle, no audio playback, no extra user
#     sessions (one local seat0 autologin <= 180 s after boot is ignored), no
#     local input for 60 min once input was seen, 15 min if none was (xhci_hcd interrupts, vdh-input-sampler.service),
#     uptime >= 15 min, no live provisioning lock. Never a boot Sander started.
#   provisioning lock /run/vdh-runner/provisioning (chg-2026-11-28-101):
#     (re)written before every step after preflight, removed after a
#     successful run. idle-poweroff KEEPs while it is < 2 h old, so a timer
#     tick between writing the new guard and restarting the sampler cannot
#     power the box off mid-provisioning. A failed run leaves it to go stale.
#   initramfs: controller's dropbear PUBLIC key + the vdh-teamboot wrapper
#     (marks ssh-unlocked boots as team boots); rebuilds the initramfs.
#   LUKS: NOT by default (2026-11-03). The Mini waker unlocks with the existing
#     passphrase over the remote-unlock dropbear. The old controller keyslot
#     step stays available only via --steps ...,keyslot.
#
# Usage (as root; normally via the sudo-window wrapper vdh-provision-tonight):
#   sudo ./provision.sh --forge-url https://forge.<domain> \
#     --envoy-forge-ip 172.16.2.251 --reg-token - \
#     --controller-pubkey '<the Mini's vdhwslin01_unlock_mini public key>'
#   --reg-token -   asks for the one-time registration token (hidden prompt).
#   --dry-run       detect and print the plan, change nothing.
#   --steps a,b     run only these steps (see STEPS below).
#   --uninstall     remove everything this script added (see uninstall()).
# =============================================================================
set -euo pipefail
umask 022

RUNNER_VERSION=13.2.1
RUNNER_URL="https://code.forgejo.org/forgejo/runner/releases/download/v${RUNNER_VERSION}/forgejo-runner-${RUNNER_VERSION}-linux-amd64"
RUNNER_SHA256=bb369fe1ecb50fdc983c0b1d993f19b0920df6e5864511892b3cdbf16d858b34
BASE_NAME=debian-13-genericcloud-amd64-20261026-2643.qcow2
BASE_URL="https://cloud.debian.org/images/cloud/trixie/20261026-2643/${BASE_NAME}"
BASE_SHA512=3ace18e33bdd036edb49d1f79342bd01d2ab980e35194edb0b410435cd543538d286a0bd13bbb0835f7862306e3d385ce2f6a70d8ecf0bd961111166adbc1b8e
RUNNER_NAME=vdhwslin01
# Job image pinned by digest (OCI index of node:24-bookworm, measured 2026-11-03; Argus D4).
# The golden VM pre-pulls the same reference (src/vm-golden-build.sh).
JOB_IMAGE="node:24-bookworm@sha256:e7add2a490bb17d97b485b8641bd88455fff7839ade0f5eba493c3508124d413"
RUNNER_LABELS="docker:docker://${JOB_IMAGE},x86-linux:docker://${JOB_IMAGE}"
# Registration scope = the scope of the registration token: org VDHICT only
# (owner 2026-11-03 via Larry; Argus D1). Never also register mypka-bot here (A3).
RUNNER_SCOPE=vdhict
KEY_COMMENT=vdhwslin01-waker
# Inbound 22/2222 allow-list (host addresses only, never subnets):
#   the Mini, where the waker runs (2026-11-03: no cluster component any more,
#   so the worker nodes .81-.83 are NOT allowed; Argus D5)
SSH_ALLOW_MINI=(172.16.2.201)
#   Sander's MacBook, where the agent access lives (SOP-023): Wi-Fi + wired,
#   both DHCP-reserved (Larry/Atlas 2026-10-13)
SSH_ALLOW_MACBOOK=(172.16.3.108 172.16.3.23)
#   Sander's MacBook WireGuard peer addresses (Hermod 2026-10-13): the peer
#   IPs only, never the server subnets 192.168.12.0/24 / 192.168.4.0/24.
#   192.168.12.6 = VDHNGFW peer "Macbook", 192.168.4.6 = VDHVPN02 peer "MacBook Sander".
SSH_ALLOW_MACBOOK_WG_PEERS=(192.168.12.6 192.168.4.6)
SSH_ALLOW=("${SSH_ALLOW_MINI[@]}" "${SSH_ALLOW_MACBOOK[@]}" "${SSH_ALLOW_MACBOOK_WG_PEERS[@]}")
BOX_IP=172.16.3.205
UNLOCK_PORT=2222
STEPS_ALL=(preflight packages user binary payload vmkey firewall golden register services initramfs keyslot report)
# Default run: everything except keyslot. The Mini waker unlocks with the existing
# passphrase over the remote-unlock dropbear (chg-2026-10-21-003), so no extra
# LUKS keyslot is added unless someone asks for it with --steps (Argus D2).
STEPS_DEFAULT=(preflight packages user binary payload vmkey firewall golden register services initramfs report)

FORGE_URL=""; FORGE_HOST=""; ENVOY_FORGE_IP=""; REG_TOKEN=""; CTRL_PUBKEY=""
LUKS_DEV=""; DRY=0; UNINSTALL=0; REBUILD_GOLDEN=0; STEPS=()
REMOTE_UNLOCK_DIR=${REMOTE_UNLOCK_DIR:-/etc/remote-unlock}   # env override is for tests/remote-unlock.test.sh
REMOTE_UNLOCK_BACKUP_DIR=${REMOTE_UNLOCK_BACKUP_DIR:-/var/backups/vdh-runner}
REMOTE_UNLOCK_HOSTKEY=${REMOTE_UNLOCK_DIR}/dropbear_ed25519_host_key
INITRD_SSHD=""; INITRD_KEYFILE=""; DNS_STUB=0; DNS_SERVERS=()
# Provisioning lock honoured by src/idle-poweroff.sh (rule 2b). Tests re-point both after sourcing.
PROV_LOCK=/run/vdh-runner/provisioning
PROV_PROC=/proc
PROV_LOCK_SAID=0

say()  { echo "==> $*"; }
info() { echo "    $*"; }
warn() { echo "WARN: $*" >&2; }
die()  { echo "ERROR: $*" >&2; exit 1; }

# run <cmd...>: print, then execute (or only print in --dry-run).
run() {
  if (( DRY )); then printf '[dry-run]'; printf ' %q' "$@"; echo; return 0; fi
  printf '+'; printf ' %q' "$@"; echo
  "$@"
}

# write_file <dest> <mode> <owner:group>; content on stdin. Idempotent.
write_file() {
  local dest="$1" mode="$2" owner="$3" content
  content="$(cat; echo x)"; content="${content%x}"
  [[ ! -L "$dest" ]] || die "$dest is a symlink; refusing to write through it"
  if [[ -f "$dest" ]] && cmp -s <(printf '%s' "$content") "$dest" \
     && [[ "$(stat -c '%a %U:%G' "$dest")" == "${mode#0} ${owner}" ]]; then
    info "unchanged: $dest"; return 0
  fi
  if (( DRY )); then
    info "[dry-run] would write $dest ($(printf '%s' "$content" | wc -c) bytes, mode $mode, $owner)"
    return 0
  fi
  install -d -m 0755 "$(dirname "$dest")"
  printf '%s' "$content" > "$dest"
  chmod "$mode" "$dest"; chown "$owner" "$dest"
  info "wrote: $dest"
}

# F1 (Argus): root never creates, chowns, chmods or writes into a path that
# `runner` controls. Runner-owned dirs are created BY runner; an existing one
# is only checked (directory, not a symlink, owned by runner), never changed.
runner_dir() { # runner_dir <path> <mode>
  local p="$1" m="$2"
  [[ ! -L "$p" ]] || die "$p is a symlink; refusing (F1)"
  if [[ -e "$p" ]]; then
    [[ -d "$p" && "$(stat -c %U "$p")" == runner ]] || die "$p exists but is not a runner-owned directory; refusing (F1)"
    info "exists: $p"; return 0
  fi
  run runuser -u runner -- install -d -m "$m" "$p"
}

want_step() { local s; for s in "${STEPS[@]}"; do [[ "$s" == "$1" ]] && return 0; done; return 1; }

usage() { sed -n '2,60p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

parse_args() {
  local steps_csv=""
  while (( $# )); do
    case "$1" in
      --forge-url) FORGE_URL="${2:?}"; shift 2 ;;
      --envoy-forge-ip) ENVOY_FORGE_IP="${2:?}"; shift 2 ;;
      --reg-token) REG_TOKEN="${2:?}"; shift 2 ;;
      --controller-pubkey) CTRL_PUBKEY="${2:?}"; shift 2 ;;
      --allow-ssh-from) SSH_ALLOW+=("${2:?}"); shift 2 ;;
      --luks-device) LUKS_DEV="${2:?}"; shift 2 ;;
      --box-ip) BOX_IP="${2:?}"; shift 2 ;;
      --steps) steps_csv="${2:?}"; shift 2 ;;
      --rebuild-golden) REBUILD_GOLDEN=1; shift ;;
      --dry-run) DRY=1; shift ;;
      --uninstall) UNINSTALL=1; shift ;;
      -h|--help) usage 0 ;;
      *) die "unknown argument: $1 (see --help)" ;;
    esac
  done
  if [[ -n "$steps_csv" ]]; then
    IFS=, read -r -a STEPS <<<"$steps_csv"
    local s ok
    for s in "${STEPS[@]}"; do
      ok=0; for a in "${STEPS_ALL[@]}"; do [[ "$s" == "$a" ]] && ok=1; done
      (( ok )) || die "unknown step: $s (valid: ${STEPS_ALL[*]})"
    done
    want_step preflight || STEPS=(preflight "${STEPS[@]}")
  else
    STEPS=("${STEPS_DEFAULT[@]}")
  fi
}

is_ipv4() { [[ "$1" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; }

# ---------------------------------------------------------------------------
# Embedded payloads (generated from src/ by build.sh; do not edit here)
# ---------------------------------------------------------------------------
# --- from src/vm-dispatch.sh (sha256 cdc5f906e43d176c)
payload_vm_dispatch() {
cat <<'VDH_PAYLOAD_EOF'
#!/usr/bin/env bash
# vdhwslin01 runner dispatcher (chg-2026-10-05-031, Argus R5/R7).
# Installed as /usr/local/libexec/vdh-runner/vm-dispatch; runs as user
# `runner` under forgejo-runner-vm.service.
#
# The mechanism, one job per throwaway KVM VM:
#   1. a fresh qcow2 overlay on the read-only golden image (sha256-checked);
#   2. boot it with qemu/KVM, user-mode networking only (no bridge, no tap,
#      no virtiofs/9p/vsock, no USB), ssh forwarded to 127.0.0.1 only;
#   3. forward the VM's docker socket to the host over that ssh link, at the
#      SAME path the VM uses (/run/forgejo-runner/docker.sock), so
#      forgejo-runner talks to the VM's dockerd and the socket it mounts into
#      job containers is the VM's own, never the host's;
#   4. `forgejo-runner one-job --wait` on the HOST: it holds the runner token
#      (/var/lib/forgejo-runner/.runner, 0600, never inside a VM), takes ONE
#      job, runs it in the VM's docker and exits;
#   5. destroy the VM and its overlay; loop.
# The VM is warm while waiting, so a job starts without a boot delay.
set -euo pipefail

STATE_DIR=/run/forgejo-runner
WORK_DIR=/var/lib/forgejo-runner/vm
GOLDEN=/var/lib/vdh-runner-golden/golden.qcow2
GOLDEN_SHA=/etc/vdh-runner/golden.sha256
VM_KEY=/var/lib/forgejo-runner/.ssh/vm_ed25519
VM_KNOWN_HOSTS=/etc/vdh-runner/vm_known_hosts
RUNNER_CFG=/etc/vdh-runner/runner.yaml
SOCK=/run/forgejo-runner/docker.sock
FWD_PORT=40022
VM_CPUS=12
VM_MEM=24G
RUNNER_FILE=/var/lib/forgejo-runner/.runner
# shellcheck disable=SC1091
[[ -r /etc/vdh-runner/vm.env ]] && . /etc/vdh-runner/vm.env

log() { echo "vm-dispatch: $*"; }

vm_ssh() {
  ssh -F /dev/null -i "$VM_KEY" -p "$FWD_PORT" \
    -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes \
    -o UserKnownHostsFile="$VM_KNOWN_HOSTS" -o HostKeyAlias=vdh-job-vm \
    -o ConnectTimeout=5 -o LogLevel=ERROR "$@"
}

# qemu runs in the background from bash, NOT with -daemonize: qemu applies
# -sandbox before it daemonizes, and spawn=deny (fork) and elevateprivileges=deny
# (setsid) make -daemonize exit 1 silently before the serial log exists
# (chg-2026-11-06-005 run 4; repro in a pod with qemu 11.1.3). qemu_started
# waits for qemu's own -pidfile to name the pid bash started; if qemu exits
# first it fails with qemu's exit code and the console tail.
# Same function in vm-golden-build and vm-dispatch (tests/qemu-start.test.sh).
qemu_started() { # qemu_started <pid> <pidfile> <console log>
  local pid="$1" pf="$2" con="$3" rc=0
  for _ in $(seq 1 60); do
    if [[ -s "$pf" && "$(cat "$pf" 2>/dev/null)" == "$pid" ]]; then return 0; fi
    if ! kill -0 "$pid" 2>/dev/null; then
      wait "$pid" 2>/dev/null || rc=$?
      echo "qemu (pid $pid) exited rc=${rc} before writing its pidfile; console tail:"
      tail -c 2000 "$con" 2>/dev/null | tr -cd '\11\12\15\40-\176'; echo
      return 1
    fi
    sleep 0.5
  done
  echo "qemu (pid $pid) wrote no pidfile in 30 s"
  return 1
}

# Argus F4: never signal a pid that is not a qemu (a stale pidfile or a reused
# pid). /proc/<pid>/comm of qemu-system-x86_64 reads "qemu-system-x86".
qemu_is_ours() { # qemu_is_ours <pid>
  local c
  c="$(cat "/proc/$1/comm" 2>/dev/null)" || return 1
  [[ "$c" == qemu-system-* ]]
}
# Argus F3: qemu died after it wrote its pidfile (e.g. KVM open failed); say so
# with its exit code and the console tail instead of an ssh timeout.
qemu_died() { # qemu_died <pid> <console log>
  local pid="$1" con="$2" rc=0
  wait "$pid" 2>/dev/null || rc=$?
  echo "qemu (pid $pid) exited rc=${rc} while waiting for ssh; console tail:"
  tail -c 2000 "$con" 2>/dev/null | tr -cd '\11\12\15\40-\176'; echo
}

tunnel_pid=""
qemu_pid=""
cleanup_vm() {
  if [[ -n "$tunnel_pid" ]] && kill -0 "$tunnel_pid" 2>/dev/null; then
    kill "$tunnel_pid" 2>/dev/null || true
  fi
  tunnel_pid=""
  if [[ -f "${STATE_DIR}/qemu.pid" ]]; then
    local pid; pid="$(cat "${STATE_DIR}/qemu.pid")"
    if [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null; then
      if qemu_is_ours "$pid"; then
        kill -TERM "$pid" 2>/dev/null || true
        for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
        qemu_is_ours "$pid" && kill -KILL "$pid" 2>/dev/null
      else
        log "pidfile pid $pid is not a qemu; not signalled"
      fi
    fi
  fi
  # Our own background qemu child: kill it by the pid bash recorded and reap it.
  if [[ -n "$qemu_pid" ]]; then
    if ! kill -0 "$qemu_pid" 2>/dev/null; then
      wait "$qemu_pid" 2>/dev/null || true
    elif qemu_is_ours "$qemu_pid"; then
      kill -TERM "$qemu_pid" 2>/dev/null || true
      for _ in $(seq 1 20); do kill -0 "$qemu_pid" 2>/dev/null || break; sleep 0.5; done
      qemu_is_ours "$qemu_pid" && kill -KILL "$qemu_pid" 2>/dev/null
      wait "$qemu_pid" 2>/dev/null || true
    else
      log "child pid $qemu_pid is not a qemu; not signalled"
    fi
  fi
  qemu_pid=""
  # Literal paths only (no rm of variables).
  rm -f -- /run/forgejo-runner/qemu.pid /run/forgejo-runner/docker.sock
  rm -f -- /var/lib/forgejo-runner/vm/job.qcow2
}

on_exit() {
  rm -f -- /run/forgejo-runner/job-active
  cleanup_vm
}
trap on_exit EXIT
trap 'exit 143' TERM INT

golden_ok() {
  [[ -r "$GOLDEN" && -r "$GOLDEN_SHA" ]] || { log "golden image or its pin missing"; return 1; }
  local want have
  want="$(cut -d' ' -f1 "$GOLDEN_SHA")"
  have="$(sha256sum "$GOLDEN" | cut -d' ' -f1)"
  [[ -n "$want" && "$want" == "$have" ]] || { log "golden sha256 mismatch (have ${have}, pinned ${want})"; return 1; }
}

start_vm() {
  mkdir -p "$WORK_DIR"
  qemu-img create -q -f qcow2 -F qcow2 -b "$GOLDEN" /var/lib/forgejo-runner/vm/job.qcow2
  # smm=off: with SMM the guest resets right after GRUB (see vm-golden-build).
  # -no-reboot: a guest reset ends qemu, so wait_vm fails instead of a loop.
  qemu-system-x86_64 \
    -name vdh-job-vm -machine q35,accel=kvm,smm=off -cpu host -no-reboot \
    -smp "$VM_CPUS" -m "$VM_MEM" \
    -nodefaults -no-user-config -display none -vga none \
    -serial "file:${STATE_DIR}/vm-console.log" \
    -drive file=/var/lib/forgejo-runner/vm/job.qcow2,if=virtio,format=qcow2,discard=unmap \
    -netdev "user,id=n0,ipv6=off,hostfwd=tcp:127.0.0.1:${FWD_PORT}-:22" \
    -device virtio-net-pci,netdev=n0 \
    -device virtio-rng-pci \
    -sandbox on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny \
    -pidfile "${STATE_DIR}/qemu.pid" </dev/null &
  qemu_pid=$!
  # Not in $(...): wait needs qemu to be a child of THIS shell to get its exit code.
  qemu_started "$qemu_pid" "${STATE_DIR}/qemu.pid" "${STATE_DIR}/vm-console.log" || { log "VM did not start"; return 1; }
}

wait_vm() {
  for _ in $(seq 1 90); do
    if vm_ssh fr@127.0.0.1 true 2>/dev/null; then return 0; fi
    if ! kill -0 "$qemu_pid" 2>/dev/null; then qemu_died "$qemu_pid" "${STATE_DIR}/vm-console.log"; exit 1; fi
    sleep 2
  done
  log "VM ssh did not come up in 180s"; return 1
}

open_docker_tunnel() {
  vm_ssh -N -o ExitOnForwardFailure=yes -o StreamLocalBindUnlink=yes \
    -L "${SOCK}:/run/forgejo-runner/docker.sock" fr@127.0.0.1 &
  tunnel_pid=$!
  for _ in $(seq 1 60); do
    if curl -fsS --max-time 2 --unix-socket "$SOCK" http://vm/_ping >/dev/null 2>&1; then return 0; fi
    if ! kill -0 "$qemu_pid" 2>/dev/null; then qemu_died "$qemu_pid" "${STATE_DIR}/vm-console.log"; exit 1; fi
    sleep 1
  done
  log "VM docker did not answer in 60s"; return 1
}

# Reads runner output; marks the job active when a task is taken.
watch_runner() {
  local line
  while IFS= read -r line; do
    echo "$line"
    if [[ ! -e "${STATE_DIR}/job-active" && "$line" =~ task\ [0-9]+\ repo\ is ]]; then
      date +%s > "${STATE_DIR}/job-active"
      log "job started"
    fi
  done
}

# The forge as THIS service sees it (hosts pin -> envoy-forge). No VM is
# booted until it answers, so a missing envoy-forge or registration costs no
# CPU on the workstation.
forge_ok() {
  local url
  [[ -s "$RUNNER_FILE" ]] || { log "not registered yet (.runner missing)"; return 1; }
  url="$(sed -n 's/.*"address"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$RUNNER_FILE" | head -n1)"
  [[ -n "$url" ]] || { log "no address in .runner"; return 1; }
  curl -fsS -m 8 -o /dev/null "${url%/}/api/healthz" || { log "forge ${url} not reachable via envoy-forge yet"; return 1; }
}

while true; do
  cleanup_vm
  if ! forge_ok; then sleep 120; continue; fi
  if ! golden_ok; then log "not taking jobs; retry in 300s"; sleep 300; continue; fi
  if ! start_vm || ! wait_vm || ! open_docker_tunnel; then
    log "VM start failed; retry in 60s"; cleanup_vm; sleep 60; continue
  fi
  log "VM ready; waiting for one job"
  set +e
  forgejo-runner one-job --wait --config "$RUNNER_CFG" 2>&1 | watch_runner
  rc=${PIPESTATUS[0]}
  set -e
  if [[ -e "${STATE_DIR}/job-active" ]]; then
    date +%s > "${STATE_DIR}/last-job-end"
    rm -f -- /run/forgejo-runner/job-active
    log "job finished rc=${rc}; destroying VM"
  else
    log "runner exited without a job rc=${rc}"
    sleep 30
  fi
done
VDH_PAYLOAD_EOF
}
# --- from src/vm-golden-build.sh (sha256 cf02f0cbe04ff46a)
payload_vm_golden_build() {
cat <<'VDH_PAYLOAD_EOF'
#!/usr/bin/env bash
# vdhwslin01 golden VM build (chg-2026-10-05-031, Argus R5).
# Installed as /usr/local/libexec/vdh-runner/vm-golden-build; provision.sh
# runs it as user `runner` (same nftables egress limits as jobs).
#
#   vm-golden-build <verified-base.qcow2> <out.qcow2> <known_hosts-out>
#   vm-golden-build --check-console <console.log>   (pass 1 marker check only; tests)
#   vm-golden-build --check-preload <answer.txt>    (pass 2 pre-load check only; tests)
#
# Boots the checksum-verified Debian 13 cloud image once with a NoCloud seed:
# installs docker.io, makes dockerd also listen on /run/forgejo-runner/
# docker.sock, adds user `fr` (docker group) with the host's VM key, disables
# cloud-init and powers off. Then boots the result once more WITHOUT a seed to
# prove ssh + docker work and to record the VM host key, and flattens it.
# provision.sh installs the output root-owned 0444 and pins its sha256.
set -euo pipefail

# Compliance tool pre-load (wq-204, chg-2026-11-06-005). Job steps that fetch
# a tool AFTER the docker buildx image builds fail with "fetch failed" (runs
# 280-282, 476, 488, 489); the same hosts answer before the builds. The pinned
# osv-scanner is fetched here, at golden build time, and checked in pass 2.
# Jobs see it read-only at /opt/vdh-preload (runner.yaml valid_volumes +
# options) with PP_COMPLIANCE_PRELOAD=/opt/vdh-preload (runner.yaml envs).
# The pin must equal compliance/compliance.yaml osv-scanner linux_amd64 in the
# passkey-point repo; run.ts refuses a file whose sha256 differs.
PRELOAD_DIR=/opt/vdh-preload
OSV_VERSION=2.6.0
OSV_URL="https://github.com/google/osv-scanner/releases/download/v${OSV_VERSION}/osv-scanner_linux_amd64"
OSV_SHA256=ca69b3d3cd08f889a49dc0a383122f71cc528b83803671df5fd874d97485b108
# The semgrep-rules archive (passkey-point 2d18851 scripts/compliance/sast.ts
# fetchRules reads PP_COMPLIANCE_PRELOAD/semgrep-rules-<commit>.tar.gz) is
# fetched from the same URL that code downloads from, kept only if its bytes
# match SEMGREP_RULES_SHA256, and checked in pass 2. The real pin in
# passkey-point is the rule tree sha256 (compliance.yaml tool.semgrep.rules
# tree_sha256, over the javascript + typescript rule files after extraction);
# SEMGREP_RULES_TREE_SHA256 records it, and tests/wq204.test.sh checks it
# against compliance.yaml and, when a copy of the archive is at hand, against
# the archive. Data, not a program: mode 0644.
SEMGREP_RULES_COMMIT=a84ff9cc2453ca91d581380de4b8b3f272f6f4be
SEMGREP_RULES_URL="https://github.com/semgrep/semgrep-rules/archive/${SEMGREP_RULES_COMMIT}.tar.gz"
SEMGREP_RULES_SHA256=b227c2d234ffd9c84c4dbd6619a5897a7192637c141baeace3bfc37b0715a887
SEMGREP_RULES_TREE_SHA256=19ebf9085065cbcbca7fb218de3715cf65de76c8425d0c920b74765237db898a
# syft (wq-249/wq-260, chg-2026-10-05-031 run 511 sbom "fetch failed"): passkey-point
# 22ce31f scripts/compliance/tool-preload.ts reads PP_COMPLIANCE_PRELOAD/
# syft_<version>_linux_amd64.tar.gz, the unmodified release asset; the pin must
# equal compliance/compliance.yaml tool.syft linux_amd64 (and the upstream
# syft_1.54.0_checksums.txt). Archive, not unpacked here: mode 0644.
SYFT_VERSION=1.54.0
SYFT_FILE="syft_${SYFT_VERSION}_linux_amd64.tar.gz"
SYFT_URL="https://github.com/anchore/syft/releases/download/v${SYFT_VERSION}/${SYFT_FILE}"
SYFT_SHA256=54a87372498168b2d033e876fd41fa4e8035b872699e525a57046e1f2f09c860

# Pass 1 is good only if the serial console shows exactly one of each marker,
# in this order by line number: GRUB "Booting" < kernel banner < cloud-init
# "finished" < "reboot: Power down", the power-down line is the last kernel
# line, and there is no "Kernel panic" or "reboot: Restarting system" anywhere
# (Argus F1, 2026-11-24). qemu exits 0 on a guest reset as well (-no-reboot), so
# the exit code alone proves nothing. Anything else is RED (fail closed). No
# duration check: run 3 (2026-11-24) finished cleanly in 109 s.
console_ok() {
  local f="$1" ng nk nf np lg lk lf lp bad last
  [[ -r "$f" ]] || { echo "no console log"; return 1; }
  ng="$(grep -ac 'Booting `Debian' "$f" || true)"
  nk="$(grep -ac '] Linux version ' "$f" || true)"
  nf="$(grep -acE 'Cloud-init v\. [^ ]+ finished at ' "$f" || true)"
  np="$(grep -ac 'reboot: Power down' "$f" || true)"
  lg="$(grep -an 'Booting `Debian' "$f" | head -n1 | cut -d: -f1 || true)"
  lk="$(grep -an '] Linux version ' "$f" | head -n1 | cut -d: -f1 || true)"
  lf="$(grep -anE 'Cloud-init v\. [^ ]+ finished at ' "$f" | head -n1 | cut -d: -f1 || true)"
  lp="$(grep -an 'reboot: Power down' "$f" | head -n1 | cut -d: -f1 || true)"
  bad="$(grep -acE 'Kernel panic|reboot: Restarting system' "$f" || true)"
  last="$(grep -anE '^\[ *[0-9]+\.[0-9]+\] ' "$f" | tail -n1 | cut -d: -f1 || true)"
  echo "console: ${ng} GRUB boot(s), ${nk} kernel banner(s), cloud-init finished line ${lf:-none}, power down line ${lp:-none}; finished x${nf}, power down x${np}, panic/restart x${bad}, GRUB line ${lg:-none}, banner line ${lk:-none}, last kernel line ${last:-none}"
  [[ "$ng" == 1 && "$nk" == 1 && "$nf" == 1 && "$np" == 1 && "$bad" == 0 ]] || return 1
  (( lg < lk && lk < lf && lf < lp )) && [[ "$last" == "$lp" ]]
}
# qemu runs in the background from bash, NOT with -daemonize: qemu applies
# -sandbox before it daemonizes, and spawn=deny (fork) and elevateprivileges=deny
# (setsid) make -daemonize exit 1 silently before the serial log exists
# (chg-2026-11-06-005 run 4; repro in a pod with qemu 11.1.3). qemu_started
# waits for qemu's own -pidfile to name the pid bash started; if qemu exits
# first it fails with qemu's exit code and the console tail.
# Same function in vm-golden-build and vm-dispatch (tests/qemu-start.test.sh).
qemu_started() { # qemu_started <pid> <pidfile> <console log>
  local pid="$1" pf="$2" con="$3" rc=0
  for _ in $(seq 1 60); do
    if [[ -s "$pf" && "$(cat "$pf" 2>/dev/null)" == "$pid" ]]; then return 0; fi
    if ! kill -0 "$pid" 2>/dev/null; then
      wait "$pid" 2>/dev/null || rc=$?
      echo "qemu (pid $pid) exited rc=${rc} before writing its pidfile; console tail:"
      tail -c 2000 "$con" 2>/dev/null | tr -cd '\11\12\15\40-\176'; echo
      return 1
    fi
    sleep 0.5
  done
  echo "qemu (pid $pid) wrote no pidfile in 30 s"
  return 1
}

# Argus F4: never signal a pid that is not a qemu (a stale pidfile or a reused
# pid). /proc/<pid>/comm of qemu-system-x86_64 reads "qemu-system-x86".
qemu_is_ours() { # qemu_is_ours <pid>
  local c
  c="$(cat "/proc/$1/comm" 2>/dev/null)" || return 1
  [[ "$c" == qemu-system-* ]]
}
# Argus F3: qemu died after it wrote its pidfile (e.g. KVM open failed); say so
# with its exit code and the console tail instead of an ssh timeout.
qemu_died() { # qemu_died <pid> <console log>
  local pid="$1" con="$2" rc=0
  wait "$pid" 2>/dev/null || rc=$?
  echo "qemu (pid $pid) exited rc=${rc} while waiting for ssh; console tail:"
  tail -c 2000 "$con" 2>/dev/null | tr -cd '\11\12\15\40-\176'; echo
}
# wq-204: the pass 2 answer of
#   stat -c '%U:%G %a' DIR OSV RULES SYFT && sha256sum OSV RULES SYFT
# must be exactly seven lines: the dir root:root 755, osv-scanner root:root 755,
# the rules archive root:root 644, the syft archive root:root 644,
# "<OSV_SHA256>  <OSV>", "<SEMGREP_RULES_SHA256>  <RULES>" and
# "<SYFT_SHA256>  <SYFT>". Anything else (missing, other owner or mode, other
# hash, extra lines) is RED.
SEMGREP_RULES_FILE="semgrep-rules-${SEMGREP_RULES_COMMIT}.tar.gz"
preload_ok() { # preload_ok <ssh output>
  local want
  want="root:root 755"$'\n'"root:root 755"$'\n'"root:root 644"$'\n'"root:root 644"$'\n'"${OSV_SHA256}  ${PRELOAD_DIR}/osv-scanner_linux_amd64"$'\n'"${SEMGREP_RULES_SHA256}  ${PRELOAD_DIR}/${SEMGREP_RULES_FILE}"$'\n'"${SYFT_SHA256}  ${PRELOAD_DIR}/${SYFT_FILE}"
  [[ "$1" == "$want" ]]
}
if [[ "${1:-}" == --check-console ]]; then
  console_ok "${2:?console log}"; exit
fi
if [[ "${1:-}" == --check-preload ]]; then
  preload_ok "$(cat "${2:?pass 2 preload answer}")"; exit
fi

base="${1:?base image}"; out="${2:?output image}"; kh_out="${3:?known_hosts output}"

# A fresh work dir per build: nothing is overwritten or deleted. Old run-*
# dirs (a few GB each) can be cleared by hand after a rebuild.
B="/var/lib/forgejo-runner/golden-build/run-$(date +%Y%m%dT%H%M%S)"
VM_KEY=/var/lib/forgejo-runner/.ssh/vm_ed25519
FWD_PORT=40023
mkdir -p "$B/seed"
log() { echo "vm-golden-build: $*"; }

pubkey="$(cat "${VM_KEY}.pub")"
cat > "$B/seed/meta-data" <<EOF
instance-id: vdh-golden-$(date +%Y%m%d%H%M%S)
local-hostname: vdh-job-vm
EOF
cat > "$B/seed/user-data" <<EOF
#cloud-config
disable_root: true
ssh_pwauth: false
users:
  - name: fr
    groups: [docker]
    shell: /bin/bash
    lock_passwd: true
    ssh_authorized_keys:
      - ${pubkey}
package_update: true
package_upgrade: true
packages: [docker.io, ca-certificates, curl]
write_files:
  - path: /etc/systemd/system/docker.service.d/10-vdh.conf
    content: |
      [Service]
      ExecStart=
      ExecStart=/usr/sbin/dockerd -H fd:// -H unix:///run/forgejo-runner/docker.sock --containerd=/run/containerd/containerd.sock
  - path: /etc/tmpfiles.d/forgejo-runner.conf
    content: |
      d /run/forgejo-runner 0755 root root -
  # 2026-12-21: Docker Hub's anonymous pull limit (100 per window per office IP) turned every CI job red
  # in 0-2 s, because each throwaway VM pulls its job image again. mirror.gcr.io is Google's free
  # no-account mirror of docker.io; dockerd falls back to Hub when the mirror lacks an image.
  - path: /etc/docker/daemon.json
    content: |
      {"ipv6": false, "log-driver": "local", "registry-mirrors": ["https://mirror.gcr.io"]}
runcmd:
  - [systemd-tmpfiles, --create, /etc/tmpfiles.d/forgejo-runner.conf]
  - [systemctl, daemon-reload]
  - [systemctl, enable, --now, docker]
  # same digest as JOB_IMAGE in provision.in.sh (tests/run-all.sh checks they match)
  - [docker, pull, "node:24-bookworm@sha256:e7add2a490bb17d97b485b8641bd88455fff7839ade0f5eba493c3508124d413"]
  # wq-204 pre-load; a wrong sha256 leaves no file (pass 2 then fails the build)
  - [install, -d, -o, root, -g, root, -m, "0755", ${PRELOAD_DIR}]
  - [curl, -fsSL, --proto, "=https", --retry, "3", -o, ${PRELOAD_DIR}/.osv.part, "${OSV_URL}"]
  - [sh, -c, "echo '${OSV_SHA256}  ${PRELOAD_DIR}/.osv.part' | sha256sum -c - && chmod 0755 ${PRELOAD_DIR}/.osv.part && mv -f ${PRELOAD_DIR}/.osv.part ${PRELOAD_DIR}/osv-scanner_linux_amd64"]
  - [curl, -fsSL, --proto, "=https", --retry, "3", -o, ${PRELOAD_DIR}/.semgrep-rules.part, "${SEMGREP_RULES_URL}"]
  - [sh, -c, "echo '${SEMGREP_RULES_SHA256}  ${PRELOAD_DIR}/.semgrep-rules.part' | sha256sum -c - && chmod 0644 ${PRELOAD_DIR}/.semgrep-rules.part && mv -f ${PRELOAD_DIR}/.semgrep-rules.part ${PRELOAD_DIR}/${SEMGREP_RULES_FILE}"]
  - [curl, -fsSL, --proto, "=https", --retry, "3", -o, ${PRELOAD_DIR}/.syft.part, "${SYFT_URL}"]
  - [sh, -c, "echo '${SYFT_SHA256}  ${PRELOAD_DIR}/.syft.part' | sha256sum -c - && chmod 0644 ${PRELOAD_DIR}/.syft.part && mv -f ${PRELOAD_DIR}/.syft.part ${PRELOAD_DIR}/${SYFT_FILE}"]
  - [touch, /etc/cloud/cloud-init.disabled]
  - [fstrim, -av]
power_state:
  mode: poweroff
  timeout: 60
EOF
xorriso -as mkisofs -quiet -output "$B/seed.iso" -volid cidata -joliet -rock \
  "$B/seed/user-data" "$B/seed/meta-data"

qemu-img create -q -f qcow2 -F qcow2 -b "$base" "$B/build.qcow2" 60G

# smm=off (chg-2026-11-06-005 run 2, 2026-11-23): with SMM on, the guest reset
# right after GRUB's "Booting" 5946 times in 30 min, no kernel output (the
# image has earlyprintk=ttyS0). Repro on the Mini (TCG, same image, any CPU
# model or q35/pc version): SMM on = vCPU stuck in SMRAM after "Booting";
# smm=off = kernel banner in 4 s. Nothing here needs SMM (no OVMF, no
# secure boot). Same flags in vm-dispatch.
# -no-reboot: a guest reset ends qemu at once instead of looping until the
# timeout (cloud-init here powers off; it never reboots).
# shellcheck disable=SC2054  # qemu option values contain commas
common=(-machine q35,accel=kvm,smm=off -cpu host -smp 4 -m 4G -no-reboot
  -nodefaults -no-user-config -display none -vga none
  -device virtio-rng-pci
  -sandbox on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny)

log "host: $(uname -r); $(grep -m1 '^model name' /proc/cpuinfo | cut -d: -f2- | sed 's/^ //'); $(qemu-system-x86_64 --version | head -n1)"
log "pass 1: cloud-init install (up to 30 min)"
timeout 1800 qemu-system-x86_64 "${common[@]}" -name vdh-golden-build \
  -serial "file:$B/build-console.log" \
  -drive "file=$B/build.qcow2,if=virtio,format=qcow2" \
  -drive "file=$B/seed.iso,if=virtio,format=raw,readonly=on" \
  -netdev user,id=n0,ipv6=off -device virtio-net-pci,netdev=n0
if ! res="$(console_ok "$B/build-console.log")"; then
  log "FAIL: pass 1 $res; console tail:"
  tail -c 2000 "$B/build-console.log" | tr -cd '\11\12\15\40-\176'; echo
  exit 1
fi
log "pass 1 $res"
log "pass 1 done (VM powered off)"

log "pass 2: verify without seed (-snapshot: this boot writes nothing to the image)"
qemu-system-x86_64 "${common[@]}" -name vdh-golden-verify -snapshot \
  -serial "file:$B/verify-console.log" \
  -drive "file=$B/build.qcow2,if=virtio,format=qcow2" \
  -netdev "user,id=n0,ipv6=off,hostfwd=tcp:127.0.0.1:${FWD_PORT}-:22" \
  -device virtio-net-pci,netdev=n0 \
  -pidfile "$B/verify.pid" </dev/null &
vpid=$!
stop_verify() {
  if kill -0 "$vpid" 2>/dev/null && qemu_is_ours "$vpid"; then kill "$vpid" 2>/dev/null || true; fi
  wait "$vpid" 2>/dev/null || true
}
trap stop_verify EXIT
# Not in $(...): wait needs qemu to be a child of THIS shell to get its exit code.
qemu_started "$vpid" "$B/verify.pid" "$B/verify-console.log" || { log "FAIL: verify VM did not start"; exit 1; }

sshv() {
  ssh -F /dev/null -i "$VM_KEY" -p "$FWD_PORT" -o IdentitiesOnly=yes -o BatchMode=yes \
    -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile="$B/known_hosts" \
    -o HostKeyAlias=vdh-job-vm -o ConnectTimeout=5 -o LogLevel=ERROR fr@127.0.0.1 "$@"
}
: > "$B/known_hosts"
ok=0
for _ in $(seq 1 90); do
  if sshv true 2>/dev/null; then ok=1; break; fi
  if ! kill -0 "$vpid" 2>/dev/null; then qemu_died "$vpid" "$B/verify-console.log"; log "FAIL: verify VM died before ssh"; exit 1; fi
  sleep 2
done
[[ "$ok" == 1 ]] || { log "FAIL: no ssh in the verify boot"; exit 1; }
sshv 'test -e /etc/cloud/cloud-init.disabled' || { log "FAIL: cloud-init still enabled"; exit 1; }
sshv 'docker -H unix:///run/forgejo-runner/docker.sock info --format "{{.ServerVersion}}"' \
  || { log "FAIL: docker not answering on /run/forgejo-runner/docker.sock"; exit 1; }
# wq-204: the pre-loaded osv-scanner (root, 0755) and semgrep-rules archive
# (root, 0644) are present and their sha256 are the pins. Anything else is RED
# (fail closed, no golden).
pre="$(sshv "stat -c '%U:%G %a' ${PRELOAD_DIR} ${PRELOAD_DIR}/osv-scanner_linux_amd64 ${PRELOAD_DIR}/${SEMGREP_RULES_FILE} ${PRELOAD_DIR}/${SYFT_FILE} && sha256sum ${PRELOAD_DIR}/osv-scanner_linux_amd64 ${PRELOAD_DIR}/${SEMGREP_RULES_FILE} ${PRELOAD_DIR}/${SYFT_FILE}")" \
  || { log "FAIL: pre-loaded osv-scanner or semgrep-rules or syft missing in ${PRELOAD_DIR}"; exit 1; }
if ! preload_ok "$pre"; then log "FAIL: pre-load check: ${pre//$'\n'/; }"; exit 1; fi
log "pre-load ok: osv-scanner ${OSV_VERSION} linux_amd64 sha256 ${OSV_SHA256:0:16}..., semgrep-rules ${SEMGREP_RULES_COMMIT:0:12} sha256 ${SEMGREP_RULES_SHA256:0:16}... (rule tree ${SEMGREP_RULES_TREE_SHA256:0:16}..., checked by passkey-point), syft ${SYFT_VERSION} sha256 ${SYFT_SHA256:0:16}..."
# vsock = virtio device id 0x0013. The /dev/vsock node is NOT a probe: the
# guest kernel creates it without any vsock device (wq-113).
sshv 'ls /sys/bus/virtio/devices | wc -l; findmnt -t virtiofs,9p -n || echo no-host-share'
# shellcheck disable=SC2016  # the remote command is expanded by the guest shell
nvs="$(sshv 'n=0; for d in /sys/bus/virtio/devices/*/device; do [ "$(cat "$d" 2>/dev/null)" = 0x0013 ] && n=$((n + 1)); done; echo "$n"')" \
  || { log "FAIL: vsock device probe did not run"; exit 1; }
log "virtio-vsock devices (id 0x0013): ${nvs}"
[[ "$nvs" == 0 ]] || { log "FAIL: the guest has a virtio-vsock device"; exit 1; }
stop_verify
trap - EXIT

log "flattening"
qemu-img convert -O qcow2 "$B/build.qcow2" "$out"
cp "$B/known_hosts" "$kh_out"
log "golden built: $out"
VDH_PAYLOAD_EOF
}
# --- from src/idle-poweroff.sh (sha256 6ba32ab47314220d)
payload_idle_poweroff() {
cat <<'VDH_PAYLOAD_EOF'
#!/usr/bin/env bash
# vdhwslin01 idle-poweroff (chg-2026-10-05-031, AGR-114 + AGR-115, Argus R10).
#
# Installed as /usr/local/libexec/vdh-runner/idle-poweroff, run as root by
# idle-poweroff.timer every 5 minutes. It powers the box off ONLY when ALL hold:
#   1. /run/team-boot exists, says started_by=team and carries THIS boot's
#      boot_id. It is written in the initramfs by the ssh unlock path
#      (vdh-teamboot); Sander's own boots (console unlock) never have it.
#   2. uptime >= 15 min (tsk-2026-12-23-503), and no live provisioning lock (chg-2026-11-28-101):
#      provision.sh writes /run/vdh-runner/provisioning (boot_id=, since= in
#      seconds of uptime) before every step and removes it after a successful
#      run. A lock of this boot younger than 2 h means KEEP; an older one is
#      stale (a failed or killed run) and is ignored, so a well-formed lock
#      never holds the box on for ever. A lock of another boot is ignored.
#      A malformed lock of this boot (no boot_id=, bad or future since=), a
#      lock or lock dir that is a symlink, not a regular file/dir, or not owned
#      by root (the uid this runs as) means KEEP until a reboot clears /run
#      (tmpfs). Only root can create /run/vdh-runner, so only root can do that.
#   3. the runner has no job (/run/forgejo-runner/job-active absent) and the
#      last job ended >= 15 min ago (tsk-2026-12-13-102).
#   3b. no forge job waiting or running that this runner can take (tsk-2026-12-14-122).
#      The box has no forge read access (every job-listing route needs org-owner
#      rights, Argus D2), so the Mini waker, the only forge reader, writes its own
#      query result to /run/vdh-queue/state over the agent ssh route every 2 min
#      while the box is up; pka-run --off runs the same query. Work found: KEEP
#      ("poweroff skipped: N jobs waiting"). A failed query or a missing, stale or
#      foreign report is "queue unknown": KEEP until it has been unknown for 30 min,
#      then go on, so a forge or Mini outage cannot hold the box on for ever. The
#      report is agent-written: a forged "empty" only removes this extra guard.
#   4. nobody else is using the box (rules shared with the estate, pka-run
#      guard_blocks/input_guard_blocks, AGR-114):
#      - ignore up to one local seat0 user session that began within 180 s
#        of boot (the Hyprland autologin); other user sessions mean KEEP;
#      - no audio is playing according to ALSA PCM status;
#      - local input seen this boot: none for >= 60 min. No input seen at all
#        this boot: 15 min watched without input is enough (tsk-2026-12-23-503),
#        so an unattended team boot goes off about 15 min after its last job.
#        Read from the xhci_hcd interrupt counts that vdh-input-sampler
#        (src/input-sampler.sh) writes to /run/vdh-input/state.
#        No state, stale state or another boot's state: KEEP.
#   5. no logind block (or block-weak) inhibitor on shutdown, checked by this
#      script from `systemd-inhibit --list` (wq-157). Delay locks stay honoured
#      by logind itself.
# Power-off is then `systemctl poweroff --check-inhibitors=no`: systemctl's own
# client-side check (=yes) also refuses on ANY other logged-in user, and the
# tty1 autologin plus agent ssh exist on every team boot, so =yes could never
# succeed (inc 2026-11-27T01:11:40Z). Rule 4a is the session check instead.
# Known gap: a block lock taken between check 5 and the poweroff call (ms).
# Anything it cannot read means KEEP (fail safe: never power off on doubt).
# Every decision is one line on stdout, which systemd writes to the journal.
set -euo pipefail

# Test seam: tests/idle-poweroff.test.sh points these at fixtures and stubs.
# The systemd unit runs with a clean environment, so production never sets it.
if [[ "${VDH_IDLE_TEST:-0}" == "1" ]]; then
  ROOT="${VDH_IDLE_ROOT:?}"
  LOGINCTL="${VDH_IDLE_LOGINCTL:?}"
  SYSTEMCTL="${VDH_IDLE_SYSTEMCTL:?}"
  INHIBIT="${VDH_IDLE_INHIBIT:?}"
  NOW="${VDH_IDLE_NOW:?}"
else
  ROOT=""
  LOGINCTL="loginctl"
  SYSTEMCTL="systemctl"
  INHIBIT="systemd-inhibit"
  NOW="$(date +%s)"
fi

AUTOLOGIN_WINDOW_US=180000000
INPUT_QUIET_MIN_S=3600
NO_INPUT_QUIET_MIN_S=900
INPUT_HEARTBEAT_MAX_S=30
RUNNER_IDLE_MIN_S=900
UPTIME_MIN_S=900
# A provisioning lock older than this is stale: > the 5400 s timeout of the expect driver.
PROV_LOCK_MAX_S=7200
# Queue report (rule 3b): older than this is stale; unknown this long means go on.
QUEUE_STALE_S=300
QUEUE_UNKNOWN_MAX_S=1800
# Sessions of these users never block (agent = team ssh, runner = CI service).
EXCLUDED_USERS=" agent runner "

keep() {
  echo "idle-poweroff: KEEP: $*"
  exit 0
}

# --- 1. team-started boot of THIS boot -------------------------------------
marker="${ROOT}/run/team-boot"
[[ -f "$marker" ]] || keep "no /run/team-boot (not a team-started boot)"
boot_id="$(tr -d '[:space:]' < "${ROOT}/proc/sys/kernel/random/boot_id" 2>/dev/null || true)"
[[ -n "$boot_id" ]] || keep "cannot read boot_id"
grep -qx 'started_by=team' "$marker" || keep "marker does not say started_by=team"
grep -qx "boot_id=${boot_id}" "$marker" || keep "marker boot_id does not match this boot"

# --- 2. minimum uptime -------------------------------------------------------
uptime_s="$(cut -d. -f1 < "${ROOT}/proc/uptime" 2>/dev/null || true)"
[[ "$uptime_s" =~ ^[0-9]+$ ]] || keep "cannot read uptime"
(( uptime_s >= UPTIME_MIN_S )) || keep "uptime ${uptime_s}s < ${UPTIME_MIN_S}s"

# 2b. provisioning lock (chg-2026-11-28-101): provision.sh rewrites the guard and
# restarts the sampler seconds apart; a tick in between must not power off.
# -O = owned by the effective uid: root on the box (the unit runs as root).
prov_dir="${ROOT}/run/vdh-runner"
prov_lock="${prov_dir}/provisioning"
provisioning="none"
if [[ -e "$prov_dir" || -L "$prov_dir" ]]; then
  [[ -d "$prov_dir" && ! -L "$prov_dir" ]] || keep "provisioning lock dir is not a directory"
  [[ -O "$prov_dir" ]] || keep "provisioning lock dir not owned by root"
fi
if [[ -e "$prov_lock" || -L "$prov_lock" ]]; then
  [[ -f "$prov_lock" && ! -L "$prov_lock" ]] || keep "provisioning lock is not a regular file"
  [[ -O "$prov_lock" ]] || keep "provisioning lock not owned by root"
  lock="$(cat "$prov_lock" 2>/dev/null)" || keep "provisioning lock unreadable"
  lock_boot="$(sed -n 's/^boot_id=//p' <<<"$lock" | head -n1)"
  lock_since="$(sed -n 's/^since=//p' <<<"$lock" | head -n1)"
  [[ -n "$lock_boot" ]] || keep "provisioning lock unreadable (boot_id)"
  if [[ "$lock_boot" != "$boot_id" ]]; then
    provisioning="other-boot"   # cannot outlive a boot on tmpfs; never honoured
  else
    [[ "$lock_since" =~ ^[0-9]+$ ]] || keep "provisioning lock unreadable (since)"
    lock_age=$(( uptime_s - lock_since ))
    (( lock_age >= 0 )) || keep "provisioning lock in the future"
    (( lock_age >= PROV_LOCK_MAX_S )) || keep "provisioning in progress (lock ${lock_age}s old < ${PROV_LOCK_MAX_S}s)"
    provisioning="stale-${lock_age}s"
  fi
fi

# --- 3. runner idle ---------------------------------------------------------
# /run/forgejo-runner is runner-owned: never follow a symlink there as root.
[[ ! -L "${ROOT}/run/forgejo-runner/job-active" && ! -L "${ROOT}/run/forgejo-runner/last-job-end" ]] \
  || keep "symlink in /run/forgejo-runner"
[[ ! -e "${ROOT}/run/forgejo-runner/job-active" ]] || keep "runner has a job"
last_end_file="${ROOT}/run/forgejo-runner/last-job-end"
if [[ -f "$last_end_file" ]]; then
  last_end="$(tr -d '[:space:]' < "$last_end_file")"
  [[ "$last_end" =~ ^[0-9]+$ ]] || keep "unreadable last-job-end"
  runner_idle=$(( NOW - last_end ))
  (( runner_idle >= RUNNER_IDLE_MIN_S )) || keep "last job ended ${runner_idle}s ago < ${RUNNER_IDLE_MIN_S}s"
else
  runner_idle="none-this-boot"
fi

prop() { # prop <key> <text>
  sed -n "s/^$1=//p" <<<"$2" | head -n1
}

# --- 3b. forge queue, as reported by the Mini waker (tsk-2026-12-14-122) -----
qdir="${ROOT}/run/vdh-queue"
qstate="${qdir}/state"
[[ ! -L "$qdir" && ! -L "$qstate" ]] || keep "symlink in /run/vdh-queue"
queue="unknown"
q_unknown_for="$uptime_s"   # no usable report this boot: unknown since boot
if [[ -e "$qstate" ]]; then
  [[ -f "$qstate" ]] || keep "queue report is not a regular file"
  q="$(cat "$qstate" 2>/dev/null)" || keep "queue report unreadable"
  q_boot="$(prop boot_id "$q")"; q_up="$(prop uptime "$q")"; q_ok="$(prop ok "$q")"
  q_wait="$(prop waiting "$q")"; q_run="$(prop running "$q")"; q_old="$(prop oldest "$q")"; q_fail="$(prop fail_for "$q")"
  if [[ "$q_boot" == "$boot_id" && "$q_ok" =~ ^[01]$ && "$q_up" =~ ^[0-9]+$ && "$q_wait" =~ ^[0-9]+$ \
        && "$q_run" =~ ^[0-9]+$ && "$q_old" =~ ^[0-9]+$ && "$q_fail" =~ ^[0-9]+$ ]]; then
    q_age=$(( uptime_s - q_up ))
    (( q_age >= 0 )) || keep "queue report in the future"
    if (( q_age <= QUEUE_STALE_S && q_ok == 1 )); then
      (( q_wait + q_run == 0 )) \
        || keep "poweroff skipped: ${q_wait} jobs waiting, ${q_run} running, oldest ${q_old}s"
      queue="empty"
    else
      q_unknown_for=$(( q_age + (q_ok == 1 ? 0 : q_fail) ))
    fi
  fi
fi
if [[ "$queue" == "unknown" ]]; then
  (( q_unknown_for >= QUEUE_UNKNOWN_MAX_S )) \
    || keep "queue unknown for ${q_unknown_for}s < ${QUEUE_UNKNOWN_MAX_S}s (fail-safe)"
  queue="unknown-${q_unknown_for}s"
fi

# --- 4. is anybody else using the box? ---------------------------------------

# 4a. sessions: ignore at most one early local seat0 session.
sessions="$("$LOGINCTL" list-sessions --no-legend 2>/dev/null)" \
  || keep "cannot list logind sessions"
autologin_seen=0
while read -r sid _; do
  [[ -n "${sid:-}" ]] || continue
  info="$("$LOGINCTL" show-session "$sid" -p Name -p Class -p Remote -p Seat -p TimestampMonotonic 2>/dev/null)" \
    || keep "cannot read session ${sid}"
  name="$(prop Name "$info")"
  class="$(prop Class "$info")"
  [[ -n "$class" && -n "$name" ]] || keep "session ${sid} has no readable Name/Class"
  [[ "$class" == user* ]] || continue
  [[ "$EXCLUDED_USERS" != *" ${name} "* ]] || continue
  remote="$(prop Remote "$info")"
  [[ "$remote" != "yes" ]] || keep "remote session ${sid} (${name})"
  [[ "$remote" == "no" ]] || keep "session ${sid} (${name}) Remote unreadable: treated as remote"
  [[ "$(prop Seat "$info")" == "seat0" ]] || keep "session ${sid} (${name}) is not on seat0"
  started_us="$(prop TimestampMonotonic "$info")"
  [[ "$started_us" =~ ^[0-9]+$ ]] || keep "session ${sid} (${name}) has no readable start time"
  (( started_us <= AUTOLOGIN_WINDOW_US )) \
    || keep "session ${sid} (${name}) began $(( started_us / 1000000 )) s after boot (a login, not the autologin)"
  (( autologin_seen == 0 )) || keep "additional early seat0 session ${sid} (${name})"
  autologin_seen=1
done <<<"$sessions"

# 4b. audio: ALSA reports RUNNING for active PCM streams.
shopt -s nullglob
for status in "${ROOT}"/proc/asound/card*/pcm*/sub*/status; do
  if grep -Ex '[[:space:]]*(state:[[:space:]]*)?RUNNING[[:space:]]*' "$status" >/dev/null 2>&1; then
    keep "audio is playing"
  elif (( $? != 1 )); then
    keep "cannot read audio status ${status#"$ROOT"}"
  fi
done

# 4c. input: the sampler's state. Missing, stale or foreign state means KEEP.
state="${ROOT}/run/vdh-input/state"
[[ -f "$state" && ! -L "$state" ]] || keep "input activity unknown (no ${state#"$ROOT"})"
snap="$(cat "$state" 2>/dev/null)" || keep "input activity unknown (state unreadable)"   # one read: no mixed snapshots
for k in boot_id heartbeat since last_input; do
  grep -q "^${k}=" <<<"$snap" || keep "input activity unknown (state lacks ${k})"
done
st_boot="$(prop boot_id "$snap")"
st_beat="$(prop heartbeat "$snap")"
st_since="$(prop since "$snap")"
st_last="$(prop last_input "$snap")"
[[ "$st_boot" == "$boot_id" ]] || keep "input activity unknown (state is from another boot)"
[[ "$st_beat" =~ ^[0-9]+$ && "$st_since" =~ ^[0-9]+$ ]] || keep "input activity unknown (state unreadable)"
[[ -z "$st_last" || "$st_last" =~ ^[0-9]+$ ]] || keep "input activity unknown (last_input unreadable)"
beat_age=$(( uptime_s - st_beat ))
(( beat_age >= 0 && beat_age <= INPUT_HEARTBEAT_MAX_S )) || keep "input activity unknown (sampler heartbeat ${beat_age}s old)"
# Quiet time counts from the later of: last input seen, sampler start (it cannot vouch for earlier).
quiet_from="$st_since"
if [[ -n "$st_last" ]] && (( st_last > quiet_from )); then quiet_from="$st_last"; fi
quiet_s=$(( uptime_s - quiet_from ))
(( quiet_s >= 0 )) || keep "input activity unknown (input time in the future)"
if [[ -n "$st_last" ]]; then
  (( quiet_s >= INPUT_QUIET_MIN_S )) || keep "local input ${quiet_s}s ago < ${INPUT_QUIET_MIN_S}s (AGR-114)"
else
  (( quiet_s >= NO_INPUT_QUIET_MIN_S )) || keep "no input seen, watched only ${quiet_s}s < ${NO_INPUT_QUIET_MIN_S}s"
fi

# --- 5. no block inhibitor on shutdown ---------------------------------------
# Columns: WHO UID USER PID COMM WHAT WHY MODE. WHO and WHY may hold spaces, so
# MODE is the last field and WHAT is matched as any field naming "shutdown" in
# its colon list (a WHY word "shutdown" also matches: fail safe). An unknown
# layout or an unknown mode means KEEP. No block lock is known-harmless: the box
# holds only delay locks (NetworkManager, UPower, Omarchy; evidence 101).
inhibitors="$("$INHIBIT" --list --mode=block --no-pager 2>/dev/null)" \
  || keep "cannot list logind inhibitors"
header_seen=0
while read -r -a f; do
  (( ${#f[@]} > 0 )) || continue
  if [[ "${f[*]}" == "No inhibitors." ]]; then header_seen=1; continue; fi   # systemd's empty-table line
  if (( header_seen == 0 )); then
    [[ "${f[0]}" == WHO && "${f[${#f[@]}-1]}" == MODE ]] || keep "inhibitor list layout unknown"
    header_seen=1; continue
  fi
  [[ "${f[*]}" =~ ^[0-9]+\ inhibitors?\ listed\.$ ]] && continue
  mode="${f[${#f[@]}-1]}"
  case "$mode" in
    delay) continue ;;
    block|block-weak) ;;
    *) keep "inhibitor with unknown mode ${mode}" ;;
  esac
  for field in "${f[@]}"; do
    [[ ":${field}:" != *":shutdown:"* ]] || keep "${mode} inhibitor on shutdown held by ${f[0]}"
  done
done <<<"$inhibitors"
(( header_seen == 1 )) || keep "inhibitor list empty or layout unknown"

# --- 6. power off ------------------------------------------------------------
echo "idle-poweroff: POWEROFF: started_by=team boot_id=${boot_id} uptime=${uptime_s}s input_quiet=${quiet_s}s runner_idle=${runner_idle} queue=${queue} provisioning=${provisioning}"
if ! "$SYSTEMCTL" poweroff --check-inhibitors=no; then
  echo "idle-poweroff: KEEP: systemctl poweroff refused"
fi
VDH_PAYLOAD_EOF
}
# --- from src/teamboot-record.sh (sha256 9cc8f228738cb47e)
payload_teamboot_record() {
cat <<'VDH_PAYLOAD_EOF'
#!/bin/sh
# vdhwslin01 (chg-2026-10-05-031): one journal line per boot saying who started
# it. Installed as /usr/local/libexec/vdh-runner/teamboot-record.
bid="$(cat /proc/sys/kernel/random/boot_id)"
if grep -qx "boot_id=$bid" /run/team-boot 2>/dev/null && grep -qx 'started_by=team' /run/team-boot; then
  echo "started_by=team boot_id=$bid"
else
  echo "started_by=sander boot_id=$bid"
fi
VDH_PAYLOAD_EOF
}
# --- from src/input-sampler.sh (sha256 bf4ff1141a6c9a18)
payload_input_sampler() {
cat <<'VDH_PAYLOAD_EOF'
#!/bin/bash
# vdhwslin01 (chg-2026-10-05-031, AGR-114): local-input sampler for idle-poweroff.
# Installed as /usr/local/libexec/vdh-runner/input-sampler, run as vdh-sampler by
# vdh-input-sampler.service on team boots only (ConditionPathExists=/run/team-boot).
#
# The agent cannot read /dev/input or Hyprland (measured 2026-10-29), so local use
# is read from the xhci_hcd (USB) interrupt count in /proc/interrupts, the same
# rule as the estate's pka-run sampler (estate_lib.py INPUT_SAMPLER): every 2 s
# take the delta; idle the count rises about 4/s, input adds far more. A delta is
# INPUT when delta > 2 * min(last 450 deltas) + 4 (a 15 min window).
# State, rewritten atomically every 2 s, owned by vdh-sampler in tmpfs:
#   /run/vdh-input/state: boot_id=, heartbeat= and since= (this sampler's start)
#   and last_input= (empty until input is seen), all in whole seconds of uptime.
# A restart in the same boot keeps last_input= but restarts since= (the quiet window
# cannot cover the gap). No xhci_hcd line in /proc/interrupts: no state is written, the
# heartbeat goes stale and idle-poweroff keeps the box on. Samples that count as input
# never enter the baseline, so sustained input cannot raise its own threshold. No state, a stale
# heartbeat or another boot's state makes idle-poweroff KEEP.
set -euo pipefail

if [[ "${VDH_SAMPLER_TEST:-0}" == "1" ]]; then
  ROOT="${VDH_SAMPLER_ROOT:?}"; TICK="${VDH_SAMPLER_TICK:-}"; MAX_ITER="${VDH_SAMPLER_ITER:?}"; PAUSE=0
else
  ROOT=""; TICK=""; MAX_ITER=0; PAUSE=2
fi
IRQ_NAMES="${VDH_IRQ_NAMES:-xhci_hcd}"
WINDOW=450
state="${ROOT}/run/vdh-input/state"

uptime_s() { cut -d. -f1 < "${ROOT}/proc/uptime"; }

irq_total() {
  awk -v names=" ${IRQ_NAMES} " '
    { last=$NF }
    index(names, " " last " ") { hit=1; for (i=2; i<=NF; i++) { if ($i !~ /^[0-9]+$/) break; t += $i } }
    END { if (!hit) exit 1; printf "%d\n", t }' "${ROOT}/proc/interrupts"
}

boot_id="$(tr -d '[:space:]' < "${ROOT}/proc/sys/kernel/random/boot_id")"
[[ -n "$boot_id" ]] || { echo "input-sampler: cannot read boot_id" >&2; exit 1; }
since="$(uptime_s)"
last_input=""
if [[ -f "$state" && ! -L "$state" ]] && [[ "$(sed -n 's/^boot_id=//p' "$state" | head -n1)" == "$boot_id" ]]; then
  l0="$(sed -n 's/^last_input=//p' "$state" | head -n1)"
  [[ "$l0" =~ ^[0-9]+$ ]] && last_input="$l0"
fi

deltas=()
previous=""
iter=0
while :; do
  iter=$((iter + 1))
  [[ -z "$TICK" ]] || "$TICK" "$iter"
  now="$(uptime_s)"
  if ! total="$(irq_total)" || [[ ! "$total" =~ ^[0-9]+$ ]]; then
    (( MAX_ITER == 0 || iter < MAX_ITER )) || break
    (( PAUSE == 0 )) || sleep "$PAUSE"
    continue
  fi
  if [[ -n "$previous" ]]; then
    d=$(( total - previous )); (( d >= 0 )) || d=0
    if (( ${#deltas[@]} )); then
      min="${deltas[0]}"; for x in "${deltas[@]}"; do (( x >= min )) || min="$x"; done
    else min="$d"; fi
    if (( d > 2 * min + 4 )); then last_input="$now"
    else
      deltas+=("$d")
      (( ${#deltas[@]} <= WINDOW )) || deltas=("${deltas[@]:1}")
    fi
  fi
  previous="$total"
  tmp="${state}.tmp"
  printf 'boot_id=%s\nheartbeat=%s\nsince=%s\nlast_input=%s\n' "$boot_id" "$now" "$since" "$last_input" > "$tmp"
  mv -f -- "$tmp" "$state"
  (( MAX_ITER == 0 || iter < MAX_ITER )) || break
  (( PAUSE == 0 )) || sleep "$PAUSE"
done
VDH_PAYLOAD_EOF
}
# --- from src/nft-guard.sh (sha256 ff1bd7d818b1446d)
payload_nft_guard() {
cat <<'VDH_PAYLOAD_EOF'
#!/bin/sh
# vdhwslin01 runner egress guard (chg-2026-10-05-031, Argus F3/C4).
# Installed as /usr/local/libexec/vdh-runner/nft-guard, runs as root.
#   nft-guard check   exit 0 only if table inet vdh_runner is loaded AND
#                     complete (ExecStartPre=+ of forgejo-runner-vm.service)
#   nft-guard guard   every minute (vdh-runner-nft-guard.timer): if the
#                     table is missing/incomplete, STOP forgejo-runner-vm
#                     (KillMode=control-group also kills the job VM).
set -eu
if [ "${VDH_GUARD_TEST:-0}" = 1 ]; then
  NFT="${VDH_GUARD_NFT:?}"; SYSTEMCTL="${VDH_GUARD_SYSTEMCTL:?}"
else
  NFT=nft; SYSTEMCTL=systemctl
fi

table_ok() {
  out="$("$NFT" list table inet vdh_runner 2>/dev/null)" || return 1
  # The rules that make the table worth anything; a half-flushed table fails.
  # nft prints the uid numerically when listing (meta skuid != 969 accept).
  uid="$(id -u runner 2>/dev/null || echo no-runner-user)"
  printf '%s\n' "$out" | grep -qE "meta skuid != (\"runner\"|${uid}) accept" || return 1
  # The output chain's final catch-all drop (policy is accept, so without it
  # everything not matched would pass).
  printf '%s\n' "$out" | grep -qE '^[[:space:]]*counter packets [0-9]+ bytes [0-9]+ drop$' || return 1
  for want in \
    'ip daddr @nonpublic_v4' \
    'meta nfproto ipv6' \
    'tcp dport { 22, 2222 } ip saddr @ssh_allow_v4 accept' \
    'hook output priority' \
    'hook input priority'; do
    printf '%s\n' "$out" | grep -qF -- "$want" || return 1
  done
}

case "${1:-}" in
  check)
    if table_ok; then exit 0; fi
    echo "nft-guard: table inet vdh_runner missing or incomplete: refusing to start the runner"
    exit 1 ;;
  guard)
    if table_ok; then exit 0; fi
    if "$SYSTEMCTL" is-active --quiet forgejo-runner-vm.service; then
      "$SYSTEMCTL" stop forgejo-runner-vm.service
      echo "nft-guard: table inet vdh_runner missing or incomplete: STOPPED forgejo-runner-vm (no jobs until the firewall is back)"
    else
      echo "nft-guard: table inet vdh_runner missing or incomplete (runner already stopped)"
    fi ;;
  *) echo "usage: nft-guard check|guard" >&2; exit 2 ;;
esac
VDH_PAYLOAD_EOF
}
# --- from src/vdh-runner-nft-guard.service (sha256 09eeaceac8a37791)
payload_vdh_runner_nft_guard_service() {
cat <<'VDH_PAYLOAD_EOF'
# vdhwslin01 (chg-2026-10-05-031, Argus F3): stop the runner if its egress firewall is gone.
[Unit]
Description=Stop the Forgejo runner when table inet vdh_runner is missing

[Service]
Type=oneshot
ExecStart=/usr/local/libexec/vdh-runner/nft-guard guard
SyslogIdentifier=nft-guard
VDH_PAYLOAD_EOF
}
# --- from src/vdh-runner-nft-guard.timer (sha256 b95040130eff1d09)
payload_vdh_runner_nft_guard_timer() {
cat <<'VDH_PAYLOAD_EOF'
# vdhwslin01 (chg-2026-10-05-031, Argus F3): check every minute.
[Unit]
Description=Every minute: runner egress firewall present, else stop the runner

[Timer]
OnBootSec=1min
OnUnitActiveSec=1min
AccuracySec=5s

[Install]
WantedBy=timers.target
VDH_PAYLOAD_EOF
}
# --- from src/teamboot-shell.sh (sha256 d5023e1ecb0cc76f)
payload_teamboot_shell() {
cat <<'VDH_PAYLOAD_EOF'
#!/bin/sh
# vdh-teamboot: wrapper around encryptssh's /bin/cryptsetup_shell inside the
# initramfs (busybox ash, POSIX sh only). chg-2026-10-05-031, AGR-115.
#
# encryptssh makes /bin/cryptsetup_shell the LOGIN SHELL of root for the
# initramfs ssh server, so every ssh unlock (dropbear/tinyssh on 2222) runs
# through here, while a console unlock at the keyboard never does. A disk that
# was locked before and is open after this session therefore means: unlocked
# over ssh = a team-started boot. We record that in /run/team-boot, which
# switch_root carries into the booted system, where idle-poweroff reads it.
# Sander's own boots (console passphrase) never get the marker, so the box
# never powers off a boot he started.
#
# The real shell is delegated to unchanged; this wrapper never sees or stores
# the passphrase (cryptsetup reads it from the ssh session's stdin).
name="$(cat /.cryptname 2>/dev/null)"
was_open=0
if [ -n "$name" ] && [ -b "/dev/mapper/$name" ]; then
  was_open=1
fi

/bin/cryptsetup_shell.vdh-real "$@"
rc=$?

if [ "$was_open" = 0 ] && [ -n "$name" ] && [ -b "/dev/mapper/$name" ]; then
  bid="$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)"
  up="$(cut -d' ' -f1 /proc/uptime 2>/dev/null)"
  (
    umask 022
    printf 'started_by=team\nboot_id=%s\nvia=initramfs-ssh-unlock\nuptime_at_unlock=%s\n' \
      "$bid" "$up" > /run/team-boot
  )
  echo "vdh-teamboot: started_by=team boot_id=$bid"
fi
exit $rc
VDH_PAYLOAD_EOF
}
# --- from src/initcpio-install-vdh-teamboot.sh (sha256 09207f8b21b8506a)
payload_initcpio_install_vdh_teamboot() {
cat <<'VDH_PAYLOAD_EOF'
#!/bin/bash
# mkinitcpio install hook "vdh-teamboot" (chg-2026-10-05-031).
# Installed as /etc/initcpio/install/vdh-teamboot and appended to HOOKS by
# /etc/mkinitcpio.conf.d/90-vdh-teamboot.conf, so it builds AFTER encryptssh.
# Build-time only (no runtime hook): it moves encryptssh's cryptsetup_shell to
# cryptsetup_shell.vdh-real and puts the team-boot wrapper in its place.

build() {
    if [[ ! -f "${BUILDROOT}/bin/cryptsetup_shell" ]]; then
        error "vdh-teamboot: /bin/cryptsetup_shell not in image; list vdh-teamboot AFTER encryptssh"
        return 1
    fi
    if [[ ! -f "${BUILDROOT}/bin/cryptsetup_shell.vdh-real" ]]; then
        mv "${BUILDROOT}/bin/cryptsetup_shell" "${BUILDROOT}/bin/cryptsetup_shell.vdh-real"
    fi
    install -m 0755 /usr/local/lib/vdh-runner/teamboot-shell "${BUILDROOT}/bin/cryptsetup_shell"
    # cat/cut/printf come from the busybox that the base hook installs.
    echo "vdh-teamboot: wrapped /bin/cryptsetup_shell"
}

help() {
    cat <<HELPEOF
Marks boots that were unlocked over the initramfs ssh server (encryptssh) as
team-started by writing /run/team-boot (started_by=team + boot_id). Used by
vdhwslin01's idle-poweroff. List it after encryptssh.
HELPEOF
}
VDH_PAYLOAD_EOF
}
# --- from src/forgejo-runner-vm.service (sha256 0cbc96717615a658)
payload_forgejo_runner_vm_service() {
cat <<'VDH_PAYLOAD_EOF'
# vdhwslin01 (chg-2026-10-05-031): forgejo-runner, one job per throwaway KVM VM.
[Unit]
Description=Forgejo runner dispatcher: one job per throwaway KVM VM
Wants=network-online.target
After=network-online.target vdh-runner-nft.service
Requires=vdh-runner-nft.service

[Service]
User=runner
Group=runner
SupplementaryGroups=kvm
WorkingDirectory=/var/lib/forgejo-runner
# F3: never start without the egress firewall ("+" = runs as root).
ExecStartPre=+/usr/local/libexec/vdh-runner/nft-guard check
ExecStart=/usr/local/libexec/vdh-runner/vm-dispatch
Restart=always
# The dispatcher traps TERM and exits 143 on purpose (clean stop); not a failure.
SuccessExitStatus=143
RestartSec=30
KillMode=control-group
TimeoutStopSec=60
RuntimeDirectory=forgejo-runner
RuntimeDirectoryMode=0755
# The forge name must resolve to envoy-forge for this service only; Sander's
# own /etc/hosts and resolver order stay untouched.
BindReadOnlyPaths=/etc/vdh-runner/hosts:/etc/hosts /etc/vdh-runner/nsswitch.conf:/etc/nsswitch.conf
# Sandbox: no access to /home, /root, /run/user (Sander's session and files).
# D6: never Sander's own container daemons (host dockerd/podman sockets), even
# if a group slipped in ("-" = ignore when absent).
InaccessiblePaths=-/run/docker.sock -/var/run/docker.sock -/run/docker -/run/podman -/run/containerd
ProtectHome=yes
# F4: Sander's processes (and their command lines) are invisible.
ProtectProc=invisible
ProcSubset=pid
ProtectSystem=strict
ReadWritePaths=/var/lib/forgejo-runner
PrivateTmp=yes
NoNewPrivileges=yes
DevicePolicy=closed
DeviceAllow=/dev/kvm rw
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
RestrictNamespaces=yes
RestrictSUIDSGID=yes
LockPersonality=yes
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK
CapabilityBoundingSet=
MemoryMax=30G

[Install]
WantedBy=multi-user.target
VDH_PAYLOAD_EOF
}
# --- from src/idle-poweroff.service (sha256 6d3d4061c1b7af52)
payload_idle_poweroff_service() {
cat <<'VDH_PAYLOAD_EOF'
# vdhwslin01 (chg-2026-10-05-031): AGR-114/115 idle power-off of team boots only.
[Unit]
Description=Power off an idle team-started boot (never a boot Sander started)

[Service]
Type=oneshot
ExecStart=/usr/local/libexec/vdh-runner/idle-poweroff
SyslogIdentifier=idle-poweroff
VDH_PAYLOAD_EOF
}
# --- from src/idle-poweroff.timer (sha256 8b3ff63648d336ac)
payload_idle_poweroff_timer() {
cat <<'VDH_PAYLOAD_EOF'
# vdhwslin01 (chg-2026-10-05-031): check every 5 minutes.
[Unit]
Description=Check every 5 min whether a team-started boot may power off

[Timer]
OnBootSec=10min
OnUnitActiveSec=5min
AccuracySec=30s

[Install]
WantedBy=timers.target
VDH_PAYLOAD_EOF
}
# --- from src/vdh-input-sampler.service (sha256 ca242cab95d5cb21)
payload_vdh_input_sampler_service() {
cat <<'VDH_PAYLOAD_EOF'
# vdhwslin01 (chg-2026-10-05-031): AGR-114 local-input sampler, team boots only.
[Unit]
Description=Sample USB input activity (xhci_hcd) for idle-poweroff
ConditionPathExists=/run/team-boot

[Service]
Type=simple
User=vdh-sampler
RuntimeDirectory=vdh-input
RuntimeDirectoryMode=0755
RuntimeDirectoryPreserve=restart
ExecStart=/usr/local/libexec/vdh-runner/input-sampler
SyslogIdentifier=vdh-input-sampler
Restart=always
RestartSec=5
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
CapabilityBoundingSet=
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictAddressFamilies=AF_UNIX
MemoryDenyWriteExecute=yes
SystemCallFilter=@system-service
LockPersonality=yes
RestrictNamespaces=yes

[Install]
WantedBy=multi-user.target
VDH_PAYLOAD_EOF
}
# --- from src/vdh-teamboot-record.service (sha256 bf835a22d18b8ae4)
payload_vdh_teamboot_record_service() {
cat <<'VDH_PAYLOAD_EOF'
# vdhwslin01 (chg-2026-10-05-031): one journal line per boot: who started it.
[Unit]
Description=Record whether this boot was started by the team or by Sander
After=local-fs.target

[Service]
Type=oneshot
SyslogIdentifier=vdh-teamboot
ExecStart=/usr/local/libexec/vdh-runner/teamboot-record

[Install]
WantedBy=multi-user.target
VDH_PAYLOAD_EOF
}
# --- from src/vdh-runner-nft.service (sha256 31236061a1ba7048)
payload_vdh_runner_nft_service() {
cat <<'VDH_PAYLOAD_EOF'
# vdhwslin01 (chg-2026-10-05-031): own nftables table, added ON TOP of the
# host's existing firewall (ufw/nftables). It never flushes the ruleset.
[Unit]
Description=vdh runner host firewall (table inet vdh_runner)
Wants=network-pre.target
Before=network-pre.target
After=nftables.service ufw.service firewalld.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/bin/nft -f /etc/vdh-runner/vdh-runner.nft
ExecStop=/usr/bin/nft delete table inet vdh_runner

[Install]
WantedBy=multi-user.target
VDH_PAYLOAD_EOF
}

# ---------------------------------------------------------------------------
detect_dns() {
  local ns
  while read -r ns; do
    [[ "$ns" == 127.0.0.53 ]] && { DNS_STUB=1; continue; }
    is_ipv4 "$ns" && DNS_SERVERS+=("$ns")
  done < <(awk '$1=="nameserver"{print $2}' /etc/resolv.conf 2>/dev/null)
  (( DNS_STUB )) || (( ${#DNS_SERVERS[@]} )) || die "no usable IPv4 nameserver in /etc/resolv.conf"
}

effective_hooks() {
  # mkinitcpio config is bash; read it the way mkinitcpio does.
  bash -c 'HOOKS=(); . /etc/mkinitcpio.conf 2>/dev/null
    for f in /etc/mkinitcpio.conf.d/*.conf; do [[ -r "$f" ]] && . "$f"; done
    echo "${HOOKS[*]}"'
}

detect_initramfs() {
  command -v mkinitcpio >/dev/null || die "mkinitcpio not found; this script supports mkinitcpio + encryptssh only"
  local hooks; hooks=" $(effective_hooks) "
  info "effective HOOKS:${hooks}"
  if [[ "$hooks" != *" encryptssh "* ]]; then
    if [[ "$hooks" == *" sd-encrypt "* ]]; then
      die "initramfs uses sd-encrypt (systemd). The team-boot marker supports encryptssh (mkinitcpio-utils) only. Re-run with --steps excluding initramfs,keyslot and tell Heph; the runner works, team boots are then never powered off (safe)."
    fi
    die "no encryptssh hook in HOOKS; how is the dropbear unlock on ${UNLOCK_PORT} built? Tell Heph (send the HOOKS line above)."
  fi
  local n_ssh=0
  [[ "$hooks" == *" dropbear "* ]] && n_ssh=$((n_ssh + 1))
  [[ "$hooks" == *" tinyssh "* ]] && n_ssh=$((n_ssh + 1))
  [[ "$hooks" == *" remote-unlock "* ]] && n_ssh=$((n_ssh + 1))
  (( n_ssh <= 1 )) || die "more than one ssh unlock hook (dropbear/tinyssh/remote-unlock) in HOOKS; ambiguous, refusing. Tell Heph (send the HOOKS line above)."
  if [[ "$hooks" == *" dropbear "* ]]; then
    INITRD_SSHD=dropbear; INITRD_KEYFILE=/etc/dropbear/root_key
  elif [[ "$hooks" == *" tinyssh "* ]]; then
    INITRD_SSHD=tinyssh; INITRD_KEYFILE=/etc/tinyssh/root_key
  elif [[ "$hooks" == *" remote-unlock "* ]]; then
    # Custom hook (Omarchy box): its inputs live in /etc/remote-unlock and are
    # copied into the image at build (authorized_keys -> /root/.ssh, host key ->
    # /etc/dropbear). We only ever append to authorized_keys; the hook files are not touched.
    INITRD_SSHD=remote-unlock; INITRD_KEYFILE=${REMOTE_UNLOCK_DIR}/authorized_keys
    [[ -s "$REMOTE_UNLOCK_HOSTKEY" ]] || die "$REMOTE_UNLOCK_HOSTKEY is missing or empty (needed for the host-key pin); refusing"
    command -v dropbearkey >/dev/null || die "dropbearkey not found (needed to derive the unlock host key); refusing"
  else
    die "encryptssh found but no dropbear/tinyssh/remote-unlock hook"
  fi
  [[ ! -L "$INITRD_KEYFILE" && -f "$INITRD_KEYFILE" ]] || die "$INITRD_KEYFILE is not a regular file; refusing"
  [[ -s "$INITRD_KEYFILE" ]] || die "$INITRD_KEYFILE is missing or empty (expected Sander's existing unlock key)"
  info "initramfs ssh: ${INITRD_SSHD}, authorized keys: ${INITRD_KEYFILE}"
}

detect_luks() {
  if (( DRY )) && ! command -v cryptsetup >/dev/null; then warn "cryptsetup missing (dry-run continues)"; return 0; fi
  if [[ -z "$LUKS_DEV" ]]; then
    local src name
    src="$(findmnt -no SOURCE / | sed 's/\[.*\]$//')"
    name="${src#/dev/mapper/}"
    if [[ "$name" == "$src" ]]; then
      (( DRY )) && { warn "/ is not on a /dev/mapper device ($src) (dry-run continues)"; return 0; }
      die "/ is not on a /dev/mapper device ($src); pass --luks-device"
    fi
    LUKS_DEV="$(cryptsetup status "$name" | awk '$1=="device:"{print $2}')"
  fi
  if ! { [[ -b "$LUKS_DEV" ]] && cryptsetup isLuks "$LUKS_DEV"; }; then die "$LUKS_DEV is not a LUKS device"; fi
  info "LUKS device: $LUKS_DEV"
}

step_preflight() {
  say "preflight"
  if (( ! DRY )) && (( EUID != 0 )); then die "run with sudo"; fi
  [[ "$(uname -m)" == x86_64 ]] || die "x86_64 only"
  if ! { [[ -f /etc/arch-release ]] && command -v pacman >/dev/null; }; then die "Arch (pacman) only"; fi
  if { want_step golden || want_step services; } && [[ ! -c /dev/kvm ]]; then
    if (( DRY )); then warn "/dev/kvm missing (dry-run continues)"; else die "/dev/kvm missing (VT-x off in firmware?)"; fi
  fi
  if want_step payload || want_step register || want_step firewall; then
    [[ "$FORGE_URL" =~ ^https://([A-Za-z0-9.-]+)/?$ ]] || die "--forge-url https://<host> required"
    FORGE_HOST="${BASH_REMATCH[1]}"
    is_ipv4 "$ENVOY_FORGE_IP" || die "--envoy-forge-ip <IPv4> required"
  fi
  local ip; for ip in "${SSH_ALLOW[@]}"; do is_ipv4 "$ip" || die "bad --allow-ssh-from $ip"; done
  if want_step initramfs; then
    [[ "$CTRL_PUBKEY" =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+(\ .*)?$ ]] || die "--controller-pubkey 'ssh-ed25519 AAAA...' required"
    detect_initramfs
  fi
  want_step keyslot && detect_luks
  want_step firewall && detect_dns
  info "steps: ${STEPS[*]}"
  info "inbound 22/${UNLOCK_PORT} will be allowed only from: ${SSH_ALLOW[*]}"
  (( ${#SSH_ALLOW_MACBOOK_WG_PEERS[@]} )) || [[ ${#SSH_ALLOW[@]} -gt $(( ${#SSH_ALLOW_MINI[@]} + ${#SSH_ALLOW_MACBOOK[@]} )) ]] \
    || warn "no MacBook WireGuard peer IP set: ssh over WireGuard will be dropped; add --allow-ssh-from <peer-ip>"
  info "ssh from any other machine will be dropped; add --allow-ssh-from <ip> for each one you use"
}

step_packages() {
  say "packages"
  local p missing=()
  for p in qemu-base libisoburn nftables openssh curl cryptsetup; do
    pacman -Q "$p" >/dev/null 2>&1 && info "installed: $p" || missing+=("$p")
  done
  (( ${#missing[@]} )) || return 0
  run pacman -S --needed --noconfirm "${missing[@]}" \
    || die "pacman install failed. Arch does not support partial upgrades: run 'sudo pacman -Syu' yourself, then re-run this script."
}

# sudo_list_deny_only: stdin = `LC_ALL=C sudo -l -U <user>`. Returns 0 only when the user may run
# NO command: "is not allowed to run sudo", or a "may run" block whose every command is !-negated
# (a deny-only rule such as Omarchy's 'ALL ALL=(ALL) !/usr/bin/asdcontrol', 2026-11-23). Any
# positive command, or anything it cannot parse, returns 1 (fail closed).
sudo_list_deny_only() {
  local line body cmd seen=0 in=0 entries=0
  local -a cmds
  while IFS= read -r line; do
    if [[ "$line" =~ ^User\ [^\ ]+\ is\ not\ allowed\ to\ run\ sudo ]]; then seen=1; continue; fi
    if [[ "$line" =~ ^User\ [^\ ]+\ may\ run\ the\ following\ commands ]]; then seen=1; in=1; continue; fi
    (( in )) || continue
    [[ -n "${line//[[:space:]]/}" ]] || continue
    [[ "$line" =~ ^[[:space:]]+\(([^\)]*)\)[[:space:]]*(.*)$ ]] || return 1
    body="${BASH_REMATCH[2]}"
    while [[ "$body" =~ ^[A-Z_]+:[[:space:]]*(.*)$ ]]; do body="${BASH_REMATCH[1]}"; done
    [[ -n "$body" ]] || return 1
    IFS=, read -r -a cmds <<<"$body"
    for cmd in "${cmds[@]}"; do
      cmd="${cmd#"${cmd%%[![:space:]]*}"}"
      [[ "$cmd" == '!/'* ]] || return 1
    done
    entries=$((entries + 1))
  done
  (( seen )) || return 1
  (( in == 0 || entries > 0 ))
}

# runner_no_sudo: 0 only if runner has no sudo right: the listing is deny-only AND the
# positive probe (may runner run /usr/bin/true?) is refused.
runner_no_sudo() {
  local out
  out="$(LC_ALL=C sudo -l -U runner 2>&1)" || true
  sudo_list_deny_only <<<"$out" || return 1
  if LC_ALL=C sudo -n -l -U runner /usr/bin/true >/dev/null 2>&1; then return 1; fi
  return 0
}

step_user() {
  say "user runner"
  if id runner >/dev/null 2>&1; then info "user runner exists"
  else run useradd --system --user-group --home-dir /var/lib/forgejo-runner --create-home --shell /usr/bin/nologin runner; fi
  if ! id -nG runner 2>/dev/null | tr ' ' '\n' | grep -qx kvm; then run usermod -aG kvm runner; fi
  if id vdh-sampler >/dev/null 2>&1; then info "user vdh-sampler exists"
  else run useradd --system --no-create-home --shell /usr/bin/nologin vdh-sampler; fi
  run passwd -l runner
  if (( ! DRY )); then
    local g; g=" $(id -nG runner) "
    [[ "$g" != *" wheel "* && "$g" != *" sudo "* ]] || die "runner is in wheel/sudo; refusing"
    # D6 (2026-11-03): the host now runs Sander's own dockerd (socket-activated,
    # /run/docker.sock root:docker 0660). Group docker = root on the host, so
    # runner must never be in it; nor in libvirt. Groups must be exactly runner + kvm.
    [[ "$g" != *" docker "* && "$g" != *" libvirt "* ]] || die "runner is in docker/libvirt (root-equivalent); refusing"
    [[ "$(id -nG runner | tr ' ' '\n' | sort | tr '\n' ' ')" == "kvm runner " ]] \
      || die "runner groups are not exactly 'runner kvm' (have:${g}); refusing"
    if command -v sudo >/dev/null; then runner_no_sudo || die "runner has sudo rights (or sudo -l output is unclear); refusing"; fi
    info "runner groups:${g}(exactly runner+kvm; no wheel/sudo/docker/libvirt)"
  fi
  # The home dir is created by useradd (fresh, as root, in root-owned /var/lib).
  if (( ! DRY )); then
    [[ ! -L /var/lib/forgejo-runner && -d /var/lib/forgejo-runner ]] || die "/var/lib/forgejo-runner missing or a symlink"
    [[ "$(stat -c %U /var/lib/forgejo-runner)" == runner ]] || die "/var/lib/forgejo-runner is not owned by runner"
    runner_dir /var/lib/forgejo-runner/.ssh 0700
    runner_dir /var/lib/forgejo-runner/vm 0750
  else
    info "[dry-run] would create (as runner) /var/lib/forgejo-runner/.ssh and /vm"
  fi
  run install -d -o root -g root -m 0755 /var/lib/vdh-runner-golden /var/lib/vdh-runner-stage /etc/vdh-runner /usr/local/libexec/vdh-runner /usr/local/lib/vdh-runner
  run install -d -o root -g root -m 0700 /var/cache/vdh-runner
}

step_binary() {
  say "forgejo-runner ${RUNNER_VERSION}"
  local bin=/usr/local/bin/forgejo-runner dl=/var/cache/vdh-runner/forgejo-runner-${RUNNER_VERSION}.download
  if [[ -x "$bin" ]] && [[ "$(sha256sum "$bin" | cut -d' ' -f1)" == "$RUNNER_SHA256" ]]; then
    info "already installed, sha256 ok"; return 0
  fi
  run curl -fsSL --proto '=https' -o "$dl" "$RUNNER_URL"
  if (( ! DRY )); then
    local have; have="$(sha256sum "$dl" | cut -d' ' -f1)"
    [[ "$have" == "$RUNNER_SHA256" ]] || die "forgejo-runner sha256 mismatch: got $have"
    info "sha256 ok: $have"
  fi
  run install -o root -g root -m 0755 "$dl" "$bin"
  (( DRY )) || info "$("$bin" --version)"
}

nsswitch_content() {
  printf 'passwd: files\ngroup: files\nshadow: files\nhosts: files dns\n'
}

runner_yaml() {
  cat <<EOF
# vdhwslin01 forgejo-runner config (chg-2026-10-05-031). Written by provision.sh.
log:
  level: info
  job_level: info
runner:
  file: /var/lib/forgejo-runner/.runner
  capacity: 1
  timeout: 3h
  shutdown_timeout: 5m
  insecure: false
  fetch_timeout: 30s
  fetch_interval: 10s
  report_interval: 1s
  # wq-204: the golden image's pre-loaded compliance tools (read-only mount below).
  envs:
    PP_COMPLIANCE_PRELOAD: /opt/vdh-preload
cache:
  enabled: false
container:
  network: ""
  enable_ipv6: false
  privileged: false
  # wq-204: /opt/vdh-preload is a path in the job VM (the docker_host below),
  # root-owned and filled at golden build time; mounted read-only, nothing else.
  options: "--add-host=${FORGE_HOST}:${ENVOY_FORGE_IP} -v /opt/vdh-preload:/opt/vdh-preload:ro"
  valid_volumes: ["/opt/vdh-preload"]
  # The VM's dockerd, reached over the ssh-forwarded socket at the same path
  # the VM uses; this is also what job containers get mounted (the VM's own).
  docker_host: "unix:///run/forgejo-runner/docker.sock"
  force_pull: false
host:
  workdir_parent: /var/lib/forgejo-runner/host-workdir
EOF
}

step_payload() {
  say "scripts, units and config"
  payload_vm_dispatch     | write_file /usr/local/libexec/vdh-runner/vm-dispatch 0755 root:root
  payload_vm_golden_build | write_file /usr/local/libexec/vdh-runner/vm-golden-build 0755 root:root
  payload_idle_poweroff   | write_file /usr/local/libexec/vdh-runner/idle-poweroff 0755 root:root
  payload_teamboot_record | write_file /usr/local/libexec/vdh-runner/teamboot-record 0755 root:root
  payload_input_sampler   | write_file /usr/local/libexec/vdh-runner/input-sampler 0755 root:root
  payload_nft_guard       | write_file /usr/local/libexec/vdh-runner/nft-guard 0755 root:root
  payload_teamboot_shell  | write_file /usr/local/lib/vdh-runner/teamboot-shell 0755 root:root
  payload_forgejo_runner_vm_service   | write_file /etc/systemd/system/forgejo-runner-vm.service 0644 root:root
  payload_idle_poweroff_service       | write_file /etc/systemd/system/idle-poweroff.service 0644 root:root
  payload_idle_poweroff_timer         | write_file /etc/systemd/system/idle-poweroff.timer 0644 root:root
  payload_vdh_input_sampler_service   | write_file /etc/systemd/system/vdh-input-sampler.service 0644 root:root
  payload_vdh_teamboot_record_service | write_file /etc/systemd/system/vdh-teamboot-record.service 0644 root:root
  payload_vdh_runner_nft_service      | write_file /etc/systemd/system/vdh-runner-nft.service 0644 root:root
  payload_vdh_runner_nft_guard_service | write_file /etc/systemd/system/vdh-runner-nft-guard.service 0644 root:root
  payload_vdh_runner_nft_guard_timer   | write_file /etc/systemd/system/vdh-runner-nft-guard.timer 0644 root:root
  printf '127.0.0.1 localhost\n::1 localhost\n%s %s\n' "$ENVOY_FORGE_IP" "$FORGE_HOST" \
    | write_file /etc/vdh-runner/hosts 0644 root:root
  nsswitch_content | write_file /etc/vdh-runner/nsswitch.conf 0644 root:root
  runner_yaml | write_file /etc/vdh-runner/runner.yaml 0644 root:root
  [[ -f /etc/vdh-runner/vm.env ]] || printf 'VM_CPUS=12\nVM_MEM=24G\n' | write_file /etc/vdh-runner/vm.env 0644 root:root
  # tsk-2026-12-14-122: the Mini waker writes its forge-queue report here as agent; idle-poweroff reads it.
  getent passwd agent >/dev/null || die "user agent missing (the waker's queue report needs it)"
  printf 'd /run/vdh-queue 0755 agent agent -\n' | write_file /etc/tmpfiles.d/vdh-queue.conf 0644 root:root
  run systemctl daemon-reload
}

step_vmkey() {
  say "host -> VM ssh key (private key stays on the host, 0600 runner)"
  if [[ -f /var/lib/forgejo-runner/.ssh/vm_ed25519 ]]; then info "exists"; return 0; fi
  run runuser -u runner -- ssh-keygen -q -t ed25519 -N '' -C runner@vdhwslin01-vm -f /var/lib/forgejo-runner/.ssh/vm_ed25519
}

nft_ruleset() {
  local allow; allow="$(IFS=,; echo "${SSH_ALLOW[*]}")"; allow="${allow//,/, }"
  local dns_rule
  if (( DNS_STUB )); then
    dns_rule='oifname "lo" ip daddr 127.0.0.53 meta l4proto { tcp, udp } th dport 53 accept comment "host resolver stub"'
  else
    local servers; servers="$(IFS=,; echo "${DNS_SERVERS[*]}")"; servers="${servers//,/, }"
    dns_rule="ip daddr { ${servers} } meta l4proto { tcp, udp } th dport 53 accept comment \"host resolver\""
  fi
  cat <<EOF
#!/usr/sbin/nft -f
# vdhwslin01 runner firewall (chg-2026-10-05-031). Written by provision.sh.
# Own table on top of the host's firewall; it never flushes the ruleset.
# A drop here is final; an accept here only ends THIS table's verdict.
table inet vdh_runner
delete table inet vdh_runner
table inet vdh_runner {
	set ssh_allow_v4 {
		type ipv4_addr
		elements = { ${allow} }
	}
	set nonpublic_v4 {
		type ipv4_addr
		flags interval
		elements = { 0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16,
			     172.16.0.0/12, 192.0.0.0/24, 192.168.0.0/16, 198.18.0.0/15,
			     224.0.0.0/4, 240.0.0.0/4 }
	}
	chain input {
		type filter hook input priority filter - 10; policy accept;
		iifname "lo" accept
		tcp dport { 22, ${UNLOCK_PORT} } ip saddr @ssh_allow_v4 accept
		tcp dport { 22, ${UNLOCK_PORT} } counter drop comment "22/${UNLOCK_PORT} only from cluster nodes, Mini, Sander's MacBook"
	}
	chain output {
		type filter hook output priority filter - 10; policy accept;
		meta skuid != "runner" accept
		ct state established,related accept
		${dns_rule}
		oifname "lo" ip daddr 127.0.0.1 tcp dport { 40022, 40023 } accept comment "host -> job VM ssh (qemu hostfwd)"
		oifname "lo" counter drop comment "runner/VM -> any other host service"
		meta nfproto ipv6 counter drop
		ip daddr ${ENVOY_FORGE_IP} tcp dport 443 accept comment "envoy-forge"
		ip daddr @nonpublic_v4 limit rate 6/minute burst 10 packets log prefix "vdh-runner-drop lan: " level info
		ip daddr @nonpublic_v4 counter drop comment "no RFC1918/LAN"
		tcp dport { 80, 443 } accept
		limit rate 6/minute burst 10 packets log prefix "vdh-runner-drop other: " level info
		counter drop
	}
}
EOF
}

step_firewall() {
  say "nftables (table inet vdh_runner)"
  nft_ruleset | write_file /etc/vdh-runner/vdh-runner.nft 0644 root:root
  # wq-238 (tsk-2026-12-20-195): the runner's dropped packets are logged (headers only, rate-limited, see the ruleset);
  # the journal keeps them, and everything else in it, for 7 days at most.
  printf '[Journal]\nMaxRetentionSec=7day\n' | write_file /etc/systemd/journald.conf.d/50-vdh-runner-log.conf 0644 root:root
  if (( DRY )); then info "[dry-run] would check, load and enable vdh-runner-nft.service"; return 0; fi
  run nft -c -f /etc/vdh-runner/vdh-runner.nft
  run systemctl enable vdh-runner-nft.service
  run systemctl restart vdh-runner-nft.service
  run systemctl restart systemd-journald
  /usr/local/libexec/vdh-runner/nft-guard check || die "table inet vdh_runner not loaded/complete"
  # Post-checks as uid runner (what a job VM gets).
  if runuser -u runner -- curl -s -o /dev/null -m 4 http://172.16.2.1/; then die "post-check: runner reached the LAN gateway; firewall not effective"; fi
  info "post-check ok: runner -> 172.16.2.1:80 blocked"
  journalctl -k --since "-2min" --no-pager 2>/dev/null | grep -q 'vdh-runner-drop lan: ' \
    && info "post-check ok: the dropped LAN packet is in the kernel log (vdh-runner-drop lan)" \
    || warn "post-check: no 'vdh-runner-drop lan' line in the kernel log (rate limit or log level); the drop itself held"
  if runuser -u runner -- curl -s -o /dev/null -m 4 "http://127.0.0.1:22/"; then die "post-check: runner reached host port 22"; fi
  info "post-check ok: runner -> host 127.0.0.1:22 blocked"
  if runuser -u runner -- curl -s -o /dev/null -m 8 https://deb.debian.org/; then info "post-check ok: runner -> internet 443 allowed"
  else warn "runner cannot reach https://deb.debian.org (DNS or egress?); the golden build will fail"; fi
  if runuser -u runner -- curl -s -o /dev/null -m 6 --resolve "${FORGE_HOST}:443:${ENVOY_FORGE_IP}" "https://${FORGE_HOST}/api/healthz"; then
    info "post-check ok: runner -> envoy-forge ${ENVOY_FORGE_IP}:443"
  else warn "runner cannot reach envoy-forge ${ENVOY_FORGE_IP}:443 yet (is envoy-forge landed?). Jobs need it (Argus R9)."; fi
}

# wq-204: sha256 over the golden build script and the base image pin.
golden_recipe() {
  { payload_vm_golden_build; printf '%s\n' "$BASE_SHA512"; } | sha256sum | cut -d' ' -f1
}

step_golden() {
  say "golden VM image"
  local golden=/var/lib/vdh-runner-golden/golden.qcow2 pin=/etc/vdh-runner/golden.sha256
  # wq-204: the golden image is rebuilt when its recipe changes (the build
  # script, which carries the cloud-init and pre-load pins, plus the base pin).
  # The wrapper passes fixed arguments, so --rebuild-golden alone cannot do it.
  local recipe_file=/etc/vdh-runner/golden.recipe recipe
  recipe="$(golden_recipe)"
  if (( ! REBUILD_GOLDEN )) && [[ -f "$golden" && -f "$pin" && -f /etc/vdh-runner/vm_known_hosts ]] \
     && [[ "$(sha256sum "$golden" | cut -d' ' -f1)" == "$(cut -d' ' -f1 "$pin")" ]] \
     && [[ -f "$recipe_file" && "$(cat "$recipe_file")" == "$recipe" ]]; then
    info "present, sha256 matches pin $(cut -c1-16 "$pin")..., recipe ${recipe:0:16}..."; return 0
  fi
  [[ -f "$golden" ]] && info "rebuilding: recipe ${recipe:0:16}... differs from the built one (or no pin)"
  local base=/var/cache/vdh-runner/${BASE_NAME}
  if [[ -f "$base" ]] && [[ "$(sha512sum "$base" | cut -d' ' -f1)" == "$BASE_SHA512" ]]; then info "base image cached, sha512 ok"
  else
    run curl -fsSL --proto '=https' -o "$base" "$BASE_URL"
    if (( ! DRY )); then
      [[ "$(sha512sum "$base" | cut -d' ' -f1)" == "$BASE_SHA512" ]] || die "base image sha512 mismatch"
      info "base image sha512 ok"
    fi
  fi
  # The base image goes to a ROOT-owned staging dir that runner can only read.
  run install -o root -g root -m 0444 "$base" /var/lib/vdh-runner-stage/base.qcow2
  local b=/var/lib/forgejo-runner/golden-build
  if (( DRY )); then info "[dry-run] would create (as runner) $b"; else runner_dir "$b" 0750; fi
  run runuser -u runner -- /usr/local/libexec/vdh-runner/vm-golden-build /var/lib/vdh-runner-stage/base.qcow2 "$b/golden.qcow2" "$b/known_hosts"
  if (( DRY )); then info "[dry-run] would promote golden + VM host key (read AS runner, written by root into root-owned paths)"; return 0; fi
  # Promotion (F1): the source is opened BY runner (runuser cat), so a symlink
  # there can only reach what runner may read anyway; root only writes into
  # its own directory and renames within it.
  local was_active=0
  if systemctl is-active --quiet forgejo-runner-vm.service 2>/dev/null; then was_active=1; run systemctl stop forgejo-runner-vm.service; fi
  local tmp=/var/lib/vdh-runner-golden/.golden.qcow2.new
  [[ ! -L "$tmp" ]] || die "$tmp is a symlink"
  echo "+ runuser -u runner -- cat $b/golden.qcow2 > $tmp"
  runuser -u runner -- cat "$b/golden.qcow2" > "$tmp"
  chmod 0444 "$tmp"; chown root:root "$tmp"
  run mv -f "$tmp" "$golden"
  local kh; kh="$(runuser -u runner -- cat "$b/known_hosts")"
  grep -qvE '^vdh-job-vm (ssh-ed25519|ecdsa-sha2-nistp256|ssh-rsa) [A-Za-z0-9+/=]+$' <<<"$kh" \
    && die "VM known_hosts from the build has unexpected lines; refusing"
  [[ -n "$kh" ]] || die "VM known_hosts from the build is empty"
  printf '%s\n' "$kh" | write_file /etc/vdh-runner/vm_known_hosts 0644 root:root
  sha256sum "$golden" | cut -d' ' -f1 | write_file "$pin" 0644 root:root
  printf '%s\n' "$recipe" | write_file "$recipe_file" 0644 root:root
  info "golden sha256: $(cat "$pin"), recipe ${recipe:0:16}..."
  if (( was_active )); then run systemctl start forgejo-runner-vm.service; fi
  return 0
}

step_register() {
  say "register runner ${RUNNER_NAME} (labels ${RUNNER_LABELS})"
  if [[ -e /var/lib/forgejo-runner/.runner || -L /var/lib/forgejo-runner/.runner ]]; then info "already registered (.runner exists)"; return 0; fi
  local token="$REG_TOKEN"
  if [[ "$token" == "-" ]]; then
    if (( DRY )); then token=dry-run-token
    else read -r -s -p "One-time runner registration token: " token </dev/tty; echo; fi
  fi
  [[ -n "$token" ]] || die "--reg-token required (use - for a hidden prompt)"
  # Registration is a one-time call by ROOT over the normal LAN path
  # (forge via envoy-internal), so it works before envoy-forge exists. Jobs
  # never use that path: the runner service and its VMs only reach the forge
  # via envoy-forge (hosts pin + nftables for uid runner).
  # The resulting .runner is written in a ROOT-only staging dir, then handed
  # to runner, which writes its own file (umask 077, noclobber); root never
  # writes into runner's tree (F1). The staged copy is removed.
  local stage=/var/lib/vdh-runner-stage/reg
  run install -d -o root -g root -m 0700 "$stage"
  run rm -f -- /var/lib/vdh-runner-stage/reg/.runner
  local cmd=(/usr/local/bin/forgejo-runner register --no-interactive --instance "$FORGE_URL"
    --name "$RUNNER_NAME" --labels "$RUNNER_LABELS" --token)
  # Print without the token; never log it.
  printf '%s' "$( (( DRY )) && echo '[dry-run]' || echo '+')"; printf ' %q' "${cmd[@]}"; echo ' <token redacted>   (in /var/lib/vdh-runner-stage/reg, as root)'
  if (( DRY )); then info "[dry-run] would hand .runner to runner (umask 077, noclobber) and remove the staged copy"; return 0; fi
  ( cd "$stage" && umask 077 && "${cmd[@]}" "$token" )
  token=""; REG_TOKEN=""
  local sf=/var/lib/vdh-runner-stage/reg/.runner
  [[ -f "$sf" && ! -L "$sf" && -s "$sf" ]] || die "registration did not write a regular .runner"
  echo "+ runuser -u runner -- sh -c 'umask 077; set -C; cat > /var/lib/forgejo-runner/.runner' < $sf"
  runuser -u runner -- sh -c 'umask 077; set -C; cat > /var/lib/forgejo-runner/.runner' < "$sf" \
    || die "could not hand .runner to runner (exists or symlink?)"
  run rm -f -- /var/lib/vdh-runner-stage/reg/.runner
  local f=/var/lib/forgejo-runner/.runner
  [[ -f "$f" && ! -L "$f" && -s "$f" ]] || die ".runner missing after hand-over"
  [[ "$(stat -c '%a %U' "$f")" == "600 runner" ]] || die ".runner is not 0600 runner: $(stat -c '%a %U' "$f")"
  info ".runner written (0600 runner), staged copy removed. Regenerate the registration token on the forge now (Argus R7)."
}

step_services() {
  say "services"
  run systemctl daemon-reload
  run systemctl enable --now vdh-teamboot-record.service
  run systemd-tmpfiles --create /etc/tmpfiles.d/vdh-queue.conf
  run systemctl enable --now idle-poweroff.timer
  run systemctl enable vdh-input-sampler.service
  # Apply the updated unit on the current team boot.
  if [[ -f /run/team-boot ]]; then run systemctl restart vdh-input-sampler.service; fi
  run systemctl enable --now vdh-runner-nft-guard.timer
  run systemctl enable forgejo-runner-vm.service
  run systemctl restart forgejo-runner-vm.service
  (( DRY )) && return 0
  local since; since="$(date '+%Y-%m-%d %H:%M:%S')"
  info "waiting up to 4 min for the first job VM (boot + ssh + docker)..."
  for _ in $(seq 1 48); do
    if journalctl -u forgejo-runner-vm.service --since "$since" -o cat 2>/dev/null | grep -q 'VM ready; waiting for one job'; then
      info "post-check ok: job VM up, runner waiting for a job"; return 0
    fi
    if journalctl -u forgejo-runner-vm.service --since "$since" -o cat 2>/dev/null | grep -q 'not reachable via envoy-forge yet'; then
      info "post-check: runner service up, waiting for envoy-forge (expected until it lands); no VM is booted meanwhile"; return 0
    fi
    sleep 5
  done
  warn "no 'VM ready' within 4 min; see: journalctl -u forgejo-runner-vm -b"
}

initramfs_rebuild() {
  local log; log="/var/log/vdh-runner-initramfs-$(date +%Y%m%dT%H%M%S).log"
  local tool=(mkinitcpio -P)
  command -v limine-mkinitcpio >/dev/null && tool=(limine-mkinitcpio)
  if (( DRY )); then run "${tool[@]}"; return 0; fi
  printf '+'; printf ' %q' "${tool[@]}"; echo " (log: $log)"
  set +e; "${tool[@]}" 2>&1 | tee "$log"; local rc=${PIPESTATUS[0]}; set -e
  local n_enc n_ours n_wrap
  n_enc="$(grep -c 'Running build hook: \[encryptssh\]' "$log" || true)"
  n_ours="$(grep -c 'Running build hook: \[vdh-teamboot\]' "$log" || true)"
  n_wrap="$(grep -c 'vdh-teamboot: wrapped /bin/cryptsetup_shell' "$log" || true)"
  info "images with encryptssh: $n_enc, with vdh-teamboot: $n_ours, wrapped: $n_wrap, exit: $rc"
  (( rc == 0 && n_enc > 0 && n_enc == n_ours && n_ours == n_wrap )) \
    || die "initramfs rebuild did not include vdh-teamboot in every image (log $log). Console unlock is unaffected; tell Heph before relying on team boots."
}

print_initrd_hostkeys() {
  echo "    controller known_hosts lines (PUBLIC host keys of the ${INITRD_SSHD} unlock server):"
  local f
  if [[ "$INITRD_SSHD" == remote-unlock ]]; then
    dropbearkey -y -f "$REMOTE_UNLOCK_HOSTKEY" | awk -v h="[${BOX_IP}]:${UNLOCK_PORT}" '/^(ssh-|ecdsa-)/{print "    " h " " $1 " " $2}'
  elif [[ "$INITRD_SSHD" == dropbear ]]; then
    for f in /etc/dropbear/dropbear_ed25519_host_key /etc/dropbear/dropbear_ecdsa_host_key /etc/dropbear/dropbear_rsa_host_key; do
      [[ -s "$f" ]] || continue
      dropbearkey -y -f "$f" | awk -v h="[${BOX_IP}]:${UNLOCK_PORT}" '/^(ssh-|ecdsa-)/{print "    " h " " $1 " " $2}'
    done
  else
    f=/etc/tinyssh/sshkeydir/ed25519.pk
    [[ -s "$f" ]] && echo "    [${BOX_IP}]:${UNLOCK_PORT} ssh-ed25519 $({ printf '\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20'; cat "$f"; } | base64 -w0)"
  fi
  return 0
}

step_initramfs() {
  say "initramfs: controller unlock key + team-boot marker"
  local blob opts line
  blob="$(awk '{print $2}' <<<"$CTRL_PUBKEY")"
  opts=""; [[ "$INITRD_SSHD" == dropbear || "$INITRD_SSHD" == remote-unlock ]] && opts="no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-pty "
  line="${opts}ssh-ed25519 ${blob} ${KEY_COMMENT}"
  if grep -qF "$blob" "$INITRD_KEYFILE"; then info "controller key already in $INITRD_KEYFILE"
  else
    # keep the file's own mode/owner (never widen or change who can read the unlock key)
    local kmode kowner; kmode="$(stat -c '%a' "$INITRD_KEYFILE")"; kowner="$(stat -c '%U:%G' "$INITRD_KEYFILE")"
    # the backup of the existing unlock keys: next to the file, except for remote-unlock
    # whose directory is a hook input (keep it free of extra files)
    local bak="${INITRD_KEYFILE}.vdh-orig"
    [[ "$INITRD_SSHD" == remote-unlock ]] && bak=${REMOTE_UNLOCK_BACKUP_DIR}/remote-unlock-authorized_keys.vdh-orig
    if [[ ! -f "$bak" ]]; then
      run install -d -m 0700 -o root -g root "$(dirname "$bak")"
      run cp -a "$INITRD_KEYFILE" "$bak"
    fi
    { cat "$INITRD_KEYFILE"; [[ -n "$(tail -c1 "$INITRD_KEYFILE")" ]] && echo; echo "$line"; } | write_file "$INITRD_KEYFILE" "$kmode" "$kowner"
    if (( ! DRY )); then
      # fail closed: every key that was there before must still be there, plus ours
      if ! grep -qF "$blob" "$INITRD_KEYFILE" || [[ -n "$(comm -23 <(sort "$bak") <(sort "$INITRD_KEYFILE"))" ]]; then
        cp -a "$bak" "$INITRD_KEYFILE"
        die "post-check: $INITRD_KEYFILE lost a key; restored from $bak, nothing else changed"
      fi
    fi
  fi
  payload_initcpio_install_vdh_teamboot | write_file /etc/initcpio/install/vdh-teamboot 0644 root:root
  if [[ " $(effective_hooks) " == *" vdh-teamboot "* ]]; then info "vdh-teamboot already in HOOKS"
  else
    printf '# chg-2026-10-05-031: mark ssh-unlocked boots as team boots. Remove to undo.\nHOOKS+=(vdh-teamboot)\n' \
      | write_file /etc/mkinitcpio.conf.d/zz-vdh-teamboot.conf 0644 root:root
  fi
  if (( ! DRY )); then
    [[ " $(effective_hooks) " == *" encryptssh "*" vdh-teamboot "* ]] || die "vdh-teamboot is not after encryptssh in HOOKS"
  fi
  initramfs_rebuild
  print_initrd_hostkeys
}

read_passphrase() {
  local p
  if [[ -t 0 ]]; then read -r -s -p "Controller LUKS passphrase (paste; it is not shown): " p; echo
  else IFS= read -r p || true; fi
  [[ "$p" =~ ^[A-Za-z0-9]{40,}$ ]] || die "passphrase must be the generated alphanumeric value (40+ chars); nothing changed"
  PASS="$p"
}

slot_of() { # prints the keyslot that the passphrase opens, or nothing
  cryptsetup open --test-passphrase -v --key-file=<(printf '%s' "$PASS") "$LUKS_DEV" 2>/dev/null \
    | sed -n 's/^Key slot \([0-9]*\) unlocked.*/\1/p' | head -n1
}

step_keyslot() {
  say "LUKS: separate controller keyslot on $LUKS_DEV"
  if (( DRY )); then info "[dry-run] would read the passphrase from stdin, test it, and cryptsetup luksAddKey $LUKS_DEV <(passphrase) if absent"; return 0; fi
  PASS=""; read_passphrase
  local slot; slot="$(slot_of)"
  if [[ -n "$slot" ]]; then info "already present in keyslot $slot"
  else
    [[ -r /dev/tty ]] || die "cryptsetup needs your EXISTING passphrase on a terminal"
    echo "+ cryptsetup luksAddKey $LUKS_DEV <(controller passphrase)   (type YOUR existing LUKS passphrase when asked)"
    cryptsetup luksAddKey "$LUKS_DEV" <(printf '%s' "$PASS") </dev/tty
    slot="$(slot_of)"
    [[ -n "$slot" ]] || die "post-check: the controller passphrase does not open $LUKS_DEV"
  fi
  PASS=""
  printf '%s\n' "$slot" | write_file /etc/vdh-runner/luks-keyslot 0644 root:root
  info "controller keyslot: $slot  (revoke: sudo cryptsetup luksKillSlot $LUKS_DEV $slot)"
}

step_report() {
  say "SEND THIS BACK to Atlas (no secrets in it)"
  info "provision.sh sha256: $(sha256sum "$0" | cut -d' ' -f1)"
  info "forgejo-runner: $(/usr/local/bin/forgejo-runner --version 2>/dev/null || echo missing)"
  info "golden sha256: $(cat /etc/vdh-runner/golden.sha256 2>/dev/null || echo missing)"
  info "golden recipe: $(cat /etc/vdh-runner/golden.recipe 2>/dev/null || echo missing) (want $(golden_recipe))"
  info "runner registered: $([[ -s /var/lib/forgejo-runner/.runner ]] && echo yes || echo no)"
  info "registration scope expected: org ${RUNNER_SCOPE} (Atlas verifies owner/repo of the runner on the forge)"
  info "job image: ${JOB_IMAGE}"
  info "luks keyslot: $(cat /etc/vdh-runner/luks-keyslot 2>/dev/null || echo none)"
  local u; for u in vdh-runner-nft.service vdh-runner-nft-guard.timer forgejo-runner-vm.service idle-poweroff.timer vdh-input-sampler.service vdh-teamboot-record.service; do
    info "$u: $(systemctl is-enabled "$u" 2>/dev/null || true)/$(systemctl is-active "$u" 2>/dev/null || true)"
  done
  info "runner groups: $(id -nG runner 2>/dev/null || echo none)"
  [[ -n "$INITRD_SSHD" ]] && print_initrd_hostkeys
  return 0
}

uninstall() {
  say "uninstall (rollback of everything provision.sh added)"
  (( DRY )) || (( EUID == 0 )) || die "run with sudo"
  run systemctl disable --now vdh-runner-nft-guard.timer forgejo-runner-vm.service idle-poweroff.timer vdh-input-sampler.service vdh-teamboot-record.service vdh-runner-nft.service || true
  local kf
  for kf in /etc/dropbear/root_key /etc/tinyssh/root_key "${REMOTE_UNLOCK_DIR}/authorized_keys"; do
    if ! { [[ -f "$kf" ]] && grep -q " ${KEY_COMMENT}\$" "$kf"; }; then continue; fi
    grep -v " ${KEY_COMMENT}\$" "$kf" | write_file "$kf" "$(stat -c '%a' "$kf")" "$(stat -c '%U:%G' "$kf")"
  done
  run rm -f -- /etc/mkinitcpio.conf.d/zz-vdh-teamboot.conf /etc/initcpio/install/vdh-teamboot
  if command -v mkinitcpio >/dev/null; then
    if command -v limine-mkinitcpio >/dev/null; then run limine-mkinitcpio; else run mkinitcpio -P; fi
  fi
  run rm -f -- /etc/systemd/system/forgejo-runner-vm.service /etc/systemd/system/idle-poweroff.service \
    /etc/systemd/system/idle-poweroff.timer /etc/systemd/system/vdh-teamboot-record.service \
    /etc/systemd/system/vdh-runner-nft.service /etc/systemd/system/vdh-input-sampler.service
  run systemctl daemon-reload
  run rm -f -- /usr/local/libexec/vdh-runner/vm-dispatch /usr/local/libexec/vdh-runner/vm-golden-build \
    /usr/local/libexec/vdh-runner/idle-poweroff /usr/local/libexec/vdh-runner/teamboot-record \
    /usr/local/libexec/vdh-runner/input-sampler /run/vdh-input/state \
    /usr/local/lib/vdh-runner/teamboot-shell /usr/local/bin/forgejo-runner \
    /var/lib/vdh-runner-golden/golden.qcow2 /var/lib/vdh-runner-stage/base.qcow2 \
    /usr/local/libexec/vdh-runner/nft-guard /etc/systemd/system/vdh-runner-nft-guard.service \
    /etc/systemd/system/vdh-runner-nft-guard.timer \
    /etc/tmpfiles.d/vdh-queue.conf /run/vdh-queue/state
  local slot=""; [[ -f /etc/vdh-runner/luks-keyslot ]] && slot="$(cat /etc/vdh-runner/luks-keyslot)"
  [[ -d /etc/vdh-runner ]] && run find /etc/vdh-runner -mindepth 1 -delete
  [[ -d /var/cache/vdh-runner ]] && run find /var/cache/vdh-runner -mindepth 1 -delete
  if id runner >/dev/null 2>&1; then run userdel --remove runner; fi
  if id vdh-sampler >/dev/null 2>&1; then run userdel vdh-sampler; fi
  say "left for you (on purpose, they need you):"
  [[ -n "$slot" ]] && info "LUKS: sudo cryptsetup luksKillSlot <luks-device> $slot   (asks a remaining passphrase)"
  info "forge: Atlas deletes runner '${RUNNER_NAME}' on the forge"
}

# prov_lock_take: (re)write the provisioning lock with this boot's id and the
# uptime now, atomically. idle-poweroff KEEPs while it is younger than 2 h.
prov_lock_take() {
  (( DRY )) && return 0
  local dir boot up
  dir="$(dirname "$PROV_LOCK")"
  boot="$(tr -d '[:space:]' < "${PROV_PROC}/sys/kernel/random/boot_id")"
  up="$(cut -d. -f1 < "${PROV_PROC}/uptime")"
  [[ -n "$boot" && "$up" =~ ^[0-9]+$ ]] || die "cannot read boot_id/uptime for the provisioning lock"
  [[ ! -L "$dir" ]] || die "$dir is a symlink; refusing"
  [[ -d "$dir" ]] || mkdir -m 0755 "$dir"
  [[ ! -L "$PROV_LOCK" && ! -L "${PROV_LOCK}.new" ]] || die "provisioning lock is a symlink; refusing"
  printf 'boot_id=%s\nsince=%s\npid=%s\n' "$boot" "$up" "$$" > "${PROV_LOCK}.new"
  mv -f "${PROV_LOCK}.new" "$PROV_LOCK"
  (( PROV_LOCK_SAID )) || info "provisioning lock taken: $PROV_LOCK (idle-poweroff keeps the box on until it is released or 2 h stale)"
  PROV_LOCK_SAID=1
}

# prov_lock_release: only after every step succeeded (the sampler has been
# restarted by step_services by then). A failed run never gets here.
prov_lock_release() {
  (( DRY )) && return 0
  [[ -e "$PROV_LOCK" ]] || return 0
  rm -f -- "$PROV_LOCK"
  info "provisioning lock released"
}

run_steps() {
  local s
  for s in "${STEPS[@]}"; do
    [[ "$s" == preflight ]] || prov_lock_take
    "step_${s}"
  done
  prov_lock_release
}

main() {
  parse_args "$@"
  if (( UNINSTALL )); then uninstall; exit 0; fi
  run_steps
  say "done$( (( DRY )) && echo ' (dry-run: nothing changed)')"
}

# Run only when executed (tests/arch-container.sh sources it for unit checks).
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then main "$@"; fi
