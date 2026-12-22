# Runbook: MinIO image restore (image gone from every node cache)

Change: chg-2026-11-28-106 / wq-188. Written 2026-12-12 by k8s-engineer (Heph).

## Why this exists

MinIO (`storage/minio`) is the S3 backend for every VolSync repo, both CNPG archives and the off-site mirror. Upstream
MinIO is archived, and its image can no longer be pulled anonymously from quay.io, docker.io or ghcr (all 401/403,
rechecked 2026-12-12). The running image exists only in the containerd caches of workers. If kubelet image
GC evicts it everywhere, or the workers are rebuilt, MinIO cannot start, and with it every backup.

Since 2026-12-21 the kubelet collects unused images above 50 percent of `/var`, down to 35 percent
(tsk-2026-12-20-903; before that 85/80). The protection is DaemonSet `storage/minio-image-hold`
(`minio/app/image-hold.yaml`): a sleeping container with the same image on every worker, so the image is in use
and is never collected. It does not put the image on a worker that already lost it: the pod there stays in
`ImagePullBackOff` until Spegel or a restore route delivers it.

Measured 2026-12-22: node01 had lost the image; a test pod and `talosctl image pull` through Spegel both failed
(mirror requests from node01 timed out, one to a peer address no Spegel pod had), while node02 and node03 held it.

| item | value |
|---|---|
| repo pin | `quay.io/minio/minio:RELEASE.2024-09-09T16-59-28Z@sha256:1ca1b68b0d8bff8eda22e11eafb9243d65b143e4c3e3f63bcf412c5df8464125` |
| what `1ca1b68b` is | vendor OCI **index**: 4 platforms + 4 attestations |
| what we hold | the index blob, the **amd64 manifest `sha256:820c1d8460a7b494442049a40d05c975325db89b420f1369489ee01def3bb2b9`**, config `sha256:c255d63b…943f3` and 9 layers (~56 MiB). Every blob sha256-verified. |
| what we do NOT hold | the other 7 child manifests of the index (not on any node, not pullable upstream) |
| pull policy | `IfNotPresent`. A restart on a node that still has the image needs no pull. Spegel shares a cached image between nodes. |

**Consequence:** no registry will accept the vendor index `1ca1b68b` again, because its children are missing.
Forgejo rejects it, and so does a local `crane registry serve` (PUT returns 404 for the missing children, tested
2026-12-12). **Every restore is therefore a repin to the amd64 digest `820c1d84`.** It is the same vendor bytes and
the same config `c255d63b`: not a rebuild and not a derived image.

## The source: the OCI layout, NOT the forge

> **Loop warning.** forge-pg backs up into MinIO (`forge-backups`, `forge-volsync`). In a total restore the forge is
> itself waiting for MinIO. **Never depend on the forge to restore MinIO.** The source of truth is the OCI layout on
> the Mini and the Studio. The forge route (A) only applies when the forge is up and healthy.

| copy | path | mode |
|---|---|---|
| Mini (vdhmini01) | `~/backups/vdhinfra-private-20261206/ops/evidence/chg-2026-11-28-106/minio-oci-layout-20261212T033614Z/` | 700 |
| Studio (vdhllmsrv01, `ssh studio-host`) | `~/team-archive/minio-image-20261212/` | 700 |

Layout: `oci-layout`, an `index.json` naming only the amd64 manifest `820c1d84`, and `blobs/sha256/` with 12 blobs
(the vendor index blob kept for the record).

Verify before use (both hosts; expected `blobs=12 mismatch=0`):

```bash
cd <layout>/blobs/sha256 && n=0; bad=0; for f in *; do g=$(shasum -a 256 "$f" | cut -d' ' -f1); n=$((n+1)); [ "$g" = "$f" ] || bad=$((bad+1)); done; echo "blobs=$n mismatch=$bad"
```

Proven 2026-12-12: `crane push <layout> 127.0.0.1:<port>/minio:restore-test` into a throwaway `crane registry serve`
gave manifest digest `820c1d84…` and config sha256 `c255d63b…`, arch amd64.

## Detect

- Alert `KubeContainerWaiting` (kube-prometheus-stack): any waiting reason except CrashLoopBackOff (so it covers
  `ErrImagePull`/`ImagePullBackOff`), `for: 1h`, severity warning. It goes to ntfy by day and silently at night
  (AGR-074).
- Manual check: `for n in vdhclu01node01 vdhclu01node02 vdhclu01node03; do talosctl -n $n image list | grep -c 1ca1b68b; done`
  (each should be >= 1).
- **Early warning:** if any node drops the image, run route A or B **while another node still has it**. Then
  Spegel and the cache keep MinIO up until the repin lands.

## Restore

One step per call, a change-log line per action (AGR-109). No `rm` in inline shell (AGR-121).

### Route A: forge is up (short-lived credentials only)

1. Push the layout to `forge.bluejungle.net/vdhict/minio:RELEASE.2024-09-09T16-59-28Z-amd64` with the short-lived
   write:package token route (pattern: `hack/ops/chg-2026-10-21-011-publish-runner-v6.py`). Then delete the token,
   read back a 401, and confirm `crane digest` = `sha256:820c1d84…`.
2. Create a **temporary** read:package pull secret in `storage` the same way: a short-lived token, never printed.
3. Run a pull test on one worker: a throwaway pod in `storage` (`nodeName` set, the temporary pull secret, image
   `forge…/vdhict/minio@sha256:820c1d84…`, `command: ["minio","--version"]`). Expect `RELEASE.2024-09-09T16-59-28Z`.
   Then `kubectl delete` that pod.
4. Repin the HelmRelease to `forge.bluejungle.net/vdhict/minio:RELEASE.2024-09-09T16-59-28Z@sha256:820c1d84…` and
   add the pull secret. Push to main, let Flux reconcile, then read back from the cluster: pod Ready, `imageID`
   digest `820c1d84`, run the post-check from `hack/ops/chg-2026-11-28-109-postcheck.sh`.
5. Once the image is cached on all three workers (`talosctl image list`), remove the pull secret from the
   HelmRelease, then delete the token and read back a 401. **No permanent forge credential** (decision 2026-12-12).
   A permanent forge mirror belongs to T4.

### Route B: forge is down (total restore), no forge, no permanent credential

1. On the Mini, serve the layout as a registry over TLS. Either `talosctl image cache-cert-gen` + `cache-serve`
   (layout converted with `crane push` into a `crane registry serve --disk` dir), or `crane registry serve` behind a
   TLS cert the nodes trust. Push with `crane push <layout> <mini-ip>:<port>/minio/minio:restore`.
2. Talos registry mirror patch: `quay.io` gets the Mini endpoint (with the CA from `cache-cert-gen`). This is a
   **Talos node config change**, so canary on ONE worker first (`just main talos apply-node vdhclu01node0X`). The
   rollback is the same command with the patch removed.
3. Repin to `quay.io/minio/minio:RELEASE.2024-09-09T16-59-28Z@sha256:820c1d84…`. The child digest is valid under
   the vendor name, and the mirror serves it. Pin MinIO to the canary node with a temporary nodeSelector. Do the
   step-3 pull test of route A without a pull secret, then run the post-check.
4. Once the image is cached: remove the mirror patch and the nodeSelector. Keep the repin at `820c1d84` (`1ca1b68b`
   can never be served again).

### Not a route

A privileged pod with the containerd socket and `ctr import`: no namespace of ours allows privileged pods, and it
would mean opening one. Do not use this.

## Afterwards / T4

- After any restore: run the post-check, count VolSync sources synced, check CNPG ContinuousArchiving and
  minio-offsite-mirror.
- **T4 (replace MinIO; design 03-minio-upgrade-design, section 1)** is the real fix: a maintained S3 backend, and a
  backend image that is pullable or mirrored with a permanent credential. **Proposed: T4 design ready by 2027-01-15,
  migration done by 2027-02-28.** It goes together with the owner retention decision for forge-pg, due before
  2027-01-20. Until T4 lands, this runbook and the two layout copies are the safeguard.
