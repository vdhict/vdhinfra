#!/bin/bash
# Container 2 (no credentials, no network rule of its own beyond the pod's):
# tar the restored allowlist exactly as hack/ha-twin/seed-export.sh does, then
# sanitize.py (fail closed). Prints counts only.
set -eu
cd /work/restore
L=""
for f in automations.yaml configuration.yaml scenes.yaml scripts.yaml secrets.yaml; do [ -f "$f" ] && L="$L $f"; done
for d in packages blueprints themes www custom_components; do [ -d "$d" ] && L="$L $d"; done
[ -d .storage ] && for f in .storage/*; do [ -f "$f" ] && L="$L $f"; done
tar cf /work/raw.tar --exclude='*.bak*' --exclude='__pycache__' $L
python3 -B /scripts/sanitize.py /work/raw.tar /work/seed.tar
rm -rf /work/restore /work/raw.tar
echo "seed: $(wc -c < /work/seed.tar) bytes"
