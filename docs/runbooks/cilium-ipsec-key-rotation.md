# Cilium IPsec: key rotation, restore, rollback (tsk-2026-12-20-111)

Pod-to-pod traffic between nodes is ESP with AES-256-GCM (per-tunnel keys derived from one master key). There is no
key exchange, so the path has no asymmetric crypto to break; the protection rests on the master key staying secret.

## Where the key lives

- Secret `kube-system/cilium-ipsec-keys`, key `keys`, one line: `<id>+ rfc4106(gcm(aes)) <72 hex> 128` (last field is the ICV length; 256 is refused by the kernel).
  The `+` after the id forces per-tunnel keys. `id` is 1 to 15, wraps 15 to 1.
- Never in git (this repo is public and SOPS here is still X25519 until the age1pq track lands, tsk-2026-12-03-977).
- PQ-encrypted copy for disaster recovery: `~/Code/homelab-migration/config/cilium-ipsec-keys.age` on the Mini
  (age1pq hybrid recipient, mode 600). Restore on a rebuilt cluster, BEFORE Flux installs Cilium with encryption on:
  `age -d -i ~/Code/homelab-migration/config/age-pq.key ~/Code/homelab-migration/config/cilium-ipsec-keys.age | kubectl -n kube-system create secret generic cilium-ipsec-keys --from-file=keys=/dev/stdin`
  Without the Secret the agents do not start; the way out is `git revert` of the encryption commit.

## Rotate (every 12 months, or on suspicion)

Do not rotate during a Cilium or Talos upgrade (all nodes must run the same Cilium version). On the Mini, with mise:

```
umask 077; T=$(mktemp -d)
OLD=$(kubectl -n kube-system get secret cilium-ipsec-keys -o jsonpath='{.data.keys}' | base64 -d | awk '{print $1}' | tr -d '+')
NEW=$(( OLD % 15 + 1 ))
printf '%s+ rfc4106(gcm(aes)) %s 128' "$NEW" "$(openssl rand -hex 36)" > $T/keys
kubectl -n kube-system create secret generic cilium-ipsec-keys --from-file=keys=$T/keys --dry-run=client -o yaml | kubectl apply -f -
age -r "$(age-keygen -y ~/Code/homelab-migration/config/age-pq.key)" -o ~/Code/homelab-migration/config/cilium-ipsec-keys.age $T/keys
rm -rf $T
```

Agents pick the new key up within about a minute; old and new key are both active during the transition and the old
one goes after about 5 minutes. Keep the algorithm and key length unchanged. Verify with
`kubectl -n kube-system exec ds/cilium -c cilium-agent -- cilium-dbg encrypt status` (mode IPsec, errors 0) and
`hack/ops/pqc-cilium-check.sh verify`.

## Before any agent restart: the loopback rule (tsk-2026-12-21-505)

IPsec makes Cilium add `ip rule` priority 10 for fwmark `0xb00` (table 2005, via `cilium_host`). A restarting agent marks
its dial to KubePrism (`127.0.0.1:7445`) with that mark, so the packets leave with a `10.42.x.x` source and are dropped: the
agent stays in `Init` until the node reboots. `patches/global/machine-loopback-rule.yaml` prevents this. Before an upgrade,
a rollback or any other agent roll, check every node:
`kubectl -n kube-system exec <cilium pod> -c cilium-agent -- ip route get 127.0.0.1 mark 0xb00` must say `dev lo`.
Turning IPsec off again also rolls the agents, so the same check comes first.

## Roll back

`git revert` the commit that set `encryption.enabled: true` in `kubernetes/main/apps/kube-system/cilium/app/helmrelease.yaml`
and push; Flux upgrades the release and the agents roll one node at a time. Traffic stays up during the roll
(nodes without a key are reached in clear). Helm remediation rolls back by itself if the upgrade times out.

## What is not covered

Host-network pods (Rook-Ceph, Home Assistant, ESPHome, Music Assistant, node-exporter) and node-to-node host traffic;
traffic between two pods on the same node (never leaves the node). Ceph has its own encryption (msgr2 secure mode).
