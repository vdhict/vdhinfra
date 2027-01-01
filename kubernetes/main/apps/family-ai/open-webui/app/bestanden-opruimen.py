"""Retention for the files the download buttons made, without any key (tsk-2026-12-22-147).

The agreement (Sander, 28 Nov 2026, vault family-ai-hermes, section Bestanden): a MADE Word or PDF file goes after 30 days, and
only when no conversation points to it any more. Uploads are not in it, so this script never selects one.

Route: the same as chat-retention.py in vdhinfra. The job runs next to Open WebUI on the same volume and reads webui.db
itself; no admin key, no token, no network. bin/owui-document-opruimen is the older route over the API and needs a key.

A file is a candidate only when ALL of these hold:
  1. meta.data.bron is "maak_document" (a client can set this tag on an upload, so it proves nothing alone);
  2. no hash and no data: the action stores neither, the upload route of 0.11.4 always stores a hash;
  3. .docx or .pdf with the matching content type, and an integer size in meta;
  4. the owner is in one of the profile groups in GROEPEN;
  5. created more than BESTANDEN_DAGEN days ago;
  6. stored as <uploads>/<id>_<name>, a plain file whose size is the recorded size (or already gone from disk);
  7. its id occurs NOWHERE else in the database: every column of every table except `file` is searched, so chats, messages,
     shared copies, knowledge, notes and folders all count, also in tables a later Open WebUI adds.
Made Excel and PowerPoint files, and made files of anyone outside GROEPEN, are only counted (buiten_afspraak_*): the
agreement does not name them.

A real run reads everything again right before each single file (a new read-only snapshot, all rules above), so a
reference that appeared since the first look keeps the file (alsnog_behouden). If that second look fails, the run stops
and removes nothing more (Argus, PR 403, condition 4). Disk and row go per file, never as one batch at the end.

Output: one JSON line with COUNTS. Never an id, file name, user or path; an error prints its class only.
The same line goes to the existing Kubernetes termination log (BESTANDEN_MELDING, default /dev/termination-log).
oudste_afgesproken_dagen gives the oldest 'afgesproken' file's age in whole days before other checks (0 if unknown).
kandidaten_testprofiel counts final candidates whose owner's only profile group is owui-profiel-test (0 if absent).
BESTANDEN_PROFIEL has no default: empty or unknown refuses. "test" looks at the test profile only; "alle" looks at every
profile group and is for dry runs only. A real run accepts "test" and nothing else (Argus, PR 403, condition 1), and an
owner who is also in another profile group is left alone.
If the database cannot be opened read-only (the app holds no connection, so -wal and -shm are gone; Argus L1) the job
tries again a few times and then fails with its own fixed message. It never opens with immutable=1.

Env: BESTANDEN_DAGEN (default 30; a real run refuses less), BESTANDEN_DROOG (dry run unless exactly "false"),
     BESTANDEN_MAX (default 10;a real run with more candidates refuses), BESTANDEN_PROFIEL, BESTANDEN_POGINGEN (5),
     BESTANDEN_WACHT (seconds between attempts, 60), DATA_DIR.
Exit: 0 ok, 1 a file could not be removed, 2 refused, 3 unexpected error, 4 the database could not be opened. The dry run opens the database read-only.
Deletion is logical for the row (SQLite free pages) and VolSync keeps snapshots about a week, as for the chats.
"""
import json
import logging
import os
import re
import sqlite3
import stat
import sys
import time
from pathlib import Path

GROEPEN = ("owui-profiel-1", "owui-profiel-2", "owui-profiel-3", "owui-profiel-test", "owui-profiel-test-kind")
VERPLICHT = {"owui-profiel-1", "owui-profiel-2", "owui-profiel-3"}
TESTGROEP = "owui-profiel-test"   # the only group a real run may touch
NIET_OPEN = ("unable to open database file", "attempt to write a readonly database")
OOXML = "application/vnd.openxmlformats-officedocument."
AFGESPROKEN = {".docx": OOXML + "wordprocessingml.document", ".pdf": "application/pdf"}
NIET_AFGESPROKEN = {".xlsx": OOXML + "spreadsheetml.sheet", ".pptx": OOXML + "presentationml.presentation"}
TERMIJN = 30
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


class Geweigerd(Exception):
    """The reason is a fixed text of this file, never data."""


class NietTeOpenen(Exception):
    """The database could not be opened read-only, also after the retries."""


def _json(tekst):
    try:
        return json.loads(tekst) if tekst else {}
    except ValueError:
        return None


def soort(rij):
    """'afgesproken', 'anders' (made, but Excel or PowerPoint) or None (not provably made by the action)."""
    meta = _json(rij["meta"])
    if not isinstance(meta, dict) or not isinstance(meta.get("data"), dict) or meta["data"].get("bron") != "maak_document":
        return None
    if rij["hash"] or meta.get("file_hash") or _json(rij["data"]) not in ({}, []) or type(meta.get("size")) is not int:
        return None
    ext = os.path.splitext(rij["filename"] or "")[1]
    for naam, typen in (("afgesproken", AFGESPROKEN), ("anders", NIET_AFGESPROKEN)):
        if ext in typen and meta.get("content_type") == typen[ext]:
            return naam
    return None


def op_schijf(rij, uploads):
    """'ok', 'weg' (no file on disk) or 'afwijkend' (never touched)."""
    pad = Path(rij["path"] or "")
    if pad.name != f"{rij['id']}_{rij['filename']}" or pad.parent != uploads:
        return "afwijkend"
    try:
        st = os.lstat(pad)
    except FileNotFoundError:
        return "weg"
    return "ok" if stat.S_ISREG(st.st_mode) and st.st_size == _json(rij["meta"])["size"] else "afwijkend"


def verwezen(con, ids):
    """The ids that occur in any column of any table other than `file`."""
    gevonden = set()
    if not ids:
        return gevonden
    q = lambda naam: '"' + naam.replace('"', '""') + '"'  # noqa: E731
    tabellen = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'") if r[0] != "file"]
    if not {"chat", "chat_message", "chat_file"} <= set(tabellen):
        raise Geweigerd("de gesprekstabellen ontbreken")
    for tabel in tabellen:
        for rij in con.execute(f"SELECT * FROM {q(tabel)}"):
            for waarde in rij:
                if isinstance(waarde, bytes):
                    waarde = waarde.decode("latin-1")
                if isinstance(waarde, str) and len(waarde) >= 36:
                    gevonden.update(ids.intersection(UUID.findall(waarde.lower())))
    return gevonden


def kies(con, uploads, dagen, nu, profiel):
    """(candidate rows, counts). Reads only."""
    con.row_factory = sqlite3.Row
    groepen = {r["id"]: r["name"] for r in con.execute('SELECT id, name FROM "group"') if r["name"] in GROEPEN}
    nodig = VERPLICHT if profiel == "alle" else VERPLICHT | {TESTGROEP}
    if not nodig <= set(groepen.values()):
        raise Geweigerd("een profielgroep ontbreekt")
    leden = [(groepen[r["group_id"]], r["user_id"])
             for r in con.execute("SELECT group_id, user_id FROM group_member") if r["group_id"] in groepen]
    anderen = {r["user_id"] for r in con.execute(
        'SELECT m.user_id FROM group_member m JOIN "group" g ON g.id = m.group_id '
        "WHERE g.name LIKE 'owui-profiel-%' AND g.name <> ?", (TESTGROEP,))}
    testleden = {u for g, u in leden if g == TESTGROEP} - anderen
    eigenaren = testleden if profiel == "test" else {u for _, u in leden}
    if not eigenaren:
        raise Geweigerd("de profielgroepen hebben geen leden")
    t = dict.fromkeys(("bestanden", "gemaakt", "te_jong", "buiten_afspraak_soort", "buiten_afspraak_eigenaar",
                       "afwijkend_op_schijf", "nog_verwezen", "kandidaten", "oudste_afgesproken_dagen"), 0)
    over = []
    for rij in con.execute("SELECT id, user_id, hash, filename, path, data, meta, created_at FROM file"):
        t["bestanden"] += 1
        s = soort(rij)
        if s is None:
            continue
        t["gemaakt"] += 1
        if s == "afgesproken" and rij["created_at"]:
            leeftijd = int((nu - rij["created_at"]) // 86400)
            t["oudste_afgesproken_dagen"] = max(t["oudste_afgesproken_dagen"], leeftijd)
        if not rij["created_at"] or rij["created_at"] >= nu - dagen * 86400:
            t["te_jong"] += 1
        elif s == "anders":
            t["buiten_afspraak_soort"] += 1
        elif rij["user_id"] not in eigenaren:
            t["buiten_afspraak_eigenaar"] += 1
        elif not UUID.fullmatch(rij["id"]) or op_schijf(rij, uploads) == "afwijkend":
            t["afwijkend_op_schijf"] += 1
        else:
            over.append(rij)
    vast = verwezen(con, {r["id"] for r in over})
    t["nog_verwezen"] = len(vast)
    over = [r for r in over if r["id"] not in vast]
    t["kandidaten"] = len(over)
    t["kandidaten_testprofiel"] = sum(r["user_id"] in testleden for r in over)
    return over, t


_LUS = None   # one event loop for all calls: the app's database pool is bound to the loop that opened it


def wis_rijen(ids):
    """Remove rows through Open WebUI's own model layer, as chat-retention.py does. Returns the ids that are really gone."""
    import asyncio
    os.environ["ENABLE_DB_MIGRATIONS"] = "false"   # never migrate from a side job
    from open_webui.models.files import Files

    async def alles():
        weg = set()
        for i in ids:
            if await Files.delete_file_by_id(i) and await Files.get_file_by_id(i) is None:
                weg.add(i)
        return weg
    global _LUS
    _LUS = _LUS or asyncio.new_event_loop()
    return _LUS.run_until_complete(alles())


def lees(db, uploads, dagen, nu, profiel, pogingen, wacht, slaap=time.sleep):
    """kies() on one read-only snapshot, tried again while the database cannot be opened."""
    for poging in range(1, pogingen + 1):
        con = None
        try:
            con = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=30)
            con.execute("BEGIN")   # one snapshot: owners, files and references belong together
            return kies(con, uploads, dagen, nu, profiel)
        except sqlite3.OperationalError as e:
            if not any(tekst in str(e) for tekst in NIET_OPEN):
                raise
            if poging == pogingen:
                raise NietTeOpenen from None
            slaap(wacht)
        finally:
            if con is not None:
                con.close()


def draai(env, nu=None, wis=wis_rijen):
    dagen, hoogstens = int(env.get("BESTANDEN_DAGEN", str(TERMIJN))), int(env.get("BESTANDEN_MAX", "10"))
    droog = env.get("BESTANDEN_DROOG", "true") != "false"
    if dagen < 1 or (dagen < TERMIJN and not droog):
        raise Geweigerd("een echte run met minder dan 30 dagen mag niet")
    profiel = env.get("BESTANDEN_PROFIEL", "")
    if profiel not in ("test", "alle"):
        raise Geweigerd("BESTANDEN_PROFIEL ontbreekt of is onbekend")
    if not droog and profiel != "test":
        raise Geweigerd("een echte run mag alleen op het testprofiel")
    pogingen, wacht = int(env.get("BESTANDEN_POGINGEN", "5")), float(env.get("BESTANDEN_WACHT", "60"))
    if pogingen < 1:
        raise Geweigerd("BESTANDEN_POGINGEN moet minstens 1 zijn")
    data = Path(env["DATA_DIR"])
    db, uploads = data / "webui.db", data / "uploads"
    if not db.is_file() or not uploads.is_dir():
        raise Geweigerd("de database of de map met bestanden ontbreekt")
    nu = nu if nu is not None else time.time()
    over, t = lees(db, uploads, dagen, nu, profiel, pogingen, wacht)
    if not droog and len(over) > hoogstens:
        raise Geweigerd("meer kandidaten dan BESTANDEN_MAX")
    mislukt = verwijderd = behouden = 0
    stuk = {}
    if not droog:
        for nr, kandidaat in enumerate(over):
            try:   # a new snapshot right before this one file
                vers = {r["id"]: r for r in lees(db, uploads, dagen, nu, profiel, pogingen, wacht)[0]}
            except Exception as e:   # not sure any more: remove nothing further
                mislukt += len(over) - nr
                stuk = {"hercontrole_fout": type(e).__name__}
                break
            rij = vers.get(kandidaat["id"])
            if rij is None:
                behouden += 1
                continue
            try:   # disk first: if that fails the row stays and the next run tries again, so nothing is orphaned
                Path(rij["path"]).unlink(missing_ok=True)
            except OSError:
                mislukt += 1
                continue
            if rij["id"] in wis([rij["id"]]):
                verwijderd += 1
            else:
                mislukt += 1
    return (1 if mislukt else 0), {"dagen": dagen, "droog": droog, "profiel": profiel, **t, "alsnog_behouden": behouden,
                                   "verwijderd": verwijderd, "mislukt": mislukt, **stuk}


def main(env=os.environ, nu=None, wis=wis_rijen):
    logging.disable(logging.CRITICAL)   # library log lines can carry a path, and with it a file name
    try:
        rc, uit = draai(env, nu, wis)
    except Geweigerd as e:
        rc, uit = 2, {"geweigerd": str(e)}
    except NietTeOpenen:
        rc, uit = 4, {"niet_geopend": "de app houdt de database nu niet open, de volgende run probeert het opnieuw"}
    except Exception as e:   # the class only: a message can hold ids or names
        rc, uit = 3, {"fout": type(e).__name__}
    regel = json.dumps({"job": "bestanden-opruimen", **uit}) + "\n"
    print(regel, end="", flush=True)
    try:
        pad = env.get("BESTANDEN_MELDING", "/dev/termination-log")
        with os.fdopen(os.open(pad, os.O_WRONLY | os.O_TRUNC), "w", encoding="utf-8") as melding:
            melding.write(regel)
    except OSError:
        pass
    return rc


if __name__ == "__main__":
    sys.exit(main())
