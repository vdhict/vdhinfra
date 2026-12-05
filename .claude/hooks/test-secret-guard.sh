#!/bin/bash
# Behaviour test for secret-guard.py (wq-265). Every "secret" here is a FAKE built at run time from a fixed
# alphabet, so no literal key shape sits in this file (gitleaks stays quiet without an allowlist entry).
H="$(cd "$(dirname "$0")" && pwd)/secret-guard.py"
export SECRET_GUARD_LOG="$(mktemp -d)/hits.jsonl"
fout=0
fake() { python3 -c 'import sys,string;a=string.ascii_letters+string.digits;n=int(sys.argv[1]);print("FAKE"+"".join(a[(i*7+3)%62] for i in range(n)))' "$1"; }

pre() {
  naam="$1"; verwacht="$2"; cmd="$3"
  uit=$(printf '%s' "$cmd" | python3 -c 'import json,sys;print(json.dumps({"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":sys.stdin.read()}}))' | python3 -I "$H")
  got=$([ -z "$uit" ] && echo door || printf '%s' "$uit" | python3 -c 'import sys,json;print(json.load(sys.stdin)["hookSpecificOutput"]["permissionDecision"])')
  if [ "$got" = "$verwacht" ]; then printf 'OK    pre  %-46s %s\n' "$naam" "$got"
  else printf 'FOUT  pre  %-46s kreeg %s, verwacht %s\n' "$naam" "$got" "$verwacht"; fout=1; fi
}
post() {
  naam="$1"; verwacht="$2"; out="$3"
  uit=$(printf '%s' "$out" | python3 -c 'import json,sys;print(json.dumps({"hook_event_name":"PostToolUse","tool_name":"Bash","tool_input":{"command":"x"},"tool_response":{"stdout":sys.stdin.read(),"stderr":"","interrupted":False}}))' | python3 -I "$H")
  got=$([ -z "$uit" ] && echo stil || printf '%s' "$uit" | python3 -c 'import sys,json;d=json.load(sys.stdin);print("melding" if d.get("decision")=="block" and d["hookSpecificOutput"]["additionalContext"] else "kapot")')
  if [ "$got" = "$verwacht" ]; then printf 'OK    post %-46s %s\n' "$naam" "$got"
  else printf 'FOUT  post %-46s kreeg %s, verwacht %s\n' "$naam" "$got" "$verwacht"; fout=1; fi
  # the feedback and the log must never carry the value itself
  if [ -n "$uit" ] && [ -n "$4" ] && printf '%s' "$uit" | grep -qF -- "$4"; then
    printf 'FOUT  post %-46s waarde staat in de feedback\n' "$naam"; fout=1; fi
}

F40=$(fake 40); F64=$(fake 64)

# ---- PreToolUse: the two incident shapes (redacted)
pre "inc-12-02-002 env grep"                deny 'env | grep -i cloud'
pre "inc-12-02-002 env grep in pod"         deny 'kubectl -n demo exec deploy/app -- env | grep -i cloud'
pre "inc-12-03-001 unifi settings read"     deny 'curl -sk -H "X-API-KEY: $UNIFI_API_KEY" https://172.16.2.1/proxy/network/api/s/default/rest/setting | python3 -m json.tool'
pre "inc-12-03-001 jq select whole object"  deny "curl -sk -H \"X-API-KEY: \$K\" https://172.16.2.1/proxy/network/api/s/default/rest/setting | jq '.data[] | select(.key==\"mgmt\")'"
pre "unifi settings projection mag"         door "curl -sk -H \"X-API-KEY: \$K\" https://172.16.2.1/proxy/network/api/s/default/rest/setting | jq '.data[] | {key, advanced_feature_enabled}'"
pre "unifi stat/device projection mag"      door "curl -sk https://172.16.2.1/proxy/network/api/s/default/stat/device | jq -r '.data[] | .name'"
pre "unifi wlanconf naar bestand"           deny 'curl -sk https://172.16.2.1/proxy/network/api/s/default/rest/wlanconf > ops/evidence/x.json'
pre "unifi x_ veld via jq"                  deny "curl -sk https://u/api/s/default/rest/setting | jq '.data[].x_mgmt_key'"

# ---- PreToolUse: dumps
pre "kale env"                              deny 'env'
pre "env -0"                                deny 'env -0'
pre "printenv"                              deny 'printenv'
pre "kale set"                              deny 'set'
pre "export -p"                             deny 'export -p'
pre "declare -x"                            deny 'declare -x'
pre "env in subshell"                       deny 'echo "$(date)"; ( env )'
pre "env in command substitution"           deny 'echo $(env)'
pre "printenv secret var"                   deny 'printenv GITHUB_TOKEN'
pre "echo secret var"                       deny 'echo "$CLOUD_API_KEY"'
pre "printf secret var"                     deny 'printf "%s\n" "${FORGE_TOKEN}"'
pre "kubectl exec printenv secret"          deny 'kubectl exec -n x p -- printenv DB_PASSWORD'
pre "kubectl exec sh -c env"                deny "kubectl exec -n x p -- sh -c 'env | sort'"
pre "kubectl exec proc environ"             deny 'kubectl exec -n x p -- cat /proc/1/environ'
pre "ssh remote env"                        deny 'ssh -p 22 host env'
pre "bash -c env"                           deny "bash -lc 'env'"

# ---- PreToolUse: kubectl / talos
pre "get secret -o yaml"                    deny 'kubectl get secret -n x foo -o yaml'
pre "get secrets -ojson"                    deny 'kubectl -n x get secrets -ojson'
pre "get secret/foo -o=yaml"                deny 'kubectl get secret/foo -o=yaml'
pre "get secret jsonpath .data.key"         deny "kubectl get secret foo -o jsonpath='{.data.password}'"
pre "get secret jsonpath .data | base64"    deny "kubectl get secret foo -o jsonpath='{.data.password}' | base64 -d"
pre "get secret go-template index .data"    deny "kubectl get secret foo -o go-template='{{index .data \"k\"}}'"
pre "get secret,cm -o yaml"                 deny 'kubectl get cm,secret -o yaml'
pre "create secret dry-run -o yaml"         deny 'kubectl create secret generic x --from-literal=a=b --dry-run=client -o yaml'
pre "config view --raw"                     deny 'kubectl config view --raw'
pre "talos machineconfig yaml"              deny 'talosctl -n 172.16.2.81 get mc -o yaml'
pre "talos read config"                     deny 'talosctl -n 172.16.2.81 read /system/state/config.yaml'
pre "get secret hash mag"                   door "kubectl get secret foo -o jsonpath='{.data.password}' | base64 -d | shasum -a 256 | cut -c1-8"
pre "get secret data keys mag"              door "kubectl get secret foo -o jsonpath='{.data}' | jq 'keys'"
pre "get secret json keys mag"              door "kubectl get secret foo -o json | jq -r '.data | keys[]'"
pre "get secret metadata jsonpath mag"      door "kubectl get secret foo -o jsonpath='{.metadata.creationTimestamp}'"
pre "get secret tabel mag"                  door 'kubectl get secret -n x'
pre "describe secret mag"                   door 'kubectl describe secret -n x foo'
pre "get externalsecret yaml mag"           door 'kubectl get externalsecret -n x foo -o yaml'
pre "get pod yaml mag"                      door 'kubectl get pod -n x foo -o yaml'
pre "talos get mc tabel mag"                door 'talosctl -n 172.16.2.81 get machineconfig'

# ---- PreToolUse: files, decrypt, vaults
pre "cat age.key"                           deny 'cat ~/Code/homelab-migration/config/age.key'
pre "head config token"                     deny 'head -c 20 ~/.config/forge/token'
pre "cat luks passphrase"                   deny 'cat /tmp/luks-passphrase.txt'
pre "grep in .env"                          deny 'grep API .env'
pre "input redirect age.key"                deny 'cat < ~/.config/sops/age/keys.txt'
pre "sops -d stdout"                        deny 'sops -d kubernetes/main/cluster/cluster-secrets.sops.yaml'
pre "sops decrypt naar repo-bestand"        deny 'sops --decrypt x.sops.yaml > plain.yaml'
pre "sops decrypt naar /tmp mag"            door 'sops -d --extract '"'"'["data"]["key"]'"'"' x.sops.yaml | base64 -d > /tmp/k'
pre "secret into key-file proc subst mag"   door 'cryptsetup open --test-passphrase --key-file=<(printf %s "$PASS") /dev/sda'
pre "read key from file into var mag"       door 'read -r KEY < /tmp/drill.key'
pre "op read stdout"                        deny 'op read op://vault/item/password'
pre "op item get --reveal"                  deny 'op item get foo --reveal --fields password'
pre "keychain -w"                           deny 'security find-generic-password -s foo -w'
pre "gh auth token"                         deny 'gh auth token'
pre "curl -v met auth header"               deny 'curl -v -H "Authorization: Bearer $T" https://x/api'
pre "age.key hash mag"                      door 'shasum -a 256 ~/Code/homelab-migration/config/age.key | cut -c1-8'
pre "cat token hash mag"                    door 'cat ~/.config/forge/token | shasum -a 256 | cut -c1-8'
pre "sops -d into kubectl apply mag"        door 'sops -d x.sops.yaml | kubectl apply -f -'
pre "sops -d yq keys mag"                   door "sops -d x.sops.yaml | yq 'keys'"
pre "sops exec-env mag"                     door "sops exec-env x.sops.yaml 'make deploy'"
pre "op read gecaptured mag"                door 'T=$(op read op://vault/item/token); curl -sf -H "Authorization: Bearer $T" https://x/api -o /dev/null'
pre "export captured mag"                   door 'export T="$(op read op://v/i/token)"'
pre "op read hash mag"                      door 'op read op://vault/item/token | shasum -a 256 | cut -c1-8'
pre "printf var into hash mag"              door 'printf %s "$FORGE_TOKEN" | shasum -a 256 | cut -c1-8'
pre "lengte van secret var mag"             door 'echo ${#FORGE_TOKEN}'
pre "token into login mag"                  door 'printf %s "$GH_TOKEN" | gh auth login --with-token'
pre "cat sops file (encrypted) mag"         door 'cat kubernetes/main/cluster/cluster-secrets.sops.yaml'
pre "cat app secrets.yaml (ExternalSecret)" door 'cat kubernetes/main/apps/x/y/app/secrets.yaml'
pre "test -s key mag"                       door 'test -s ~/.config/forge/token && echo yes'
pre "curl zonder -v mag"                    door 'curl -sf -H "Authorization: Bearer $T" https://x/api -o /dev/null -w "%{http_code}"'
pre "age-keygen -y mag"                     door 'age-keygen -y ~/Code/homelab-migration/config/age.key'

# ---- PreToolUse: normal work must pass
pre "env names only mag"                    door 'env | cut -d= -f1 | sort'
pre "env grep -c mag"                       door 'env | grep -c CLOUD'
pre "env hashed mag"                        door 'env | shasum -a 256'
pre "env voor commando mag"                 door 'env FOO=1 python3 x.py'
pre "/usr/bin/env python mag"               door '/usr/bin/env python3 -V'
pre "set -euo pipefail mag"                 door 'set -euo pipefail; ls'
pre "printenv HOME mag"                     door 'printenv HOME'
pre "echo test counter \$pass mag"          door 'echo "RESULT: ${pass} passed, ${fail} failed"'
pre "echo PWD mag"                          door 'echo $PWD'
pre "mise env eval mag"                     door 'eval "$(mise env -s bash)"; kubectl get pods -n x'
pre "env in commit message is data"         door 'git commit -m "fix: do not run env | grep in briefs"'
pre "heredoc body is data"                  door "$(printf 'cat > /tmp/brief.md <<EOF\nnever run env or cat age.key\nEOF\nwc -l /tmp/brief.md')"
pre "flux get mag"                          door 'flux get hr -A | grep -v True'
pre "leeg event faalt open"                 door ''
pre "kapotte quote faalt open"              door 'echo "unterminated'

# ---- PostToolUse: the two incident shapes (fake values)
post "inc-12-02-002 env line"               melding "HOME=/root
CLOUD_API_KEY=$F40
PATH=/usr/bin" "$F40"
post "inc-12-03-001 setting json"           melding "{\"data\":[{\"key\":\"mgmt\",\"x_mgmt_key\":\"$(fake 28)\",\"x_ssh_enabled\":true}]}" "$(fake 28)"

# ---- PostToolUse: shapes
post "anthropic key"                        melding "key: sk-ant-""api03-$F64"
post "aws access key"                       melding "AKIA""FAKEFAKEFAKE0123"
post "github token"                         melding "ghp_""$(fake 36)"
post "pem private key"                      melding "-----BEGIN OPENSSH ""PRIVATE KEY-----
$F64
-----END OPENSSH PRIVATE KEY-----"
post "base64 pem private key"               melding "client-key-data: $(printf -- '-----BEGIN RSA PRIVATE KEY-----\n%s\n' "$F64" | base64 | tr -d '\n')"
post "jwt"                                  melding "eyJ""$(fake 20).eyJ$(fake 30).$(fake 30)"
post "age secret key"                       melding "AGE-SECRET-KEY-""1$(fake 54 | tr a-z A-Z)"
post "generic token= high entropy"          melding "forgejo token=$F40"
post "yaml password field"                  melding "  password: $(fake 10)"
post "url credentials"                      melding "postgres://app:$(fake 12)@db:5432/app"
post "bearer header in curl -v"             melding "> Authorization: Bearer $F40"
post "k8s secret yaml data"                 melding "data:
  CLOUD_API_KEY: $(printf %s "$F40" | base64)"

# ---- PostToolUse: must stay quiet
post "sha256 digest"                        stil "ghcr.io/x/y:1.2@sha256:$(printf %s "$F40" | shasum -a 256 | cut -d' ' -f1)"
post "sha8 fingerprints"                    stil "token sha8: ab12cd34 (match)"
post "age public key"                       stil "recipient: age1dfs2z6esr6rhm46pvh6l8xlualxsn756rkkt9432d5kk3k7s4pssmus4gk"
post "sops ciphertext"                      stil "password: ENC[AES256_GCM,data:$(fake 40),iv:abc,tag:def,type:str]"
post "flux placeholder"                     stil 'password: ${SECRET_DB_PASSWORD}'
post "kubectl get secret table"             stil "NAME   TYPE     DATA   AGE
foo    Opaque   3      12d"
post "redacted value"                       stil '"x_mgmt_key": "<redacted>"'
post "ssh public key"                       stil "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI$(fake 40) user@host"
post "pem template guard"                   stil '{{ if hasPrefix "-----BEGIN OPENSSH PRIVATE KEY-----" (trim .key) }}'
post "code: config api key assignment"      stil "config.SEARCH_API_KEY = request.app.state.config.SEARCH_API_KEY"
post "code: password from form"             stil '{"password": form_data.password}'
post "image ref with digest"             stil "docker://archlinux:base-20261101@sha256:$(printf x | shasum -a 256 | cut -c1-64)"
post "git log"                              stil "75db8b0a ops(forge): chg-2026-11-10-001 drop admin SSH key macbook"
post "low entropy token="                   stil "token=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"

# ---- log: hashed records only
if grep -qF -- "$F40" "$SECRET_GUARD_LOG"; then echo "FOUT  log bevat een waarde"; fout=1; else echo "OK    log bevat geen waarden ($(wc -l < "$SECRET_GUARD_LOG" | tr -d ' ') regels)"; fi
python3 -c 'import json,sys
for l in open(sys.argv[1]):
    d=json.loads(l); assert d["event"] in ("deny","output-hit"), d
    assert all(len(x)==8 for x in d.get("sha8",[])), d' "$SECRET_GUARD_LOG" && echo "OK    log is json met sha8" || { echo "FOUT  log formaat"; fout=1; }
exit $fout
