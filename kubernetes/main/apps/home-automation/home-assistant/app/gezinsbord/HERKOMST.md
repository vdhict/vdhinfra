Kopie van `ha/custom_components/gezinsbord` uit VDHICT/gezin-burrow 42d416a (tsk-2026-12-22-515). Wijzig daar, niet hier.
In `/config/configuration.yaml` (op het volume) staat: `gezinsbord: {token: !env_var GEZINSBORD_TOKEN uit, bestand: gezinsbord/gezinsbord.json}`.
De instellingen en de sleutel staan in `../gezinsbord.sops.yaml`; de sleutel ook in 1Password, item `keukenbord-ha` (mypka-cluster).
`autodienst.pakket` is het HA-pakket van de autodienst (tsk-2026-11-21-104), gemount als `/config/packages/autodienst.yaml`; dit is de bron.
Zijn sleutel komt uit Secret `autodienst-secret` als omgevingsvariabele `HA_AUTODIENST_AUTH`.

Verified before this update: unit tests in gezin-burrow and an isolated twin run with both board builds.
