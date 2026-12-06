#!/bin/bash
# chg-2026-10-21-003: vdhwslin01 SOP-023 (user space) + read-only TPM2/LUKS survey + AGR-114 power-off.
# RUN ON THE MACBOOK: the agent key (~/.ssh/vdhwslin01_login) and the pinned host key (alias vdhwslin01)
# live only there (SOP-023). The Mini has neither.
# Scope (owner 14-10): ssh as `agent`, no sudo, no cryptsetup writes, no systemd-cryptenroll enroll,
# no system config change. Never reads ~/.config/vdhwslin01/luks-passphrase. Prints no secret.
# Usage: $0 survey  [outdir]  -> read-only survey, writes wslin-survey-<UTC>.txt (write-once name)
#        $0 poweroff [outdir] -> AGR-114: refuses when sheijden has any session other than the seat0 autologin,
#                                or a block inhibitor exists; else `systemctl poweroff` as agent, polls tcp 22.
set -u
MODE="${1:-survey}"
OUT="${2:-$HOME/wslin-chg-2026-10-21-003}"
BOX=172.16.3.205
mkdir -p "$OUT"
LOG="$OUT/wslin-$MODE-$(date -u +%Y%m%dT%H%M%SZ).txt"
[ -e "$LOG" ] && { echo "refuse: $LOG exists (write-once)"; exit 9; }
exec > >(tee "$LOG") 2>&1
say() { echo "$(date -u +%FT%TZ) $*"; }
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=8 vdhwslin01)

say "mode=$MODE local=$(hostname)"
case "$MODE" in
survey)
"${SSH[@]}" 'bash -s' <<'REMOTE'
sec() { echo; echo "=== $* ==="; }
sec identity;   id; hostname; uptime; id -nG
sec tpm;        ls -l /sys/class/tpm/ 2>&1
                for f in tpm_version_major device/description device/hid; do
                  printf '%s: ' "$f"; cat "/sys/class/tpm/tpm0/$f" 2>&1; done
                ls -l /dev/tpm0 /dev/tpmrm0 2>&1
                printf 'pcr-sha256/7: '; cat /sys/class/tpm/tpm0/pcr-sha256/7 2>&1
                pacman -Q tpm2-tss tpm2-tools 2>&1
sec secureboot; command -v mokutil >/dev/null && mokutil --sb-state 2>&1 || echo "mokutil: absent"
                for v in SecureBoot SetupMode; do
                  f=$(ls /sys/firmware/efi/efivars/$v-8be4df61-* 2>/dev/null | head -1)
                  [ -n "$f" ] && printf '%s byte: %s\n' "$v" "$(od -An -tu1 -j4 -N1 "$f" | tr -d ' ')" || echo "$v: no efivar"
                done
                bootctl status 2>&1 | sed -n '1,25p'
sec luks;       lsblk -o NAME,TYPE,FSTYPE,FSVER,SIZE,MOUNTPOINTS 2>&1
                printf 'crypttab: '; ls -l /etc/crypttab 2>&1; grep -v '^#' /etc/crypttab 2>&1 | sed '/^$/d'
                echo "cmdline: $(sed -E 's/(password|passphrase|key)=[^ ]*/\1=<redacted>/g' /proc/cmdline)"
                for d in $(lsblk -nrpo NAME,FSTYPE | awk '$2=="crypto_LUKS"{print $1}'); do
                  ls -l "$d"
                  if [ -r "$d" ]; then cryptsetup luksDump "$d" 2>&1 | grep -E '^(Version|Keyslots|Tokens)|^  [0-9]+: |type:' | grep -v -i -E 'salt|digest'
                  else echo "$d: header not readable as agent (needs root)"; fi
                done
sec cryptenroll; command -v systemd-cryptenroll && systemctl --version | head -1
                ls /usr/lib/cryptsetup/ 2>&1 | grep -i token
sec initramfs;  command -v mkinitcpio dracut 2>&1
                grep -E '^\s*HOOKS' /etc/mkinitcpio.conf 2>&1
                ls -l /etc/mkinitcpio.conf.d/ 2>&1; grep -H -E 'HOOKS|MODULES|BINARIES|FILES' /etc/mkinitcpio.conf.d/*.conf 2>&1
                ls -l /etc/initcpio/hooks /etc/initcpio/install 2>&1
                grep -H -v '^#' /etc/mkinitcpio.d/*.preset 2>&1 | sed '/:$/d'
                pacman -Q mkinitcpio dropbear mkinitcpio-dropbear mkinitcpio-netconf mkinitcpio-utils mkinitcpio-systemd-tool clevis 2>&1
sec bootloader; command -v limine bootctl grub-install efibootmgr 2>&1
                efibootmgr 2>&1 | sed -n '1,12p'
                ls -l /boot /boot/EFI /boot/EFI/Linux /boot/EFI/limine 2>&1
                ls -l /etc/default/limine 2>&1 && grep -v '^#' /etc/default/limine 2>&1 | sed '/^$/d' | grep -v -i -E 'pass|key'
                pacman -Q limine limine-mkinitcpio-hook limine-snapper-sync systemd-ukify 2>&1
sec poweroff-readiness; loginctl list-sessions --no-legend 2>&1
                busctl call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager CanPowerOff 2>&1
                systemd-inhibit --list --no-legend 2>&1
REMOTE
say "survey exit=$?"
;;
poweroff)
  sess=$("${SSH[@]}" 'loginctl list-sessions --no-legend; echo ---; systemd-inhibit --list --no-legend --mode=block' 2>&1)
  echo "$sess"
  # refuse on any sheijden session that is not seat0/tty1 (the autologin) and on any block inhibitor (AGR-114)
  other=$(echo "$sess" | sed '/^---$/q' | awk '$3=="sheijden" && !/manager/ && !(/seat0/ && /tty1/)')
  inhib=$(echo "$sess" | sed '1,/^---$/d' | sed '/^$/d')
  if [ -n "$other" ] || [ -n "$inhib" ]; then say "REFUSE: owner session or block inhibitor present; leaving it on"; exit 3; fi
  say "poweroff as agent"; "${SSH[@]}" 'systemctl poweroff' ; say "ssh rc=$? (255 expected on disconnect)"
  for i in $(seq 1 24); do nc -z -G 2 "$BOX" 22 >/dev/null 2>&1 || { say "tcp 22 closed after $((i*5))s"; exit 0; }; sleep 5; done
  say "tcp 22 still open after 120s"; exit 4
;;
*) echo "usage: $0 survey|poweroff [outdir]"; exit 2;;
esac
