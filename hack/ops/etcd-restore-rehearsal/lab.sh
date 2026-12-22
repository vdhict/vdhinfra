#!/usr/bin/env bash
# Throwaway Talos cluster in QEMU for the etcd restore rehearsal (tsk-2026-12-21-135, runbook track F section 6.1).
# Rootless: a user + network namespace made by pasta, with its own bridge. It holds no production secret, uses its
# own generated certificates and its own talosconfig/kubeconfig under $LAB, never ~/.talos or ~/.kube.
# Needs a Linux x86_64 host with read/write /dev/kvm, qemu-system-x86_64, pasta, nft, jq and about 20 GB free memory.
set -euo pipefail

LAB=${LAB:-$HOME/work/etcd-rehearsal}
TALOS=${TALOS:-v1.14.8}
K8S=${K8S:-1.35.12}
SCHEMATIC=4b3cd373a192c8469e859b7a0cfbed3ecc3577c4a2d346a37b0aeff9cd17cdb0   # production, kubernetes/main/talos/schematic.yaml
NET=10.90.0
VIP=$NET.10
declare -A IP=([cp1]=$NET.11 [cp2]=$NET.12 [cp3]=$NET.13 [w1]=$NET.21 [w2]=$NET.22)
NODES=(cp1 cp2 cp3 w1 w2)
CPS=(cp1 cp2 cp3)
export TALOSCONFIG=$LAB/talosconfig KUBECONFIG=$LAB/kubeconfig PATH=$LAB/bin:$PATH
export HELM_CACHE_HOME=$LAB/helm/cache HELM_CONFIG_HOME=$LAB/helm/config HELM_DATA_HOME=$LAB/helm/data
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

fetch() {
  mkdir -p "$LAB"/{bin,boot,disk,log,cfg,helm}
  local rel=https://github.com/siderolabs/talos/releases/download/$TALOS f
  if [ ! -x "$LAB/bin/talosctl" ]; then
    for f in talosctl-linux-amd64 vmlinuz-amd64 initramfs-amd64.xz sha256sum.txt; do
      curl -fsSL -o "$LAB/boot/$f" "$rel/$f"
    done
    (cd "$LAB/boot" && grep -E ' \*?(talosctl-linux-amd64|vmlinuz-amd64|initramfs-amd64\.xz)$' sha256sum.txt | sha256sum -c -)
    install -m755 "$LAB/boot/talosctl-linux-amd64" "$LAB/bin/talosctl"
  fi
  if [ ! -x "$LAB/bin/kubectl" ]; then
    curl -fsSL -o "$LAB/bin/kubectl" "https://dl.k8s.io/release/v$K8S/bin/linux/amd64/kubectl"
    echo "$(curl -fsSL "https://dl.k8s.io/release/v$K8S/bin/linux/amd64/kubectl.sha256")  $LAB/bin/kubectl" | sha256sum -c -
    chmod 755 "$LAB/bin/kubectl"
  fi
  if [ ! -x "$LAB/bin/helm" ]; then
    local hv=${HELM:-v3.19.0} d
    d=$(mktemp -d "$LAB/boot/helm.XXXX")
    curl -fsSL -o "$d/h.tgz" "https://get.helm.sh/helm-$hv-linux-amd64.tar.gz"
    echo "$(curl -fsSL "https://get.helm.sh/helm-$hv-linux-amd64.tar.gz.sha256sum" | cut -d' ' -f1)  $d/h.tgz" | sha256sum -c -
    tar -xzf "$d/h.tgz" -C "$d" && install -m755 "$d/linux-amd64/helm" "$LAB/bin/helm"
  fi
  if [ ! -x "$LAB/bin/etcdutl" ]; then   # same minor as the etcd that Talos runs (3.7 with Talos 1.14)
    local ev=${ETCD:-v3.7.4} e rel2
    e=$(mktemp -d "$LAB/boot/etcd.XXXX"); rel2=https://github.com/etcd-io/etcd/releases/download/$ev
    curl -fsSL -o "$e/etcd-$ev-linux-amd64.tar.gz" "$rel2/etcd-$ev-linux-amd64.tar.gz"
    (cd "$e" && curl -fsSL "$rel2/SHA256SUMS" | grep "etcd-$ev-linux-amd64.tar.gz$" | sha256sum -c -)
    tar -xzf "$e/etcd-$ev-linux-amd64.tar.gz" -C "$e" && install -m755 "$e/etcd-$ev-linux-amd64/etcdutl" "$LAB/bin/etcdutl"
  fi
}

# The namespace lives as long as the "sleep" that pasta starts; every other command enters it with nsenter.
ns_pid() { pgrep -u "$(id -u)" -xf 'etcdlab-ns infinity'; }   # pasta has its own pid namespace, so look it up from outside
ns_up() {
  if ns_pid >/dev/null; then return; fi
  setsid -f pasta --config-net -t none -u none -T none -U none -- \
    bash -c 'exec -a etcdlab-ns sleep infinity' >"$LAB/log/pasta.log" 2>&1 </dev/null
  for _ in $(seq 40); do ns_pid >/dev/null && break; sleep 0.25; done
  inns bash -euc "
    up=\$(ip -j route show default | jq -r '.[0].dev')
    ip link add br0 type bridge; ip addr add $NET.1/24 dev br0; ip link set br0 up
    echo 1 > /proc/sys/net/ipv4/ip_forward
    nft add table ip lab; nft add chain ip lab post '{ type nat hook postrouting priority 100; }'
    nft add rule ip lab post ip saddr $NET.0/24 oifname \"\$up\" masquerade"
}
inns() { nsenter -t "$(ns_pid)" -U -n --preserve-credentials -- "$@"; }

gen() {
  [ -s "$LAB/secrets.yaml" ] || talosctl gen secrets -o "$LAB/secrets.yaml"
  rm -rf "$LAB/cfg/base"; mkdir -p "$LAB/cfg/base"
  talosctl gen config etcd-rehearsal "https://$VIP:6443" --with-secrets "$LAB/secrets.yaml" \
    --kubernetes-version "$K8S" --install-disk /dev/vda --install-image "factory.talos.dev/metal-installer/$SCHEMATIC:$TALOS" \
    --with-docs=false --with-examples=false --config-patch "@$here/patch-all.yaml" --config-patch "@$here/patch-loopback-rule.yaml" \
    --config-patch-control-plane "@$here/patch-cp.yaml" -o "$LAB/cfg/base" >/dev/null
  local n t
  for n in "${NODES[@]}"; do
    case $n in cp*) t=controlplane;; *) t=worker;; esac
    talosctl machineconfig patch "$LAB/cfg/base/$t.yaml" --patch "apiVersion: v1alpha1
kind: HostnameConfig
hostname: $n
auto: off" -o "$LAB/cfg/$n.yaml"
    talosctl validate --mode metal --config "$LAB/cfg/$n.yaml"
  done
  [ -s "$TALOSCONFIG" ] || cp "$LAB/cfg/base/talosconfig" "$TALOSCONFIG"
  talosctl config endpoint "${IP[cp1]}" "${IP[cp2]}" "${IP[cp3]}"
}

vm_up() {
  local i=0 n
  for n in "${NODES[@]}"; do
    i=$((i + 1))
    if [ -s "$LAB/$n.pid" ] && kill -0 "$(cat "$LAB/$n.pid")" 2>/dev/null; then continue; fi
    [ -f "$LAB/disk/$n.qcow2" ] || qemu-img create -q -f qcow2 "$LAB/disk/$n.qcow2" 20G
    inns ip link show "tap-$n" >/dev/null 2>&1 || inns bash -euc "ip tuntap add tap-$n mode tap; ip link set tap-$n master br0 up"
    inns qemu-system-x86_64 -name "etcdlab-$n" -machine q35,accel=kvm -cpu host -smp 4 -m 4096 \
      -kernel "$LAB/boot/vmlinuz-amd64" -initrd "$LAB/boot/initramfs-amd64.xz" \
      -append "talos.platform=metal console=ttyS0 init_on_alloc=1 slab_nomerge pti=on net.ifnames=0 ip=${IP[$n]}::$NET.1:255.255.255.0:$n:eth0:off:1.1.1.1:8.8.8.8" \
      -drive "file=$LAB/disk/$n.qcow2,if=virtio,format=qcow2" -device virtio-rng-pci \
      -netdev "tap,id=n0,ifname=tap-$n,script=no,downscript=no" -device "virtio-net-pci,netdev=n0,mac=52:54:00:90:00:0$i" \
      -display none -serial "file:$LAB/log/$n.console" -daemonize -pidfile "$LAB/$n.pid"
  done
}

down() {
  local n
  for n in "${NODES[@]}"; do [ -s "$LAB/$n.pid" ] && kill "$(cat "$LAB/$n.pid")" 2>/dev/null; rm -f "$LAB/$n.pid"; done
  if ns_pid >/dev/null; then kill "$(ns_pid)"; fi
  if [ "${1:-}" = --wipe ]; then rm -rf "$LAB/disk" "$LAB/cfg" "$LAB/bump" "$LAB"/{secrets.yaml,talosconfig,kubeconfig} "$LAB"/*.db; fi
  return 0
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  case "${1:-}" in
    fetch | ns_up | gen | vm_up) "$1" ;;
    down) shift; down "$@" ;;
    run) shift; inns "$@" ;;
    *) echo "usage: lab.sh fetch|ns_up|gen|vm_up|run <cmd>|down [--wipe]" >&2; exit 2 ;;
  esac
fi
