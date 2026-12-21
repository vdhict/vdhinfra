#!/bin/bash
# Init 3 (no key, no kube access needed; the PVC is the only thing it holds): extract the seed into /config.
# Never fails the pod: the result goes to /work/status so that start.sh ALWAYS scales the twin back up.
# The seed is first unpacked in a staging directory (emptyDir) and only copied into /config when the whole tar came
# out; a tar that fails halfway never leaves /config half old, half new.
cd /work || exit 0
rm -rf /work/stage; mkdir -p /work/stage
if tar tf seed.tar >/dev/null 2>&1 && tar xf seed.tar -C /work/stage && cp -r -f /work/stage/. /config/; then
  echo ok > status; echo "seed loaded: $(ls /config/.storage | wc -l) storage files"
else
  echo failed > status; echo "seed load FAILED"
fi
rm -rf /work/stage
chmod 644 status
exit 0
