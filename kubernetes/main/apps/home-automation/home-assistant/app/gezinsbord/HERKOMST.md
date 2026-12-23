Kopie van `ha/custom_components/gezinsbord` uit VDHICT/gezin-burrow ea2e2a2 (tsk-2026-12-22-515). Wijzig daar, niet hier.
In `/config/configuration.yaml` (op het volume) staat: `gezinsbord: {token: !env_var GEZINSBORD_TOKEN uit, bestand: gezinsbord/gezinsbord.json}`.
De instellingen en de sleutel staan in `../gezinsbord.sops.yaml`; de sleutel ook in 1Password, item `keukenbord-ha` (mypka-cluster).
