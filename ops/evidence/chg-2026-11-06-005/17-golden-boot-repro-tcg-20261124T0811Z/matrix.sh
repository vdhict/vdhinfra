#!/usr/bin/env bash
# boot matrix under TCG: does the kernel banner appear within 150 s?
S="$1"; img="$S/img/debian.qcow2"; out="$S/golden-repro"
run() { # name machine cpu
  local name="$1" mach="$2" cpu="$3" log="$out/m-$1-console.log"
  qemu-system-x86_64 -machine "$mach" -cpu "$cpu" -smp 4 -m 4G -nodefaults -no-user-config -display none -vga none \
    -device virtio-rng-pci -no-reboot -snapshot -serial "file:$log" \
    -drive "file=$img,if=virtio,format=qcow2" -netdev user,id=n0,ipv6=off -device virtio-net-pci,netdev=n0 &
  local pid=$! t=0
  while kill -0 $pid 2>/dev/null && ! grep -aq 'Linux version' "$log" 2>/dev/null && (( t < 150 )); do sleep 2; t=$((t+2)); done
  local alive=no; kill -0 $pid 2>/dev/null && alive=yes
  kill -TERM $pid 2>/dev/null; wait $pid 2>/dev/null
  echo "$name machine=$mach cpu=$cpu t=${t}s qemu_alive=$alive grub_boots=$(grep -ac 'Booting `Debian' "$log") kernel_banner=$(grep -ac 'Linux version' "$log")"
}
run q35-11.1-smmon q35,accel=tcg Haswell-v4
run q35-10.0-smmon pc-q35-10.0,accel=tcg Haswell-v4
run i440fx-smmon pc,accel=tcg Haswell-v4
run q35-11.1-smmoff q35,accel=tcg,smm=off Haswell-v4
run q35-11.1-smmoff-max q35,accel=tcg,smm=off max
