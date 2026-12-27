"""Opruimen in /config/.storage voordat Home Assistant start (HA draait dan niet).

1. Vier verweesde Tado-apparaten uit core.device_registry (tsk-2026-11-23-105): alles of niets.
2. Drie oude kopieen auth.bak.* weg (tsk-2026-12-27-102): alleen gewone bestanden met exact die naam.

Meldt alleen namen, aantallen, groottes en tijden, nooit inhoud. Eindigt altijd met 0: HA moet starten.
"""
import json
import os
import stat
import sys
import time

STORAGE = os.environ.get("OPRUIM_STORAGE", "/config/.storage")
TERMLOG = os.environ.get("OPRUIM_TERMLOG", "/dev/termination-log")
IDS = frozenset({
    "e6e8ac652db57a8b0b34c728fb00c287",
    "6e4d26c75acff5def1de90b43080be59",
    "449c790792f4817eaf2411a256c04d53",
    "2adc990132a4c2ff694cf8998b976e50",
})
AUTH_BAKS = ("auth.bak.1778566282", "auth.bak.1778566449", "auth.bak.1778566951")
LINES = []


class Skip(Exception):
    """Afwijking: niets wijzigen. De tekst is altijd vast, nooit inhoud uit een bestand."""


def say(text):
    LINES.append(text)
    print("storage-opruim: " + text, flush=True)


def load(name):
    with open(os.path.join(STORAGE, name), encoding="utf-8") as handle:
        doc = json.load(handle)
    if not isinstance(doc, dict) or doc.get("key") != name or not isinstance(doc.get("data"), dict):
        raise Skip(name + " heeft een onverwachte vorm")
    return doc


def write_atomic(path, payload, info):
    """Schrijf via een tijdelijk bestand met dezelfde eigenaar en rechten, daarna os.replace."""
    tmp = path + ".opruim-tmp"
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            new = os.fstat(handle.fileno())
            if (new.st_uid, new.st_gid) != (info.st_uid, info.st_gid):
                os.fchown(handle.fileno(), info.st_uid, info.st_gid)
            os.fchmod(handle.fileno(), stat.S_IMODE(info.st_mode))
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        with open(tmp, "rb") as handle:
            json.loads(handle.read())
        os.replace(tmp, path)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)


def tado_devices():
    path = os.path.join(STORAGE, "core.device_registry")
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode):
        raise Skip("core.device_registry is geen gewoon bestand")
    with open(path, "rb") as handle:
        original = handle.read()
    doc = load("core.device_registry")
    devices = doc["data"].get("devices")
    entities = load("core.entity_registry")["data"].get("entities")
    if not isinstance(devices, list) or not isinstance(entities, list):
        raise Skip("lijst met apparaten of entiteiten ontbreekt")
    found = [d for d in devices if d["id"] in IDS]
    if not found:
        say("tado: niets te doen, geen van de 4 apparaten staat er")
        return
    if len(found) != len(IDS) or len({d["id"] for d in found}) != len(IDS):
        raise Skip("%d van de 4 apparaten gevonden" % len(found))
    for device in found:
        identifiers = device.get("identifiers")
        if not identifiers or any(item[0] != "tado" for item in identifiers):
            raise Skip("een apparaat heeft niet alleen het domein tado")
    attached = sum(1 for e in entities if e.get("device_id") in IDS)
    if attached:
        raise Skip("%d entiteiten hangen aan de apparaten" % attached)
    if any(d.get("via_device_id") in IDS for d in devices if d["id"] not in IDS):
        raise Skip("een ander apparaat loopt via een van de 4")

    rest = [d for d in devices if d["id"] not in IDS]
    doc["data"]["devices"] = rest
    payload = json.dumps(doc, indent=2, ensure_ascii=False).encode("utf-8")
    check = json.loads(payload)["data"]["devices"]
    if len(check) != len(devices) - len(IDS) or any(d["id"] in IDS for d in check):
        raise Skip("controle van het nieuwe register faalde")
    backup = path + ".pre-tado-orphans"
    if os.path.lexists(backup):  # een eerdere kopie blijft staan
        backup += ".%d" % time.time()
    write_atomic(backup, original, info)
    write_atomic(path, payload, info)
    say("tado: apparaten %d -> %d, kopie %s" % (len(devices), len(rest), os.path.basename(backup)))


def auth_baks():
    present = [n for n in AUTH_BAKS if os.path.lexists(os.path.join(STORAGE, n))]
    if not present:
        say("auth.bak: niets te doen")
        return
    # Alleen opruimen als de huidige inlogopslag een gewoon, leesbaar bestand is (geen link naar een kopie).
    if not stat.S_ISREG(os.lstat(os.path.join(STORAGE, "auth")).st_mode):
        raise Skip("auth is geen gewoon bestand")
    load("auth")
    for name in present:
        path = os.path.join(STORAGE, name)
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode):
            say("auth.bak: %s is geen gewoon bestand, blijft staan" % name)
            continue
        when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(info.st_mtime))
        os.unlink(path)
        say("auth.bak: %s verwijderd (mtime %s, %d bytes)" % (name, when, info.st_size))


def main():
    for label, step in (("tado", tado_devices), ("auth.bak", auth_baks)):
        try:
            step()
        except Skip as exc:
            say("%s: NIETS GEWIJZIGD, %s" % (label, exc))
        except Exception as exc:  # alleen de foutsoort: een melding kan inhoud bevatten
            say("%s: GESTOPT na fout %s" % (label, type(exc).__name__))
    try:
        with open(TERMLOG, "w", encoding="utf-8") as handle:
            handle.write("\n".join(LINES)[:4000])
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
