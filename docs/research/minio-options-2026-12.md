# MinIO replacement options (S3 target for VolSync/Kopia + CNPG barman)

Date: 2026-12-01. Author: Athena (wq-188). All figures below were read from live page fetches this run unless marked "unverified".

## Question
Which S3 target should replace our archived community MinIO (single instance, NFS PV on Synology) for ~17 Kopia PVC repos and 2 CNPG barman clusters, at <1 TB?

## TL;DR
- Community MinIO is dead: repo "archived by the owner on Apr 25, 2026"; README "THIS REPOSITORY IS NO LONGER MAINTAINED", source-only, no binaries ([github.com/minio/minio](https://github.com/minio/minio)). Min.io FAQ: "no new features, bug fixes, or security patches" ([min.io/pricing](https://min.io/pricing)).
- Paid MinIO has no published price (quote only). The only free route is AIStor Free (single node, proprietary licence).
- Cheapest sane move: Ceph RGW via Rook for the working copy, plus a second copy off-cluster. Or Garage on the NAS if you want backups off-cluster with the least moving parts.
- Do not rely on the frozen image beyond a bridge period.

## What the world does

| Option | Price/yr (<1 TB) | Migration effort | Risk |
|---|---|---|---|
| 1a. AIStor Free | EUR 0 | Low (same API, same clients) | Proprietary licence, "Redistribution is prohibited"; commercial use not stated on page; vendor lock-in; single-node only |
| 1b. AIStor Enterprise Lite | Not published ("Pricing is available on request"; 60-day trial) | Low | Capacity-priced, aimed at multi-node/<400 TiB; almost certainly overkill |
| 2. Ceph RGW (Rook) | EUR 0 | Medium: CephObjectStore + bucket claims; re-point 17 Kopia repos + 2 CNPG ObjectStores; re-seed or copy data | Same-cluster blast radius; Kopia lists "any Ceph-based service using radosgw (reported working)" (old v0.11 thread); EC needs >=3 OSDs |
| 3a. Garage | EUR 0 | Medium | Active (v2.3.0, Apr 2026 per LWN); no versioning, no object lock, lifecycle limited to Expiration + AbortIncompleteMultipartUpload; docs silent on conditional writes/checksums; not on Kopia's list |
| 3b. SeaweedFS | EUR 0 | Medium-high (filer+volume+S3 components) | Very active (weekly releases, 4.56 on 30 Nov); more moving parts; not on Kopia's list |
| 3c. Versity S3 GW (POSIX over NFS) | EUR 0 | Low-medium (reuses the NAS NFS dir) | Apache-2.0, stateless; fetched page gave no release date and no checksum/conditional-write statement; smallest community |
| 4a. Synology C2 Object Storage / OneStorage | EUR 77.99 per TB/yr (1-200 TB), EUR 29.99/yr for 300 GB (unverified: single secondary source, Synology's own page did not show figures) | Low (S3 endpoint swap) | Off-site (good), but data leaves home; egress/latency on restores; plan change effective 22 Jun 2026 |
| 4b. On-NAS S3 | No first-party Synology S3 server found. Only community MinIO SPK (v2022.10.24, unverified, search result only) or Docker | n/a | Replaces one dead MinIO with another |
| 5. Frozen MinIO image from our mirror | EUR 0 | None | Unpatched S3 server on LAN holding all backups; any new CVE stays open. Acceptable only as a bridge (weeks), network-restricted |

Compatibility notes
- barman-cloud plugin: documented providers are the big clouds plus RustFS, Linode, DigitalOcean, Hetzner; it warns that boto3 checksum changes can break non-AWS stores and says to set `AWS_REQUEST_CHECKSUM_CALCULATION` and `AWS_RESPONSE_CHECKSUM_VALIDATION` to `when_required` under `instanceSidecarConfiguration.env` ([plugin docs](https://cloudnative-pg.io/plugin-barman-cloud/docs/object_stores/)). Apply this to any non-AWS target.
- Kopia: suggests `kopia repository validate-provider` to test an untested backend ([Kopia forum](https://kopia.discourse.group/t/list-of-s3-compatible-cloud-storage-providers-that-work-with-kopia/1270)). Run it against any candidate before migrating. Set region explicitly (Garage/RGW use non-AWS region names).
- I found no Kopia- or barman-specific bug reports for Garage, SeaweedFS or RGW; absence of reports is not proof of compatibility.

## Patterns that recur
- Everyone free is S3 subset + path-style + SigV4; versioning/object lock are the usual gaps (Garage lacks both). Our two consumers need neither (Kopia and barman use plain PUT/GET/multipart/list), so the gap matters only if we want immutability against ransomware.
- The real axis is location: on-cluster (RGW), on-NAS (Garage/Versity/frozen MinIO), off-site (C2).

## Recommendation
1. Primary: Ceph RGW (Rook) is not the answer alone; our backups must not share the failure domain of the data. Run Garage (single node, Docker/Synology container or k8s pod on NFS) as the off-cluster target, validate with `kopia repository validate-provider` and a barman backup+restore drill on one PVC and one CNPG cluster first.
2. Optional second copy: Kopia/barman to C2 (about EUR 78/yr per TB) if an off-site copy is wanted; ask Sander (money).
3. Keep the frozen MinIO read-only as fallback until the restore drill passes, then retire it.

## Sources (fetched 2026-12-01)
- https://min.io/pricing
- https://github.com/minio/minio
- https://github.com/seaweedfs/seaweedfs/releases
- https://lwn.net/Articles/1077739/ (Garage 2.3.0, Apr 2026)
- https://garagehq.deuxfleurs.fr/documentation/reference-manual/s3-compatibility/
- https://github.com/versity/versitygw
- https://cloudnative-pg.io/plugin-barman-cloud/docs/object_stores/
- https://kopia.discourse.group/t/list-of-s3-compatible-cloud-storage-providers-that-work-with-kopia/1270
- https://rook.io/docs/rook/latest/Storage-Configuration/Object-Storage-RGW/object-storage/
- https://nascompares.com/news/synology-free-license-and-subscription-c2-charge-changes-again-here-is-everything-affected/amp/ (C2 price, secondary)
- https://c2.synology.com/en-us/object-storage/pricing (no figures shown; could not verify)
- SynoCommunity MinIO package: search result only, not fetched

Not verified: Garage 2026 release cadence beyond 2.3.0 (releases page unreadable); AIStor Free commercial-use terms.

-- Athena
