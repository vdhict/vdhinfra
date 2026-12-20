#!/bin/bash
# Init 3 (no key, no kube access needed; the PVC is the only thing it holds): extract the seed into /config.
# Never fails the pod: the result goes to /work/status so that start.sh ALWAYS scales the twin back up.
cd /work || exit 0
if tar tf seed.tar >/dev/null 2>&1 && tar xf seed.tar -C /config; then
  echo ok > status; echo "seed loaded: $(ls /config/.storage | wc -l) storage files"
else
  echo failed > status; echo "seed load FAILED"
fi
chmod 644 status
exit 0
