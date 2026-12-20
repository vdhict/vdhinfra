# Canary en terugrol, gezinsdashboard stap D (concept, nog niet uitgevoerd)

Voorwaarden voor `suspend: true` eraf in `../install.yaml` (eigen commit):
1. Gedaan 2026-12-20: image gebouwd uit forge VDHICT/gezin-dashboard main 75d9593 (podman, linux/amd64) en gepubliceerd
   als forge.bluejungle.net/wires-publisher/gezin-dashboard:75d9593, manifestdigest sha256:1481d6da..., gepind in
   deployment.yaml en cronjob.yaml (hack/ops/chg-2026-12-20-gezin-dashboard-publish.py). Het pakket is privaat: de pods
   noemen imagePullSecret gezin-dashboard-pull in family-ai; dat secret (read:package, SOPS) bestaat nog niet en is
   voorwaarde 1b.
   Bijgewerkt 2026-12-20 (chg-2026-12-20-042, Argus C2 en C3): het secret `gezin-dashboard-pull` staat nu in
   `gezin-dashboard-pull.sops.yaml` (token van wires-publisher, alleen read:package, age1pq, alleen family-ai). Het image
   is opnieuw gebouwd uit main deca79d: basis `node:24-alpine` op digest, npm/corepack/yarn eruit, busybox bijgewerkt;
   trivy HIGH en CRITICAL 25 voor, 0 na (bewijs ops/evidence/chg-2026-12-20-042). Gepind als `:deca79d@sha256:e46fa5de...`
   (publicatie: hack/ops/chg-2026-12-20-042-gezin-dashboard-publish.py). Terugrol naar het vorige image:
   `:75d9593@sha256:1481d6da...` blijft in het register staan.
2. 1Password-item `gezin-dashboard` met url, token, profielen.json, tellingen.json (de secrets gezin-agenda en
   gezin-profielen bestonden op 2026-12-20 niet in family-ai).
3. Argus-review van routes, SecurityPolicy en CNP's (auth en netwerkblootstelling), een keer.

Stappen na de voorwaarden (alles omkeerbaar met `git revert` plus Flux, of `flux suspend`):
1. Landen met cronjob.yaml `suspend: true` (zo staat het al): pod Ready, PVC Bound, ExternalSecrets SecretSynced.
2. Post-check zonder producer: `/healthz` 200; `/keuken.json` is er nog niet (404 of lege stand, de pagina toont
   veroudering); `/api/mij` zonder sessie wordt door Authelia omgeleid of geweigerd; met vervalste
   `Remote-Groups: ouders` en zonder sessie komt de app er nooit.
3. Een handmatige run: `kubectl -n family-ai create job --from=cronjob/gezin-producer gezin-producer-canary`
   (werkt ook met suspend true); keuken.json gelezen, geen agenda-inhoud in logs.
4. Canary op het keukentablet: Hestia zet een kaart naar `https://gezin.<domein>/keuken` op alleen het keukentablet
   (modus c of b uit public/config.json), kiosk-wijziging omkeerbaar. Eerst de lege stand, dan na stap 3 met data.
5. Pas daarna `suspend: false` op de CronJob (eigen commit).
Terugrol: CronJob suspend true, kaart van het tablet, `git revert` van de landingscommit. De PVC heeft prune uit
en blijft staan (afgeleide data, mag weg met een eigen stap).
