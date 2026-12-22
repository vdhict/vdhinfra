# etcd restore rehearsal

Throwaway Talos cluster (3 control planes, 2 workers) in QEMU, to practise `docs/runbooks/talos-k8s-upgrade-track-f.md`
section 6.1 and a Cilium or Kubernetes minor before production. Card tsk-2026-12-21-135.

- Runs without root on a Linux x86_64 host with KVM: vdhwslin01 (`pka-run --op vdhwslin01 --keep-on`), about 20 GB memory.
- Separate from production: own network namespace, own certificates, own kubeconfig and talosconfig in `$LAB`
  (default `~/work/etcd-rehearsal`). It never reads `~/.talos` or `~/.kube` and uses no production secret or snapshot.
- The network is not a wall: `pasta` lets the VMs reach the LAN. What keeps production safe is that the lab only has its
  own keys, and that every changing command uses the config files in `$LAB`.
- Same as production: Talos version and installer schematic, Kubernetes version, Cilium datapath settings with IPsec, no
  kube-proxy, KubePrism, a VIP, secretbox encryption of Secrets.
- Not the same: no Flux, Ceph, CNPG or Home Assistant, small etcd database, no kexec (see `patch-all.yaml`).

```
./lab.sh fetch; ./lab.sh ns_up; ./lab.sh gen; ./lab.sh vm_up
./drill.sh build                       # apply configs, bootstrap etcd
./drill.sh cilium 1.19.8               # production's version, then ./drill.sh cilium 1.20.6
./drill.sh workload; ./drill.sh datapath
./drill.sh snap                        # snapshot, then writes that must disappear again
./drill.sh bump                        # raise the revision in a copy of the snapshot
./drill.sh up_k8s 1.35.12 1.36.8
./drill.sh restore 1.35.12             # runbook 6.1; plain snapshot when there was no bump
./drill.sh workers_back 1.35.12
./drill.sh datapath; ./drill.sh gaps
./lab.sh down --wipe                   # stops the VMs and removes disks, secrets and snapshot
```

Versions come from the environment: `TALOS`, `K8S` (defaults in `lab.sh`).

## Cilium 1.20.6 trial

`./cilium-trial.sh` does it in one run: 1.19.8, 1.19.12, 1.20.6, agent restart, back to 1.19.12, with a probe, a new
workload, IPsec error counters and an L2 LoadBalancer address after every step. It works in `LAB=/data/cilium-trial`;
`/data` on vdhwslin01 belongs to root, so make that directory for the lab user once
(`sudo install -d -o agent -g agent /data/cilium-trial`). Start it only when nobody else uses the pc.
