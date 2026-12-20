# Canary en terugrol, gezinsdashboard stap D (concept, nog niet uitgevoerd)

Voorwaarden voor `suspend: true` eraf in `../install.yaml` (eigen commit):
1. Image gebouwd uit forge VDHICT/gezin-dashboard tak stap-c-d (89aad2e of later) en in deployment.yaml en
   cronjob.yaml gepind op digest (nu een nul-placeholder). Registry nog te kiezen: forge heeft geen runner.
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
