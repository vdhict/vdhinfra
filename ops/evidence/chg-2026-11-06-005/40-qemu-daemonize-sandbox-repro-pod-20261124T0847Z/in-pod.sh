#!/usr/bin/env bash
# chg-2026-11-06-005: does qemu -sandbox ...,spawn=deny + -daemonize exit 1 before opening -serial file:?
set -u
pacman -Sy --noconfirm --needed qemu-base linux >/tmp/pacman.log 2>&1 || { tail -5 /tmp/pacman.log; exit 9; }
echo "# $(qemu-system-x86_64 --version | head -1); $(pacman -Q qemu-base qemu-system-x86 2>/dev/null | tr '\n' ' ')"
SB=(-sandbox on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny)
base=(-machine q35,accel=tcg,smm=off -m 256M -no-reboot -nodefaults -no-user-config -display none -vga none
      -kernel /boot/vmlinuz-linux -append 'console=ttyS0 earlyprintk=serial,ttyS0 loglevel=8')
for c in A B C D; do mkdir -p /tmp/$c; done
echo "## A: exact flags, -sandbox spawn=deny + -daemonize"
qemu-system-x86_64 "${base[@]}" "${SB[@]}" -name a -serial file:/tmp/A/console.log -daemonize -pidfile /tmp/A/qemu.pid 2>/tmp/A/stderr
echo "A rc=$?  console.log: $(test -e /tmp/A/console.log && echo "exists $(stat -c %s /tmp/A/console.log) bytes" || echo absent)  pidfile: $(test -e /tmp/A/qemu.pid && echo exists || echo absent)  stderr bytes: $(stat -c %s /tmp/A/stderr)"
echo "## B: same sandbox, no -daemonize, backgrounded from bash with -pidfile"
qemu-system-x86_64 "${base[@]}" "${SB[@]}" -name b -serial file:/tmp/B/console.log -pidfile /tmp/B/qemu.pid 2>/tmp/B/stderr &
bpid=$!
for _ in $(seq 1 50); do [[ -s /tmp/B/qemu.pid ]] && break; sleep 0.2; done
for _ in $(seq 1 60); do grep -aq 'Linux version' /tmp/B/console.log 2>/dev/null && break; sleep 1; done
echo "B bash pid $bpid, pidfile $(cat /tmp/B/qemu.pid 2>/dev/null || echo absent), alive: $(kill -0 $bpid 2>/dev/null && echo yes || echo no), console.log: $(stat -c %s /tmp/B/console.log 2>/dev/null || echo absent) bytes"
echo "B console tail:"; tail -c 700 /tmp/B/console.log | tr -cd "\12\40-\176"; echo; echo "B banner: $(grep -a -m1 'Linux version' /tmp/B/console.log | cut -c1-120 | tr -cd '\40-\176')"
kill -TERM $bpid; wait $bpid; echo "B exit after our kill: $?"
echo "## C (control): -daemonize WITHOUT -sandbox"
qemu-system-x86_64 "${base[@]}" -name c -serial file:/tmp/C/console.log -daemonize -pidfile /tmp/C/qemu.pid 2>/tmp/C/stderr
echo "C rc=$?  console.log: $(test -e /tmp/C/console.log && echo exists || echo absent)  pidfile: $(cat /tmp/C/qemu.pid 2>/dev/null || echo absent)"
kill -TERM "$(cat /tmp/C/qemu.pid)" 2>/dev/null; sleep 1
echo "## D (control): -daemonize with -sandbox on (spawn NOT denied)"
qemu-system-x86_64 "${base[@]}" -sandbox on,obsolete=deny,elevateprivileges=deny,resourcecontrol=deny -name d -serial file:/tmp/D/console.log -daemonize -pidfile /tmp/D/qemu.pid 2>/dev/null; echo "D rc=$?"
kill -TERM "$(cat /tmp/D/qemu.pid 2>/dev/null)" 2>/dev/null
echo "## done"
