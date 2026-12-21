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
