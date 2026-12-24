# Postgres in the CNPG image. The driver (sidecar image) asks for work through files: /work/cmd/N.sh -> N.out, N.rc.
export PATH=/usr/lib/postgresql/16/bin:$PATH HOME=/tmp
mkdir -p /work/cmd /work/spool /work/ack /work/rreq /work/rres
trap 'exit 0' TERM
while :; do
  for f in /work/cmd/*.sh; do
    [ -e "$f" ] || continue
    bash -euo pipefail "$f" > "${f%.sh}.out" 2>&1; rc=$?
    rm "$f"; echo $rc > "${f%.sh}.tmp"; mv "${f%.sh}.tmp" "${f%.sh}.rc"
  done
  sleep 1
done
