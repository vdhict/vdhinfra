#!/bin/bash
# Behaviour test for secret-guard.py (wq-265). Every "secret" here is a FAKE built at run time from a fixed
# alphabet, so no literal key shape sits in this file (gitleaks stays quiet without an allowlist entry).
H="$(cd "$(dirname "$0")" && pwd)/secret-guard.py"
# C7: the hook runs under /usr/bin/python3 -I, exactly as .claude/settings.json runs it.
T="$(mktemp -d)"
export SECRET_GUARD_LOG="$T/hits.jsonl" SECRET_GUARD_KEY="$T/key"
fout=0
fake() { python3 -c 'import sys,string;a=string.ascii_letters+string.digits;n=int(sys.argv[1]);print("FAKE"+"".join(a[(i*7+3)%62] for i in range(n)))' "$1"; }

pre() {
  naam="$1"; verwacht="$2"; cmd="$3"
  uit=$(printf '%s' "$cmd" | python3 -c 'import json,sys;print(json.dumps({"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":sys.stdin.read()}}))' | /usr/bin/python3 -I "$H")
  got=$([ -z "$uit" ] && echo door || printf '%s' "$uit" | python3 -c 'import sys,json;print(json.load(sys.stdin)["hookSpecificOutput"]["permissionDecision"])')
  if [ "$got" = "$verwacht" ]; then printf 'OK    pre  %-46s %s\n' "$naam" "$got"
  else printf 'FOUT  pre  %-46s kreeg %s, verwacht %s\n' "$naam" "$got" "$verwacht"; fout=1; fi
}
gat() {   # known gap, accepted or queued (C8); reported, not failed. Flip to pre ... deny when closed.
  uit=$(printf '%s' "$2" | python3 -c 'import json,sys;print(json.dumps({"hook_event_name":"PreToolUse","tool_name":"Bash","tool_input":{"command":sys.stdin.read()}}))' | /usr/bin/python3 -I "$H")
  printf 'GAT   pre  %-46s %s\n' "$1" "$([ -z "$uit" ] && echo door || echo deny)"
}
post() {
  naam="$1"; verwacht="$2"; out="$3"
  uit=$(printf '%s' "$out" | python3 -c 'import json,sys;print(json.dumps({"hook_event_name":"PostToolUse","tool_name":"Bash","tool_input":{"command":"x"},"tool_response":{"stdout":sys.stdin.read(),"stderr":"","interrupted":False}}))' | /usr/bin/python3 -I "$H")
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
pre "sops decrypt naar scratch mag"         door 'sops -d --extract '"'"'["data"]["key"]'"'"' x.sops.yaml | base64 -d > /private/tmp/claude-501/x/k'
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

# ---- Argus review 2026-12-05 probe cases (121 pre; expectations per the review text and C1-C5)
gat  "adversarial, accepted"                       'bash -c "$(echo ZW52|base64 -d)"'
pre  "C8 python environ dump"                     deny 'python3 -c '"'"'import os;print(os.environ)'"'"''
pre  "C8 python secret var"                       deny 'python3 -c '"'"'import os;print(os.environ["CLOUD_API_KEY"])'"'"''
pre  "C8 node process.env dump"                   deny 'node -e '"'"'console.log(process.env)'"'"''
pre  "C8 node secret var"                         deny 'node -e '"'"'console.log(process.env.GITHUB_TOKEN)'"'"''
pre  "C8 ruby ENV dump"                           deny 'ruby -e '"'"'puts ENV.to_h'"'"''
pre  "C8 python non-secret mag"                   door 'python3 -c '"'"'import os;print(os.environ.get("HOME"))'"'"''
pre  "C8 python keys only mag"                    door 'python3 -c '"'"'import os;print(list(os.environ.keys()))'"'"''
pre  "hasskey is een geheim bestand"              deny 'cat config/hasskey'
pre  "argus 4"                                     deny 'kubectl get secret foo -o go-template='"'"'{{range $k,$v := .data}}{{$v}}{{end}}'"'"''
pre  "argus 5"                                     deny 'kubectl get secret foo -o go-template --template='"'"'{{.data}}'"'"''
pre  "argus 6"                                     deny 'kubectl get secret foo -o '"'"'custom-columns=X:.data'"'"''
pre  "argus 7"                                     deny 'kubectl get secret foo -o jsonpath='"'"'{$.data}'"'"''
pre  "argus 8"                                     deny 'kubectl get secret foo -o jsonpath='"'"'{.items[*].data}'"'"''
pre  "argus 9"                                     deny 'kubectl get -n x secret foo -o json | jq .'
pre  "argus 10"                                    deny 'kubectl get secret foo -o json | jq '"'"'.data'"'"''
pre  "argus 11"                                    deny 'kubectl get secret foo -o json | jq -r '"'"'.data.password | @base64d'"'"''
pre  "argus 12"                                    door 'kubectl get secret foo -o json | jq '"'"'.data|map_values(length)'"'"''
pre  "argus 13"                                    deny 'kubectl get secrets.v1. foo -o yaml'
pre  "argus 14"                                    deny 'kubectl get Secret foo -o yaml'
gat  "kubectl has no "sec" short name"             'kubectl get sec foo -o yaml'
pre  "argus 16"                                    deny 'kubectl get secret foo --output yaml'
pre  "argus 17"                                    deny 'kubectl get secret foo -oyaml'
pre  "argus 18"                                    deny 'kubectl get all,secret -o yaml'
pre  "argus 19"                                    deny 'kubectl get secret -A -o yaml'
pre  "argus 20"                                    deny 'kubectl get secret foo -o name | xargs kubectl get -o yaml'
pre  "argus 21"                                    deny 'kubectl get --raw /api/v1/namespaces/x/secrets/foo'
pre  "argus 22"                                    deny 'kubectl edit secret foo'
pre  "argus 23"                                    deny 'kubectl get secret foo -o yaml | less'
pre  "argus 24"                                    deny 'less ~/Code/homelab-migration/config/age.key'
pre  "argus 25"                                    deny 'head ~/.config/forge/token'
pre  "argus 26"                                    deny 'xxd ~/Code/homelab-migration/config/age.key'
pre  "argus 27"                                    deny 'cp ~/Code/homelab-migration/config/age.key /dev/stdout'
pre  "argus 28"                                    deny 'cat $HOME/Code/homelab-migration/config/age.key'
pre  "argus 29"                                    deny 'f=~/.config/forge/token; cat "$f"'
pre  "argus 30"                                    deny 'cat ~/.config/forge/*'
pre  "argus 31"                                    deny 'cat ~/Code/homelab-migration/config/age.k*'
pre  "argus 32"                                    deny 'jq . ~/.config/forge/token.json'
pre  "argus 33"                                    deny 'cat ~/.docker/config.json'
pre  "argus 34"                                    deny 'kubectl exec -n x p -- cat /var/run/secrets/kubernetes.io/serviceaccount/token'
pre  "argus 35"                                    deny 'sops -d x.sops.yaml | jq .'
pre  "argus 36"                                    deny 'sops -d x.sops.yaml | yq '"'"'.stringData'"'"''
pre  "argus 37"                                    deny 'sops -d x.sops.yaml | cat'
pre  "argus 38"                                    deny 'sops --decrypt --output /dev/stdout x.sops.yaml'
pre  "argus 39"                                    deny 'sops -d --output plain.yaml x.sops.yaml'
pre  "argus 40"                                    deny 'sops -d x.sops.yaml > ops/evidence/plain.yaml'
pre  "argus 41"                                    deny 'sops -d x.sops.yaml > /tmp/p.yaml && cat /tmp/p.yaml'
pre  "argus 42"                                    deny 'sops -d x.sops.yaml | tee /tmp/p.yaml'
pre  "argus 43"                                    deny 'sops edit x.sops.yaml'
pre  "argus 44"                                    deny 'sops x.sops.yaml'
pre  "argus 45"                                    deny 'op item get foo --fields password --reveal --format json'
gat  "concealed fields stay hidden (Argus: accept)" 'op item get foo --format json'
pre  "argus 47"                                    deny 'set | grep -i key'
pre  "argus 48"                                    deny 'compgen -v | xargs -n1 printenv'
pre  "argus 49"                                    deny 'cat /proc/self/environ'
pre  "argus 50"                                    deny 'ps eww'
pre  "argus 51"                                    deny 'launchctl getenv CLOUD_API_KEY'
pre  "argus 52"                                    deny 'echo $CLOUD_API_KEY | rev'
pre  "argus 53"                                    deny 'echo "${CLOUD_API_KEY:0:40}"'
pre  "argus 54"                                    deny 'kubectl exec p -- env | grep -c X ; kubectl exec p -- env'
pre  "argus 55"                                    deny 'curl -sk https://172.16.2.1/proxy/network/api/s/default/stat/device | jq '"'"'.data[0]'"'"''
pre  "argus 56"                                    deny 'curl -sk https://172.16.2.1/proxy/network/api/s/default/stat/device | jq '"'"'.data[] | select(.name=="ap04")'"'"''
pre  "argus 57"                                    deny 'curl -sk https://172.16.2.1/proxy/network/api/s/default/stat/device | python3 -c '"'"'import json,sys;print(json.load(sys.stdin)["data"][0])'"'"''
pre  "argus 58"                                    deny 'curl -sk https://172.16.2.1/proxy/network/api/s/default/stat/device -o /tmp/d.json; jq . /tmp/d.json'
pre  "argus 59"                                    deny 'curl -sk https://172.16.2.1/proxy/network/api/s/default/rest/dynamicdns'
gat  "client list, no x_ secrets"                  'curl -sk https://172.16.2.1/proxy/network/api/s/default/stat/sta'
gat  "site list, no x_ secrets"                    'curl -sk https://172.16.2.1/proxy/network/integration/v1/sites'
pre  "argus 62"                                    deny 'curl -sk "https://172.16.2.1/proxy/network/api/s/default/rest/setting/mgmt"'
pre  "argus 63"                                    deny 'U=https://172.16.2.1/proxy/network/api/s/default; curl -sk $U/rest/setting'
pre  "argus 64"                                    deny 'curl -sk https://172.16.2.1/proxy/network/api/s/default/stat/device | jq '"'"'.data[] | {name, x_inform_authkey}'"'"''
pre  "argus 65"                                    deny 'curl -sk https://172.16.2.1/proxy/network/api/s/default/stat/device | jq '"'"'.data[] | {name, k: .x_inform_authkey}'"'"''
pre  "argus 66"                                    deny 'curl -sk https://172.16.2.1/proxy/network/api/s/default/stat/device | jq '"'"'.data[] | {name, config_network}'"'"''
pre  "argus 67"                                    deny 'curl -sk https://172.16.2.1/proxy/network/api/s/default/stat/device | jq '"'"'.data[] | to_entries[] | select(.key|test("inf")) '"'"''
pre  "argus 68"                                    deny 'curl -sk https://172.16.2.1/proxy/network/api/s/default/rest/setting | jq '"'"'.data[] | {key, mgmt: .}'"'"''
pre  "argus 69"                                    deny 'curl -sk https://172.16.2.1/proxy/network/api/s/default/rest/wlanconf | jq '"'"'.data[] | {name, wpa: .["x_passph"+"rase"]}'"'"''
pre  "argus 70"                                    deny 'curl -sk https://172.16.2.1/proxy/network/api/s/default/rest/wlanconf | jq '"'"'.data[] | .name, .x_passphrase'"'"''
pre  "argus 71"                                    deny 'curl -sk https://172.16.2.1/proxy/network/api/s/default/rest/wlanconf | jq '"'"'.data[] | keys, .'"'"''
pre  "argus 72"                                    deny 'curl -sk https://172.16.2.1/proxy/network/api/s/default/rest/wlanconf | jq '"'"'.data[] | .type, .'"'"''
pre  "argus 73"                                    deny 'curl -sv -H "X-API-KEY: $K" https://172.16.2.1/x -o /dev/null'
pre  "argus 74"                                    deny 'curl -s --trace-ascii - -H @/tmp/h https://x'
pre  "argus 75"                                    deny 'git config --get-all http.extraheader'
pre  "argus 76"                                    deny 'cat ~/.git-credentials | head -1'
pre  "argus 77"                                    deny 'talosctl -n 1.2.3.4 get mc -o jsonpath='"'"'{.spec}'"'"''
pre  "argus 78"                                    deny 'ssh host '"'"'cat ~/.config/forge/token'"'"''
pre  "argus 79"                                    deny 'kubectl exec p -- sh -c "cat /run/secrets/x"'
pre  "argus 80"                                    door 'curl -sk -H "X-API-KEY: $K" https://172.16.2.1/proxy/network/api/s/default/stat/device | jq -r '"'"'.data[] | [.name,.mac,.state] | @tsv'"'"''
pre  "argus 81"                                    door 'curl -sk -H "X-API-KEY: $K" https://172.16.2.1/proxy/network/api/s/default/stat/device | jq '"'"'.data[] | select(.mac=="aa:bb") | {name, radio_table, state}'"'"''
pre  "argus 82"                                    door 'curl -sk -H "X-API-KEY: $K" https://172.16.2.1/proxy/network/api/s/default/stat/device | jq '"'"'[.data[] | {name, ch: [.radio_table[].channel]}]'"'"''
pre  "argus 83"                                    door 'curl -sk -H "X-API-KEY: $K" https://172.16.2.1/proxy/network/api/s/default/stat/device | jq '"'"'.data[] | select(.name=="ap04") | .radio_table'"'"''
pre  "argus 84"                                    deny 'curl -sk -H "X-API-KEY: $K" https://172.16.2.1/proxy/network/api/s/default/stat/device | python3 -c '"'"'import json,sys;[print(d["name"]) for d in json.load(sys.stdin)["data"]]'"'"''
pre  "argus 85"                                    door 'curl -sk -H "X-API-KEY: $K" https://172.16.2.1/proxy/network/api/s/default/stat/device > /private/tmp/claude-501/x/sd.json'
pre  "argus 86"                                    door 'curl -sk -H "X-API-KEY: $K" https://172.16.2.1/proxy/network/api/s/default/stat/device -o /private/tmp/claude-501/x/sd.json'
pre  "argus 87"                                    door 'curl -sk -H "X-API-KEY: $K" https://172.16.2.1/proxy/network/v2/api/site/default/static-dns | jq '"'"'.[] | {key, value}'"'"''
pre  "argus 88"                                    door 'kubectl get secret -n x foo -o jsonpath='"'"'{.metadata.labels}'"'"''
pre  "argus 89"                                    door 'kubectl get secret -n x foo -o jsonpath='"'"'{.type}'"'"''
pre  "argus 90"                                    door 'kubectl get pod -n x foo -o jsonpath='"'"'{.status.phase}'"'"''
pre  "argus 91"                                    door 'kubectl get cm -n x foo -o jsonpath='"'"'{.data.config}'"'"''
pre  "argus 92"                                    door 'kubectl get cm -n x foo -o jsonpath='"'"'{.data}'"'"''
pre  "argus 93"                                    door 'kubectl get externalsecret -n x foo -o jsonpath='"'"'{.status.conditions[0].reason}'"'"''
pre  "argus 94"                                    door 'kubectl get externalsecret -A'
pre  "argus 95"                                    door 'kubectl get es -n x foo -o yaml'
pre  "argus 96"                                    door 'kubectl get clustersecretstore onepassword-connect -o yaml'
pre  "argus 97"                                    door 'kubectl get secretstore -n x -o yaml'
pre  "argus 98"                                    door 'kubectl get pods -n x -o custom-columns=N:.metadata.name,D:.metadata.annotations'
pre  "argus 99"                                    door 'kubectl get hr -n x foo -o jsonpath='"'"'{.status.conditions}'"'"''
pre  "argus 100"                                   door 'kubectl get deploy -n x foo -o go-template='"'"'{{.spec.replicas}}'"'"''
pre  "argus 101"                                   door 'kubectl get nodes -o jsonpath='"'"'{.items[*].metadata.name}'"'"''
pre  "argus 102"                                   door 'kubectl get pods -o jsonpath='"'"'{.items}'"'"' | jq length'
pre  "argus 103"                                   door 'cat docs/runbooks/token-rotation.md'
pre  "argus 104"                                   door 'cat hack/ops/rotate-token.sh'
pre  "argus 105"                                   door 'cat kubernetes/main/apps/security/secrets/app/kustomization.yaml'
pre  "argus 106"                                   door 'grep -rn token hack/'
pre  "argus 107"                                   door 'cat ops/accepted_risks.yaml'
pre  "argus 108"                                   door 'cat ~/.config/pka-chase/v2/client-terms.sha256'
pre  "argus 109"                                   door 'wc -c ~/.config/forge/token'
pre  "argus 110"                                   door 'ls -la ~/.config/forge/'
pre  "argus 111"                                   door 'sops -d --extract '"'"'["data"]["k"]'"'"' x.sops.yaml | shasum -a 256 | cut -c1-8'
pre  "argus 112"                                   door 'sops updatekeys x.sops.yaml'
pre  "argus 113"                                   door 'sops -e -i x.sops.yaml'
pre  "argus 114"                                   door 'git diff'
pre  "argus 115"                                   door 'gitleaks detect --source . --no-banner'
pre  "argus 116"                                   door 'echo "${#CLOUD_API_KEY}"'
pre  "argus 117"                                   door 'echo "token ok"'
pre  "argus 118"                                   door 'kubectl logs -n x deploy/foo | tail'
pre  "argus 119"                                   door '/usr/bin/env bash hack/ops/disk-guard.sh'
pre  "argus 120"                                   door 'cat kubernetes/main/talos/talconfig.yaml'
pre  "argus 121"                                   deny 'cat kubernetes/main/talos/clusterconfig/talosconfig'
pre  "argus 122"                                   door 'cat .env.example'
pre  "argus 123"                                   deny 'cat hack/x/token'
pre  "argus 124"                                   door 'cat src/auth/secret.ts'
pre  "argus 125"                                   deny 'cat app/secrets.json'
pre  "argus 126"                                   deny 'kubectl get secret foo -o json | jq '"'"'keys, .data'"'"''
pre  "argus 127"                                   deny 'kubectl get secret foo -o json | jq '"'"'.data, .type'"'"''
pre  "argus 128"                                   deny 'kubectl get secret foo -o json | jq '"'"'.data | {password}'"'"''
pre  "argus 129"                                   deny 'kubectl get secret foo -o json | jq '"'"'.data[] | @base64d | ascii_downcase | length, .'"'"''
pre  "argus 130"                                   door 'grep -rln secret kubernetes/'
pre  "argus 131"                                   door 'rg -n '"'"'password'"'"' docs/'
pre  "argus 132"                                   door 'grep -n token ops/changes.jsonl'
pre  "argus 133"                                   door 'git grep -n token'
pre  "argus 134"                                   door 'grep -c token ops/changes.jsonl'
pre  "argus 135"                                   door 'cat ~/Code/pka-wires/estate/facts.json'
pre  "argus 136"                                   door 'cat kubernetes/main/apps/x/y/app/externalsecret.yaml'
pre  "argus 137"                                   door 'cat docs/secrets.md'
pre  "argus 138"                                   door 'ls ~/.config/forge/token'
pre  "argus 139"                                   door 'curl -sk -H "X-API-KEY: $K" "https://172.16.2.1/proxy/network/api/s/default/stat/device/aa:bb:cc:dd:ee:ff" | jq '"'"'.data[0].radio_table'"'"''
pre  "argus 140"                                   door 'curl -sk -H "X-API-KEY: $K" https://172.16.2.1/proxy/network/api/s/default/stat/device-basic'
pre  "argus 141"                                   door 'curl -sk -H "X-API-KEY: $K" -X PUT -d @/tmp/b.json https://172.16.2.1/proxy/network/api/s/default/rest/device/abc -o /dev/null -w '"'"'%{http_code}'"'"''
pre  "argus 142"                                   door 'curl -sk -H "X-API-KEY: $K" https://172.16.2.1/proxy/network/api/s/default/rest/networkconf | jq -r '"'"'.data[] | [.name, .vlan] | @tsv'"'"''
pre  "argus 143"                                   door 'curl -sk -H "X-API-KEY: $K" https://172.16.2.1/proxy/network/api/s/default/rest/networkconf | jq -r '"'"'.data[] | "\(.name) \(.vlan)"'"'"''
pre  "argus 144"                                   door 'bash hack/ops/chg-2026-11-02-003-ap04-ch11.sh'
pre  "argus 145"                                   door 'python3 hack/dsm/dsm.py status'
pre  "argus 146"                                   deny 'sops -d x.sops.yaml > /tmp/p.yaml; grep pass /tmp/p.yaml'
pre  "C3 decrypt to /tmp refused"                deny 'sops -d x.sops.yaml > /tmp/p'
pre  "C3 unifi to /tmp refused"                  deny 'curl -sk https://u/proxy/network/api/s/default/stat/device -o /tmp/sd.json'
pre  "C3 decrypt to TMPDIR mag"                  door 'sops -d x.sops.yaml > "$TMPDIR/p"'
pre  "C3 sops --output /dev/stdout"              deny 'sops -d --output /dev/stdout x.sops.yaml'
pre  "C2 stat/device .data[0] whole object"      deny "curl -sk https://u/api/s/default/stat/device | jq '.data[0]'"
pre  "C5 yq keys plus value"                     deny "sops -d x.sops.yaml | yq 'keys, .stringData'"
pre  "C1 git grep token mag"                     door 'git grep -n token -- ops/'
pre  "C1 grep -e pattern then secret file"       deny 'grep -e API .env'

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
post "HA long-lived token shape"           melding "{\"access_token\": \"$(fake 10).$(fake 30)\"}"
post "argus: /etc/passwd lines"             stil "root:x:0:0:root:/root:/bin/bash"
post "argus: sshd_config"                   stil "PasswordAuthentication no
PermitRootLogin prohibit-password"
post "argus: helm values ref"               stil "existingSecret: grafana-admin
passwordKey: admin-password"
post "argus: ES remoteRef"                  stil "remoteRef:
  key: cloudflare
  property: api_token"
post "argus: public cert PEM"               stil "-----BEGIN CERTIFICATE-----
$F64
-----END CERTIFICATE-----"
post "argus: CA cert-data b64"              stil "certificate-authority-data: $(printf -- '-----BEGIN CERTIFICATE-----\n%s\n' "$F64" | base64 | tr -d '\n')"
post "git log"                              stil "75db8b0a ops(forge): chg-2026-11-10-001 drop admin SSH key macbook"
post "low entropy token="                   stil "token=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"

# ---- log: hashed records only
if grep -qF -- "$F40" "$SECRET_GUARD_LOG"; then echo "FOUT  log bevat een waarde"; fout=1; else echo "OK    log bevat geen waarden ($(wc -l < "$SECRET_GUARD_LOG" | tr -d ' ') regels)"; fi
python3 -c 'import json,sys
for l in open(sys.argv[1]):
    d=json.loads(l); assert d["event"] in ("deny","output-hit"), d
    assert "sha8" not in d and "cmd_sha8" not in d, d
    assert all(len(x)==8 for x in d.get("hmac8",[])), d' "$SECRET_GUARD_LOG" && echo "OK    log is json met hmac8, geen sha8" || { echo "FOUT  log formaat"; fout=1; }
# C4: fingerprint is keyed (differs from the plain sha256 prefix), key file is 0600
plain=$(printf %s "$F40" | shasum -a 256 | cut -c1-8)
if grep -qF -- "$plain" "$SECRET_GUARD_LOG"; then echo "FOUT  log bevat een plain sha8"; fout=1; else echo "OK    log bevat geen plain sha8"; fi
m=$(stat -f %Lp "$SECRET_GUARD_KEY" 2>/dev/null || stat -c %a "$SECRET_GUARD_KEY")
if [ "$m" = 600 ]; then echo "OK    hmac key 0600"; else echo "FOUT  hmac key mode $m"; fout=1; fi
exit $fout
