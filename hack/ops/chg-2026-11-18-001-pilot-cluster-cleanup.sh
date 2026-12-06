#!/usr/bin/env bash
# chg-2026-11-18-001 option B: cluster side of the pilot cleanup. Run by Atlas.
#   keywriter  — right after `pilot-app.mjs create` (any exit): remove the one-time SA/Role/RoleBinding/CNP.
#   key        — only after `pilot-app.mjs cleanup --expect <appId>` read back 404 (the key is then useless):
#                remove Secret atlas-devtenant-pilot-key and read back NotFound.
set -euo pipefail
NS=devtenant-build
case "${1:?keywriter|key}" in
  keywriter)
    kubectl delete -n "$NS" ciliumnetworkpolicy/atlas-devtenant-pilot-keywriter rolebinding/atlas-devtenant-pilot-keywriter \
      role/atlas-devtenant-pilot-keywriter serviceaccount/atlas-devtenant-pilot-keywriter --ignore-not-found
    left=$(kubectl get -n "$NS" cnp,rolebinding,role,sa -l vdhinfra.io/chg=chg-2026-11-18-001 -o name | grep -c keywriter || true)
    echo "RESULT {\"step\":\"keywriter-removed\",\"left\":$left}"; [ "$left" = 0 ] ;;
  key)
    kubectl delete -n "$NS" secret/atlas-devtenant-pilot-key --ignore-not-found
    if kubectl get -n "$NS" secret/atlas-devtenant-pilot-key -o name 2>/dev/null; then echo 'RESULT {"step":"key-removed","ok":false}'; exit 6; fi
    echo 'RESULT {"step":"key-removed","ok":true}' ;;
  *) echo "usage: $0 keywriter|key" >&2; exit 2 ;;
esac
