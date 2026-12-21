#!/usr/bin/env bash
# chg-2026-10-21-001 / chg-2026-10-21-002 - DSM Web API helper for VDHNAS01 as atlas-ops.
# Secrets (password, OTP, sid) never go to argv or stdout: they reach curl via a config on stdin (-K -).
# The sid lives in a 0600 file under $DSM_STATE_DIR (default: ~/.cache/vdhnas01-dsm), never in the repo.
# chg-2026-12-03-004 (PQC): goes through envoy (nas.bluejungle.net, 443, X25519MLKEM768) instead of DSM :5001 direct;
# TLS is verified against the *.bluejungle.net wildcard served by envoy. DSM 5001 is closed to everyone but the nodes.
#
# usage:
#   dsm.sh login                       # SYNO.API.Auth v6 login with OTP; prints success/error code only
#   dsm.sh logout
#   dsm.sh call <api> <version> <method> [key=value ...]   # prints the JSON reply
#   dsm.sh certimport <dir> <desc> <as_default> [id]   # tsk-2026-11-22-107: key.pem leaf.pem chain.pem
#   dsm.sh download <out-file> <api> <version> <method> [key=value ...]  # binary reply to file (0600)
set -euo pipefail
umask 077

NAS_HOST="nas.bluejungle.net"
BASE="https://${NAS_HOST}/webapi/entry.cgi"
STATE_DIR="${DSM_STATE_DIR:-$HOME/.cache/vdhnas01-dsm}"
SID_FILE="${STATE_DIR}/sid"
# Password override (rotation 2026-12-20, tsk-2026-11-22-107, tsk-2026-12-20-124): the 1Password item vdhnas01-atlas-ops
# still holds the OLD password (the Connect token is read-only). While this 0600 file exists its content replaces the
# item's password; user name and OTP stay from 1Password. One fixed path, NOT under STATE_DIR: every job has its own
# DSM_STATE_DIR. Once the item is updated: delete the file, login falls back to 1Password by itself.
PW_FILE="${DSM_PW_FILE:-$HOME/.cache/vdhnas01-dsm/atlas-ops.pw}"
# Credentials come from 1Password home-infra through the cluster's Connect server (token in
# security/onepassword-connect-secret, reached with a short-lived port-forward), not from the mypka-agents
# service account (Larry 02-11: mypka-agents is to be revoked).
# wq-284 plan B (chg-2026-12-03-004): Connect is HTTPS-only (Service 443 -> pod 8443). The port-forward goes to 443;
# TLS trusts ONLY the cluster's Connect CA (pinned public cert, ConfigMap security/onepassword-connect-ca-public;
# the CA Secret is never read) and the
# certificate is checked against the Connect name (curl --resolve; Python SNI + hostname check). No verify skip.
CONNECT_PORT="${DSM_CONNECT_PORT:-18081}"
CONNECT_NAME=onepassword-connect.security.svc.cluster.local
CONNECT_CA="${STATE_DIR}/connect-ca.crt"
mkdir -p "$STATE_DIR"
chmod 700 "$STATE_DIR"

esc() { # escape for a double-quoted curl config value
  local s=$1; s=${s//\\/\\\\}; s=${s//\"/\\\"}; printf '%s' "$s"
}

curl_base() {
  curl -sS --max-time "${DSM_TIMEOUT:-60}" "$@"
}

need_sid() { [[ -s "$SID_FILE" ]] || { echo '{"success":false,"error":"no session"}'; exit 2; }; }

connect_creds() { # prints username, password, current TOTP on three lines (captured, never shown)
  local pf rc=0
  kubectl -n security get configmap onepassword-connect-ca-public -o 'jsonpath={.data.ca\.crt}' > "$CONNECT_CA" || return 1
  [ "$(grep -c 'BEGIN CERTIFICATE' "$CONNECT_CA")" = 1 ] || return 1
  kubectl -n security port-forward --address 127.0.0.1 svc/onepassword-connect "${CONNECT_PORT}:443" >/dev/null 2>&1 & pf=$!
  for _ in $(seq 1 15); do
    curl -s -o /dev/null --max-time 2 --noproxy '*' --cacert "$CONNECT_CA" --resolve "${CONNECT_NAME}:${CONNECT_PORT}:127.0.0.1" \
      "https://${CONNECT_NAME}:${CONNECT_PORT}/health" && break; sleep 1
  done
  OPC_TOKEN=$(kubectl -n security get secret onepassword-connect-secret -o jsonpath='{.data.token}' | base64 -d) \
  OPC_CA="$CONNECT_CA" OPC_NAME="$CONNECT_NAME" OPC_PORT="$CONNECT_PORT" python3 -I -c '
import http.client,json,os,socket,ssl,urllib.request,urllib.parse
N=os.environ["OPC_NAME"]; P=int(os.environ["OPC_PORT"])
class C(http.client.HTTPSConnection):  # TCP to the local port-forward; TLS SNI + hostname check on the Connect name
    def connect(self): self.sock=self._context.wrap_socket(socket.create_connection(("127.0.0.1",P),self.timeout),server_hostname=N)
class S(urllib.request.HTTPSHandler):
    def https_open(self,req): return self.do_open(C,req,context=self._context)
O=urllib.request.build_opener(urllib.request.ProxyHandler({}),S(context=ssl.create_default_context(cafile=os.environ["OPC_CA"])))
B="https://%s:%d/v1"%(N,P); H={"Authorization":"Bearer "+os.environ["OPC_TOKEN"]}
g=lambda p: json.load(O.open(urllib.request.Request(B+p,headers=H),timeout=15))
v=[x for x in g("/vaults") if x["name"]=="home-infra"][0]["id"]
i=g(f"/vaults/{v}/items?filter="+urllib.parse.quote("title eq \"vdhnas01-atlas-ops\""))[0]["id"]
f=g(f"/vaults/{v}/items/{i}")["fields"]
pick=lambda c: next(x for x in f if c(x))
print(pick(lambda x: x.get("purpose")=="USERNAME")["value"])
print(pick(lambda x: x.get("purpose")=="PASSWORD")["value"])
print(pick(lambda x: x.get("type")=="OTP")["totp"])' || rc=$?
  kill "$pf" 2>/dev/null
  return $rc
}

cmd=${1:?usage}; shift || true
case "$cmd" in
  login)
    creds=$(connect_creds) || { echo '{"login":"failed","error":"1password connect"}'; exit 1; }
    { IFS= read -r user; IFS= read -r pass; IFS= read -r otp; } <<<"$creds"
    unset creds
    if [[ -s "$PW_FILE" ]]; then IFS= read -r pass < "$PW_FILE" || true; fi
    reply=$( {
      printf 'data-urlencode = "api=SYNO.API.Auth"\n'
      printf 'data-urlencode = "version=6"\n'
      printf 'data-urlencode = "method=login"\n'
      printf 'data-urlencode = "session=AtlasOps"\n'
      printf 'data-urlencode = "format=sid"\n'
      printf 'data-urlencode = "account=%s"\n' "$(esc "$user")"
      printf 'data-urlencode = "passwd=%s"\n' "$(esc "$pass")"
      printf 'data-urlencode = "otp_code=%s"\n' "$(esc "$otp")"
    } | curl_base -K - "$BASE" )
    unset pass otp
    if [[ $(jq -r '.success' <<<"$reply") == "true" ]]; then
      jq -r '.data.sid' <<<"$reply" > "$SID_FILE"
      chmod 600 "$SID_FILE"
      echo '{"login":"success"}'
    else
      jq -c '{login:"failed", code:.error.code, types:(.error.errors.types // null)}' <<<"$reply"
      exit 1
    fi
    ;;
  logout)
    need_sid
    sid=$(cat "$SID_FILE")
    reply=$(printf 'data-urlencode = "_sid=%s"\n' "$(esc "$sid")" \
      | curl_base -K - --data-urlencode api=SYNO.API.Auth --data-urlencode version=6 \
          --data-urlencode method=logout --data-urlencode session=AtlasOps "$BASE")
    : > "$SID_FILE"
    jq -c '{logout:.success, code:(.error.code // null)}' <<<"$reply"
    ;;
  certimport)
    # tsk-2026-11-22-107: import (or replace, with an id) a certificate: certimport <dir with key.pem leaf.pem chain.pem> <desc> <as_default true|false> [id]
    # DSM restarts its web server after a replace, so an empty reply is possible; read back with `call SYNO.Core.Certificate.CRT 1 list`.
    need_sid
    d=${1:?dir}; desc=${2:?desc}; asdef=${3:-false}; cid=${4:-}
    sid=$(cat "$SID_FILE")
    reply=$( {
      printf 'url = "%s?api=SYNO.Core.Certificate&method=import&version=1&_sid=%s"\n' "$BASE" "$(esc "$sid")"
      printf 'form-string = "id=%s"\nform-string = "desc=%s"\nform-string = "as_default=%s"\n' "$cid" "$desc" "$asdef"
      printf 'form = "key=@%s/key.pem;filename=key.pem"\nform = "cert=@%s/leaf.pem;filename=cert.pem"\nform = "inter_cert=@%s/chain.pem;filename=chain.pem"\n' "$d" "$d" "$d"
    } | curl_base -K - ) || true
    jq -c '{success, data, error}' <<<"$reply" 2>/dev/null || echo '{"success":false,"error":"no json (reply dropped)"}'
    ;;
  call|download)
    need_sid
    out=""
    if [[ $cmd == download ]]; then out=${1:?out-file}; shift; fi
    api=${1:?api}; ver=${2:?version}; meth=${3:?method}; shift 3
    args=(--data-urlencode "api=$api" --data-urlencode "version=$ver" --data-urlencode "method=$meth")
    for kv in "$@"; do args+=(--data-urlencode "$kv"); done
    sid=$(cat "$SID_FILE")
    if [[ -n $out ]]; then
      printf 'data-urlencode = "_sid=%s"\n' "$(esc "$sid")" \
        | curl_base -K - "${args[@]}" -o "$out" -w '{"http":%{http_code},"bytes":%{size_download},"type":"%{content_type}"}\n' "$BASE"
      chmod 600 "$out"
    else
      printf 'data-urlencode = "_sid=%s"\n' "$(esc "$sid")" | curl_base -K - "${args[@]}" "$BASE"
      echo
    fi
    ;;
  *) echo "unknown command" >&2; exit 64 ;;
esac
