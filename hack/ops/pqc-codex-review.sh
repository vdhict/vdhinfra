export PATH=/opt/homebrew/bin:$PATH
cd "${REPO:-$HOME/pqc-b}"
D=$(git show HEAD -- kubernetes hack)
P="You are an independent reviewer of one production change on a Talos Kubernetes home cluster (6 nodes, Cilium 1.19.8, native routing, endpointRoutes, kubeProxyReplacement, bpf masquerade, bandwidthManager+BBR, L7 proxy with dnsproxy transparent mode, Flux GitOps, Rook-Ceph on hostNetwork, kernel 6.18). The change enables Cilium IPsec transparent encryption (AES-256-GCM, secret kube-system/cilium-ipsec-keys with key line '1+ rfc4106(gcm(aes)) <72 hex> 256', created beforehand out of band, per-tunnel keys). Goal: post-quantum safe inner paths (no asymmetric key exchange). Diff below. Review only: is the Helm values change correct for chart 1.19.x (key names under encryption.*, defaults for secret name/key), any known incompatibility with the listed Cilium features or with Talos, hazards of enabling on a running cluster with a one-node-at-a-time agent roll (maxUnavailable 1), MTU effects on existing pods (eth0 mtu 1500, nic mtu 1500), and what you would check or monitor. Be concrete and short (max 25 lines), cite the Cilium doc/source behaviour you rely on, and say clearly where you are unsure. Do not modify anything.

DIFF:
$D"
[ -n "$PFILE" ] && P="$(cat $PFILE)

DIFF:
$D"
~/pka-larry-session/bin/pka-codex-exec -s read-only "$P" > ${OUT:-/tmp/codex-review.txt} 2>&1
echo "codex exit $?" >> ${OUT:-/tmp/codex-review.txt}
