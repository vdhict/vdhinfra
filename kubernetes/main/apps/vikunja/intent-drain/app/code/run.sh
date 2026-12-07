#!/bin/sh
# One CronJob run of the intent drain (wq-212 design, wq-362 build), on the vendor image
# python:3.13.15-bookworm. Code from ConfigMap intent-drain-code (/srv/drain); the intent contract
# (vault_core.py, rebuild_index.py) and the Forgejo host-key pin (known_hosts) from the vikunja-sync
# ConfigMap (/srv/shared), so drain and sync never disagree. The two deploy keys come from Secret
# intent-drain (ESO, 1Password item "vikunja-sync", two fields only). Nothing here echoes a secret
# or any queue content; git runs quiet so no path (= intent id) reaches the log.
#
# Order: clones, then intent_drain.py, which runs the DNS guard (Argus C5: the egress policy must
# answer REFUSED for every name but forgejo-ssh) before it touches the queue. Every pod starts
# with an empty /work and /tmp, so nothing is cleaned up. Exit status is the alert signal
# (backoffLimit 0); 78 = config.
set -eu
: "${VAULT_TASKS_URL:?}" "${INTENTS_URL:?}"
W=/work
K=/tmp/keys
umask 077
mkdir -p "$K"
for k in vault_tasks_key intents_key; do
  [ -s "/secrets/$k" ] || { echo "{\"service\":\"intent-drain\",\"event\":\"config_error\",\"detail\":\"key $k missing\"}"; exit 78; }
  { cat "/secrets/$k"; echo; } | sed '/^$/d' > "$K/$k"
done
export GIT_TERMINAL_PROMPT=0
ssh_for() {
  echo "ssh -F /dev/null -i $K/$1 -o IdentitiesOnly=yes -o BatchMode=yes -o HostKeyAlias=forgejo-ssh" \
       "-o UserKnownHostsFile=/srv/shared/known_hosts -o GlobalKnownHostsFile=/dev/null" \
       "-o StrictHostKeyChecking=yes -o ConnectTimeout=15"
}
GIT_SSH_COMMAND="$(ssh_for vault_tasks_key)" git clone -q --depth 1 "$VAULT_TASKS_URL" "$W/vault"
GIT_SSH_COMMAND="$(ssh_for intents_key)" git clone -q "$INTENTS_URL" "$W/intents"
git -C "$W/intents" config core.sshCommand "$(ssh_for intents_key)"
exec python3 -I /srv/drain/intent_drain.py --dns-check --vault "$W/vault" --intents "$W/intents"
