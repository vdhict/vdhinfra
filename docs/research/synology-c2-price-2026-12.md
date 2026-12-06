# Synology C2 price measured 2026-12-01

## C2 price measured 2026-12-01 (Athena)

Question: real price of Synology C2 for an off-site copy of ~1 TB (Kopia + barman).

| Item | Value | Evidence |
|---|---|---|
| Plan | C2 OneStorage (Object Storage folded in; legacy standalone closed to new users 2026-06-22, forced conversion after 2026-12-22) | NAS Compares |
| 1 TB annual | EUR 77.99 / TB / yr ("1 TB to 200 TB") | NAS Compares (secondary) |
| 1 TB monthly | EUR 7.99 / TB / month (= EUR 95.88/yr) | NAS Compares; official page USD 7.99/TB/month |
| Egress | Free ("Retrieve all the data you have stored for free every month") | c2.synology.com object-storage overview |
| API/request/deletion fees | None | same |
| Minimum term | No minimum storage duration; monthly or annual billing | same |
| Regions | Seattle (US), Frankfurt (DE) | same |
| S3 | Yes, "Compatible with Amazon S3 API", Object Lock + versioning | same |

Not verified: Synology's official pricing pages (c2.synology.com .../storage/pricing, .../personal/pricing) are JS-rendered and WebFetch returned no price table. The EUR figures come from one secondary source (NAS Compares, 2026-05-25), which lists identical USD/EUR numbers; the official object-storage overview shows USD 7.99/TB/month. Confirm EUR + VAT at checkout (30-day free trial exists). Dracon (rates captured 2026-09-01) mentions a "1 TB minimum step" but also "billed in 5 TB increments" for its reference bill: unresolved, check at checkout.

S3 endpoint / checksum quirks for Kopia and barman-cloud: NOT verified. The official page gives no endpoint URL and says nothing on checksums (recent boto3/aws-sdk default CRC checksums break some S3-compatibles; barman-cloud uses boto3). Test with a trial bucket: Kopia `repository create s3 --endpoint ...`, barman-cloud-backup, and set `AWS_REQUEST_CHECKSUM_CALCULATION=when_required` if PutObject fails.

## Sources (fetched 2026-12-01)
- https://c2.synology.com/en-global/object-storage/overview
- https://c2.synology.com/en-global/storage/personal/pricing (no prices rendered)
- https://nascompares.com/2026/05/25/synologys-c2-and-license-changes-explained/
- https://dracon.uk/tools/object-storage-compare/synology-c2
