"""Open WebUI v0.11.4 boundary. No Hermes safety files are modified.

Source references refer to the SHA-pinned wheel files in deploy/owui-bijlagen/source.json.
"""
import asyncio
import base64
import codecs
import copy
import contextvars
import io
import json
import os
import re
import threading
import zipfile
from pathlib import Path
import urllib.error
import urllib.request

MAX_BYTES = 25 * 1024 * 1024
MAX_TEXT = 200_000
# P3-N1 (Argus, Atlas 13-12): Open WebUI's own reader costs about 2.5 GB of memory on a 9.7 MB spreadsheet. Everything that reader
# parses is capped; PDFs (school scans) and photos keep the normal limits.
MAX_OFFICE_BYTES = 5 * 1024 * 1024
# Round 6 (Atlas 13-12, P3-N1 a): a 4.86 MB xlsx unpacked to 82.9 MB, under the 5 MB cap and under OWUI's own zip guard of 100 MB. The size of
# what a zip container holds is capped as well, and so is the number of parts (declared in its own directory, which is what the readers trust).
MAX_UNPACKED_BYTES = 25 * 1024 * 1024
MAX_ZIP_ENTRIES = 10_000
EOCD = b'PK\x05\x06'            # end-of-archive record of a zip: 22 bytes plus a comment, at the very end whatever the file starts with
ZIP_STAART = 65535 + 22          # the most a zip's end record can take (comment up to 65535 bytes)
MAX_PIXELS = 50_000_000      # phone cameras (48 MP); the decompression-bomb guard stays: checked on the header, before any decode
PHOTO_MAX_SIDE = 2400        # long side of a photo sent to the vision model; qwen3-vl sees the same 4072 image tokens at 2400 and 3200 (VALIDATION.md)
MAX_PDF_PAGES = 40           # 40 scanned pages took 21.9 s through Vision plus 4 model pages (VALIDATION.md); pages beyond the deadline get a marker
FILE_WAIT_S = 240            # a chat message waits this long for a family member's file to finish processing
FILE_POLL_S = 1.0
MAX_DECODES = 2              # image decodes at once in this process (memory, Argus C3)
DECODE_SLOTS = threading.BoundedSemaphore(MAX_DECODES)
FAMILY_GROUPS = {'owui-profiel-1', 'owui-profiel-2', 'owui-profiel-3', 'owui-profiel-4'}
# tsk-2026-11-28-202 (Argus, Atlas 155206 point 1): the two team test groups, exact names only. A set, never a prefix or
# pattern: 'owui-profiel-test-x' and 'owui-profiel-2-test' are not groups of this overlay.
TEST_GROUPS = {'owui-profiel-test', 'owui-profiel-test-kind'}
GROUPS = FAMILY_GROUPS | TEST_GROUPS

UPLOAD_USER = contextvars.ContextVar('attachment_upload_user', default=None)

WAT_WERKT = "Een foto (JPEG of PNG) of een PDF tot %d pagina's werkt wel." % MAX_PDF_PAGES
MELDINGEN = {
    'heic': "Deze foto is in het iPhone-formaat HEIC en dat kan ik nog niet lezen. Maak een schermafbeelding van de foto, of kies op de iPhone bij Instellingen, Camera, Formaten 'Meest compatibel' voor nieuwe foto's.",
    'attachment_size': 'Dit bestand is te groot (meer dan 25 MB). ' + WAT_WERKT,
    'page_limit': "Deze PDF heeft te veel pagina's. Een PDF tot %d pagina's werkt wel." % MAX_PDF_PAGES,
    'vision_busy': 'Het lezen van bijlagen is nu druk. Probeer het over een minuut nog eens.',
    'vision_down': 'Het lezen van de bijlage lukt nu niet. Probeer het over een paar minuten nog eens.',
    'unreadable': 'De tekst op deze foto of pagina is niet goed te lezen. Probeer een scherpere foto met goed licht. ' + WAT_WERKT,
    'file_wait': 'Het bestand wordt nog gelezen. Wacht even en stuur je bericht daarna opnieuw.',
    'oud_office': "Dit bestand is in een oud formaat van Word, Excel of PowerPoint (zoals .doc, .xls of .ppt) en dat kan ik niet lezen. Open het bestand in Word, Excel of PowerPoint, kies 'Opslaan als' en bewaar het als .docx, .xlsx of .pptx. Upload dan dat bestand.",
    'office_size': 'Dit bestand is te groot om te lezen: voor Word, Excel, PowerPoint en vergelijkbare bestanden is de grens 5 MB. Maak het bestand kleiner of sla het op als PDF en upload dat.',
    'office_unpacked': 'Dit bestand is uitgepakt te groot om te lezen: meer dan 25 MB, of te veel onderdelen. Maak het bestand kleiner of sla het op als PDF en upload dat.',
    'file_failed': 'Het bestand kon niet worden gelezen. ' + WAT_WERKT,
}
STANDAARD_MELDING = 'Dit bestand kan ik niet lezen. ' + WAT_WERKT


class Weigering(ValueError):
    """A refusal the user can act on. args[0] is the internal code; str() and .detail are the Dutch sentence.

    Open WebUI shows HTTPException.detail from the upload route and str(e) from background processing, and replaces
    every other exception by 'Error uploading file'; this class is converted to an HTTPException where the route needs it.
    """
    def __init__(self, code):
        super().__init__(code)
        self.code = code
        self.detail = MELDINGEN.get(code, STANDAARD_MELDING)

    def __str__(self):
        return self.detail


def http_fout(error):
    from fastapi import HTTPException
    return HTTPException(status_code=400, detail=error.detail)


async def familie(user_id, db=None):
    from open_webui.models.groups import Groups
    return any(g.name in GROUPS for g in await Groups.get_groups_by_member_id(user_id, db=db))


async def scoped(user_id, db=None):
    from open_webui.models.groups import Groups
    # Explicit per-group activation keeps the image rollout itself from enabling
    # all four profiles before the canary. Global defaults are not changed/read.
    try:
        groups = await Groups.get_groups_by_member_id(user_id, db=db)
    except Exception:
        # Argus S1 (N4, second half): a lookup failure means "not activated" - no transcription, and the upload still
        # works; prepare_upload already treats the uploader as family, so storage stays sanitized.
        return False
    return any(g.name in GROUPS and ((g.permissions or {}).get('chat') or {}).get('file_upload') is True
               for g in groups)


NIEUW_ENV = 'OWUI_ATTACHMENT_NIEUW_GROEPEN'
LAYOUT_EIS = 1   # coupling rule: a described photo is only accepted from a worker whose core announces this layout version (X-Bijlage-Layout)


def nieuwe_groepen():
    """Groups that get the new attachment path (describing a photo without text, the hardened Office reader). Default: the two
    team test groups only (tsk-2026-11-28-204, Argus NO-GO for p1-3 on 30-11). Atlas widens it per environment with a comma list
    in OWUI_ATTACHMENT_NIEUW_GROEPEN, after the Argus re-check; only exact names of GROUPS count, so a typo never opens a group
    and an empty value switches the new path off for everyone."""
    raw = os.environ.get(NIEUW_ENV)
    if raw is None:
        return set(TEST_GROUPS)
    return {g.strip() for g in raw.split(',') if g.strip()} & GROUPS


async def nieuw(user_id, db=None):
    """True when this user is in the attachment scope AND in a group that gets the new path. Fails closed (False)."""
    if not await scoped(user_id, db=db):
        return False
    try:
        from open_webui.models.groups import Groups
        groups = await Groups.get_groups_by_member_id(user_id, db=db)
    except (Exception, SystemExit):   # SystemExit: open_webui.env without its secret (a bare test process)
        return False
    wanted = nieuwe_groepen()
    # L1 (Argus 30-11): the group that gives the new path must itself carry the upload right, same test as scoped(); a p1 user who
    # is also in a test group without upload rights stays on the old path.
    return any(g.name in wanted and ((g.permissions or {}).get('chat') or {}).get('file_upload') is True for g in groups)


IMAGE_SUFFIXES = {'.jpg', '.jpeg', '.png', '.webp', '.gif', '.heic', '.heif', '.tif', '.tiff', '.bmp'}
HEIF_BRANDS = {b'heic', b'heix', b'heim', b'heis', b'hevc', b'hevx', b'mif1', b'msf1'}


OLE_MAGIC = bytes.fromhex('d0cf11e0a1b11ae1')   # old binary Office/Outlook container; read from the first 8 bytes, never via olefile or Pillow


def is_ole(data):
    """OLE container by its first 8 bytes, whatever the name or extension (Argus 1-12, F3). Needs neither Pillow nor olefile."""
    return bytes(data[:8]) == OLE_MAGIC


def is_heif(data):
    """HEIC/HEIF by its container header, never by name; only used to refuse it."""
    return data[4:8] == b'ftyp' and data[8:12] in HEIF_BRANDS


def looks_like_image(data):
    if is_ole(data):
        return True   # sanitize() refuses it (without olefile Pillow does not recognise it at all)
    from PIL import Image, UnidentifiedImageError
    if is_heif(data):
        return True
    try:
        with Image.open(io.BytesIO(data)):
            return True
    except UnidentifiedImageError:
        return False
    except Exception:
        return True   # a decoder that half-recognises it (an OLE container): treated as an image here, sanitize() refuses it cleanly


def sanitize(data, filename='', max_side=None):
    """Decode pixels and create a fresh image; retain neither EXIF nor PNG text/XMP/ICC.

    storage/provider.py:65-76 writes bytes directly. Hook BEFORE this write, including
    process=false uploads and Capture's base64 -> upload_file_handler path.
    HEIC/HEIF is refused with its own sentence (no native decoder in this process). With max_side the long side is reduced to it
    (never enlarged); a photo from a phone camera (up to MAX_PIXELS) is accepted instead of refused.
    """
    if not 0 < len(data) <= MAX_BYTES:
        raise Weigering('attachment_size')
    if is_ole(data):
        raise Weigering('oud_office')   # F3: an OLE container is refused under any name, with or without olefile in the venv
    from PIL import Image, ImageOps, UnidentifiedImageError
    if is_heif(data):
        # Argus 17-11 (C1): no native HEIC parser inside the open-webui process; phase 2 is separate (Studio, sandboxed).
        raise Weigering('heic')
    try:
        raw = Image.open(io.BytesIO(data))
    except UnidentifiedImageError:
        if Path(filename).suffix.lower() in IMAGE_SUFFIXES:
            raise Weigering('invalid_image')
        return data
    except Exception:
        raise Weigering('invalid_image')
    try:
        with raw:
            if raw.width * raw.height > MAX_PIXELS or (raw.format != 'MPO' and getattr(raw, 'n_frames', 1) != 1):
                raise Weigering('image_limit')
            fmt = 'JPEG' if raw.format == 'MPO' else raw.format
            raw.seek(0)
            if fmt not in {'JPEG', 'PNG', 'WEBP', 'GIF', 'TIFF', 'BMP'}:
                raise Weigering('image_format')
            with DECODE_SLOTS:   # Argus 17-11 (C3): a 50 MP decode peaks at 590 to 760 MiB; at most MAX_DECODES at once
                if max_side and fmt == 'JPEG':
                    raw.draft('RGB', (max_side, max_side))   # the decoder itself skips to 1/2, 1/4, 1/8: far less memory for 48 MP
                image = ImageOps.exif_transpose(raw).convert('RGB')
                if max_side:
                    image.thumbnail((max_side, max_side), Image.LANCZOS)
                clean = Image.new('RGB', image.size)
                clean.paste(image)
                del image
                out = io.BytesIO()
                clean.save(out, format=fmt, **({'quality': 90} if fmt == 'JPEG' else {}))
    except Weigering:
        raise
    except Exception:   # a decoder that crashes on a file it half-recognises (an OLE container read as an image): a refusal, never a 500
        raise Weigering('invalid_image')
    return out.getvalue()


WORKER_REASONS = {'page_limit', 'unreadable', 'invalid_image', 'image_limit', 'image_format', 'heic', 'attachment_size', 'oud_office'}


def worker_reason(error):
    """The worker's refusal code. It travels in the X-Bijlage-Reden header and in the JSON body, never in the HTTP reason
    phrase: Caddy rewrites that (Argus 17-11, C2). 503 is the busy queue. Anything else is 'vision_down'."""
    if error.code == 503:
        return 'vision_busy'
    code = (error.headers.get('X-Bijlage-Reden') if error.headers else None) or ''
    if not code:
        try:
            code = json.loads(error.read(2048)).get('reden', '')
        except Exception:
            code = ''
    return code if isinstance(code, str) and code in WORKER_REASONS else 'vision_down'


def layout_versie(response):
    """The layout version the worker announced (X-Bijlage-Layout); 0 when absent, malformed, not a plain non-negative integer, or
    announced more than once with different values (Codex: the lowest of repeated headers counts, never the first)."""
    try:
        kop = response.headers
        waarden = kop.get_all('X-Bijlage-Layout') if hasattr(kop, 'get_all') else [kop.get('X-Bijlage-Layout')]
    except Exception:
        return 0
    if not isinstance(waarden, (list, tuple)) or not waarden or not all(isinstance(w, str) and w.isascii() and w.isdigit() and len(w) < 6 for w in waarden):
        return 0
    return min(int(w) for w in waarden)


def vision(data, beschrijf=False):
    """Explicit backend setting; no automatic cloud fallback or arbitrary image URL fetch.

    local-studio speaks the authenticated transcription service in server.py, which
    uses StudioReader and its existing vision.lock. It is the ONLY backend (Argus C2, chg-2026-10-20-010): any other
    value raises, so a cloud OCR path for children's photos needs a code change and its own review, never a setting.
    The worker sits behind the Studio's Caddy on 443, so the URL must be https (Argus C3).
    """
    backend = os.environ.get('OWUI_ATTACHMENT_VISION_BACKEND', 'local-studio')
    if backend != 'local-studio':
        raise ValueError('vision_backend')
    url = os.environ['OWUI_ATTACHMENT_VISION_URL']
    token = os.environ['OWUI_ATTACHMENT_VISION_TOKEN']
    if not token or not url.startswith('https://'):
        raise ValueError('vision_config')
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            raise ValueError('vision_redirect')
    http = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    # The worker describes a photo without text only when this request says so (Atlas 30-11: no per-user switch, the worker has no
    # user identity). Absent or anything but 'ja' = refuse such a photo, as before.
    req = urllib.request.Request(url, data=data, headers={'Authorization': 'Bearer ' + token,
                                                        'Content-Type': 'application/octet-stream',
                                                        'X-Bijlage-Beschrijf': 'ja' if beschrijf else 'nee'})
    try:
        with http.open(req, timeout=300) as response:   # Argus C3/R1: 20 pages x ~11.5 s fits, still under 600
            result = json.loads(response.read(MAX_TEXT * 6 + 1024))
            layout = layout_versie(response)
    except urllib.error.HTTPError as error:
        raise Weigering(worker_reason(error))
    except OSError:   # connection refused, reset, timeout
        raise Weigering('vision_down')
    if beschrijf and layout < LAYOUT_EIS:
        # Old core (a revert) with the new helper would judge a photo by counts alone: a board of words could pass as a document. Fail closed.
        raise Weigering('vision_down')
    text = result.get('text')
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        raise ValueError('vision_incomplete')
    return text


DOC_SUFFIXES = {'.docx', '.docm', '.dotx', '.xlsx', '.xlsm', '.xltx', '.xlsb', '.pptx', '.pptm', '.doc', '.xls', '.ppt', '.odt', '.ods', '.odp',
                '.epub', '.csv', '.tsv', '.txt', '.md', '.rst', '.html', '.htm', '.xml', '.json', '.rtf', '.msg', '.eml'}
AV_SUFFIXES = {'.mp3', '.m4a', '.wav', '.ogg', '.oga', '.opus', '.flac', '.aac', '.mp4', '.m4v', '.mov', '.webm', '.mpeg', '.mpga'}


def zip_einde(staart):
    """True when the tail of a file holds the end-of-archive signature anywhere in the last 64 KB (what zipfile searches). Only a cheap hint for
    files over the 5 MB cap (they are refused as Office when it is there); being wider than zipfile only costs a refusal of a file no reader could
    open. N6-1b (16-12): no plausibility filter on the offsets, zipfile compensates for shifted ones; the verdict on a file up to the cap is zipfile's."""
    return EOCD in bytes(staart[-ZIP_STAART:])


def uitgepakt_te_groot(data):
    """What the readers would unpack: every upload up to the cap is opened by zipfile itself (cheap: only the directory is read, nothing is
    unpacked) and its parts and summed unpacked sizes are counted from what zipfile reports, against MAX_UNPACKED_BYTES and MAX_ZIP_ENTRIES.
    BadZipFile: not a zip for this check, no reader opens it either (False). Any other exception on something that looks like an Office file
    (zip start, OLE, or an end record signature in the tail) fails closed (True); on other bytes it is not a zip (False)."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            delen = z.infolist()
        return len(delen) > MAX_ZIP_ENTRIES or sum(d.file_size for d in delen) > MAX_UNPACKED_BYTES
    except zipfile.BadZipFile:
        return False
    except BaseException as fout:
        if isinstance(fout, (KeyboardInterrupt, SystemExit)):
            raise
        return data[:4] == b'PK\x03\x04' or is_ole(data) or zip_einde(data[-ZIP_STAART:])


# Open WebUI picks its reader by the content type the upload names (and by the extension); these are its own readers.
OFFICE_TYPES = ('application/vnd.', 'application/msword', 'application/zip', 'application/x-zip', 'application/epub', 'application/rtf', 'text/')


def eigen_lezer(data, filename='', content_type='', staart=None, totaal=None):
    """True when Open WebUI's own document reader would parse this file. Zip and old Office containers count under any name, a document
    extension counts whatever the upload claims to be (the reader is chosen by name), a claimed content type alone never exempts."""
    if data[:4] == b'PK\x03\x04' or is_ole(data) or zip_einde(data[-ZIP_STAART:] if staart is None else staart):
        return True
    if str(content_type or '').lower().startswith(OFFICE_TYPES):
        return True                                            # round 6 b: an Office type is the own reader, whatever the first bytes say
    suffix = Path(filename or '').suffix.lower()
    if suffix in DOC_SUFFIXES:
        return True
    if suffix in IMAGE_SUFFIXES or is_heif(data) or data[:3] == b'\xff\xd8\xff' or data[:4] in (b'\x89PNG', b'GIF8', b'II*\x00', b'MM\x00*') \
            or data[:2] == b'BM' or (data[:4] == b'RIFF' and data[8:12] == b'WEBP'):
        return False                                           # sanitize() decodes or refuses these
    if suffix == '.pdf' or (not suffix and data[:5] == b'%PDF-'):
        return False
    return not (suffix in AV_SUFFIXES and str(content_type or '').lower().startswith(('audio/', 'video/')))


async def prepare_upload(file, user, metadata):
    """Image -> plain text before OWUI stores anything; documents use OWUI extraction.

    routers/files.py:127-195 extracts documents; :374-416 stores raw bytes first.
    Replace image uploads for the four profiles with transcription .txt, so both
    new uploads and Attach Files use document context rather than Hermes file parts.
    """
    UPLOAD_USER.set(None)
    try:
        fam = await familie(user.id)
    except Exception:
        # Argus N4: a group lookup failure must not break every upload; treat the user as family, so the storage
        # wrapper sanitizes (privacy-safe) and non-family uploads still work apart from the image edge cases.
        fam = True
    if fam:
        UPLOAD_USER.set(user.id)
        # P3-N1: before anything parses it, for every group member (also those still on the old path).
        head = await file.read(MAX_OFFICE_BYTES + 1)
        staart, totaal = head[-ZIP_STAART:], len(head)
        while totaal > MAX_OFFICE_BYTES:                       # over the cap: read on in blocks, only the end of the file is kept (the zip's end record)
            blok = await file.read(1 << 20)
            if not blok:
                break
            totaal += len(blok)
            staart = (staart + blok)[-ZIP_STAART:]
        await file.seek(0)
        if totaal > MAX_OFFICE_BYTES and eigen_lezer(head, file.filename, getattr(file, 'content_type', ''), staart, totaal):
            raise http_fout(Weigering('office_size'))
        if totaal <= MAX_OFFICE_BYTES and uitgepakt_te_groot(head):
            raise http_fout(Weigering('office_unpacked'))
    if not await scoped(user.id):
        return
    beschrijf = {'beschrijf': True} if await nieuw(user.id) else {}
    data = await file.read(MAX_BYTES + 1)
    try:
        if is_heif(data):
            # tsk-2026-11-28-204: an iPhone photo goes to the Studio worker UNPARSED (no HEIC decoder in this process, Argus 17-11 C1);
            # the worker converts it in a sandbox, strips EXIF and location like any other photo, and reads it. Nothing is stored here.
            if not 0 < len(data) <= MAX_BYTES:
                raise Weigering('attachment_size')
            clean = data
        else:
            clean = await asyncio.to_thread(sanitize, data, file.filename or '', PHOTO_MAX_SIDE)
        if not looks_like_image(clean):
            await file.seek(0)
            return
        text = await asyncio.to_thread(vision, clean, **beschrijf)
    except Weigering as error:
        raise http_fout(error)
    file.file = io.BytesIO(text.encode())
    file.filename = Path(file.filename or 'capture').stem + '.txt'
    # Starlette UploadFile.content_type is derived from immutable Headers.
    from starlette.datastructures import Headers
    file.headers = Headers({'content-type': 'text/plain'})
    file.size = len(text.encode())
    metadata.pop('file_hash', None)
    return True


def text_only(messages, read_image=None, beschrijf=False):
    """Flatten multimodal parts into user text; reject every unknown/file part.

    utils/middleware.py:2457-2484 restores DB image parts on replay, and
    :3237-3240 applies retrieved sources. Run AFTER both, before gateway send.
    No attachment content is moved to system: Hermes' pre_llm_call gezin hook
    sees the transcription as user text through its live keyword layer.
    """
    read_image = read_image or ((lambda data: vision(data, beschrijf=True)) if beschrijf else vision)
    result = copy.deepcopy(messages)
    for message in result:
        content = message.get('content')
        if isinstance(content, list):
            parts = []
            for part in content:
                if part.get('type') == 'text' and isinstance(part.get('text'), str):
                    parts.append(part['text'])
                elif part.get('type') == 'image_url':
                    url = part.get('image_url', {})
                    url = url.get('url', '') if isinstance(url, dict) else url
                    if not isinstance(url, str) or not url.startswith('data:image/') or ';base64,' not in url:
                        raise ValueError('image_must_be_resolved')
                    if len(url) > MAX_BYTES * 4 // 3 + 256:
                        raise ValueError('attachment_size')
                    data = base64.b64decode(url.split(',', 1)[1], validate=True)
                    parts.append('Bijlage (brontekst):\n' + read_image(sanitize(data, '', PHOTO_MAX_SIDE)))
                else:
                    raise ValueError('unsupported_attachment_part')
            message['content'] = '\n\n'.join(parts)
        if not isinstance(message.get('content'), (str, type(None))):
            raise ValueError('unsupported_content')
        if len(message.get('content') or '') > MAX_TEXT:
            raise ValueError('attachment_text_limit')
        message.pop('files', None)
    return result


async def finish_payload(request, form_data, user):
    if await scoped(user.id):
        form_data['messages'] = await asyncio.to_thread(text_only, form_data['messages'], None, await nieuw(user.id))
        form_data.pop('files', None)
        # A site RAG template must not silently omit the uploaded document body.
        extracted = getattr(request.state, 'attachment_text', [])
        last = next((m for m in reversed(form_data['messages']) if m.get('role') == 'user'), None)
        if extracted and last is None:
            raise ValueError('user_message_missing')
        for text in extracted:
            if text not in (last.get('content') or ''):
                last['content'] = (last.get('content') or '') + '\n\nBijlage (brontekst):\n' + text
        if last and len(last.get('content') or '') > MAX_TEXT:
            raise ValueError('attachment_text_limit')
    return form_data


async def ready_file(Files, file_id, user_id, deadline=None):
    """The file record of a family member's attachment, once its processing has finished.

    The browser sends the chat message as soon as the upload call returns, while a PDF or a photo is still being read
    (Atlas 17-11: 3 x 400 file_not_ready_or_not_owned in 4 days, status poll only 3 times). The message now waits for
    it here, up to FILE_WAIT_S, which stays inside the worker's own queue limit; a failed file ends the wait at once.
    """
    loop = asyncio.get_running_loop()
    deadline = deadline or loop.time() + FILE_WAIT_S   # one budget per chat message, shared by all its files

    async def poll():
        while True:
            f = await Files.get_file_by_id(file_id)
            if not f or f.user_id != user_id:
                raise ValueError('file_not_ready_or_not_owned')
            status = (f.data or {}).get('status')
            if status == 'completed':
                return f
            if status == 'failed':
                raise Weigering('file_failed')
            await asyncio.sleep(FILE_POLL_S)
    try:   # the limit covers a stalled database lookup too
        return await asyncio.wait_for(poll(), max(deadline - loop.time(), 0.001))
    except asyncio.TimeoutError:
        raise Weigering('file_wait')


async def prepare_payload(request, form_data, metadata, user):
    if not await scoped(user.id):
        return
    request.state.attachment_user_context = True
    deadline = asyncio.get_running_loop().time() + FILE_WAIT_S
    # Force legacy per request, even if the client overrides saved model params.
    # middleware.py:2606-2628 and :2811: native only offers knowledge as tools.
    metadata.setdefault('params', {})['function_calling'] = 'legacy'
    from open_webui.models.files import Files
    from open_webui.models.knowledge import Knowledges
    remaining, extracted = [], []
    for item in metadata.get('files') or []:
        if item.get('type') == 'collection':
            kb = await Knowledges.get_knowledge_by_id(item.get('id'))
            if not kb or kb.user_id != user.id:
                raise ValueError('knowledge_owner_only')
        elif item.get('type') == 'file':
            f = await ready_file(Files, item.get('id'), user.id, deadline)
            # Do not trust client-supplied file.data.content; retrieval/utils.py:1507.
            item.pop('file', None)
            item['context'] = 'full'
            if not (f.data or {}).get('content', '').strip():
                raise ValueError('file_extraction_empty')
            extracted.append((f.data or {})['content'])
            continue
        remaining.append(item)
    metadata['files'] = remaining
    request.state.attachment_text = extracted
    # Resolve only OWUI-owned image URLs through its permission-checked resolver.
    from open_webui.utils.files import get_image_base64_from_url
    for message in form_data.get('messages', []):
        if isinstance(message.get('content'), list):
            for part in message['content']:
                if part.get('type') == 'image_url':
                    url = part.get('image_url', {})
                    url = url.get('url', '') if isinstance(url, dict) else url
                    if not url.startswith('data:image/'):
                        import re
                        if not re.fullmatch(r'/api/v1/files/[A-Za-z0-9-]+/content', url):
                            raise ValueError('external_image_denied')
                        # The browser may retain image type after the upload was
                        # converted to .txt. Resolve that transcription as text.
                        saved = await Files.get_file_by_id(url.split('/')[-2])
                        if not saved or saved.user_id != user.id:
                            raise ValueError('image_not_owned')
                        if (saved.data or {}).get('status') == 'completed' and saved.filename.endswith('.txt'):
                            content = (saved.data or {}).get('content', '')
                            if not content.strip():
                                raise ValueError('image_extraction_empty')
                            part.clear()
                            part.update(type='text', text='Bijlage (brontekst):\n' + content)
                            continue
                        url = await get_image_base64_from_url(url, user=user)
                        if not url:
                            raise ValueError('image_not_accessible')
                        part['image_url'] = {'url': url}
    # DB replay preserves attachment references, not our transient enriched text.
    # Rehydrate owned documents before discarding the transport-only files field.
    replay = []
    for index, message in enumerate(form_data.get('messages', [])):
        if message.get('role') != 'user':
            continue
        for item in message.get('files') or []:
            if item.get('type') != 'file':
                continue
            try:
                saved = await ready_file(Files, item.get('id'), user.id, deadline)
            except ValueError as error:
                if isinstance(error, Weigering):
                    raise
                raise ValueError('replay_file_not_ready_or_not_owned')
            text = (saved.data or {}).get('content', '')
            if not text.strip():
                raise ValueError('replay_file_extraction_empty')
            replay.append((index, text))
    form_data['messages'] = await asyncio.to_thread(text_only, form_data['messages'], None, await nieuw(user.id))
    last_user = next((i for i in reversed(range(len(form_data['messages'])))
                      if form_data['messages'][i].get('role') == 'user'), None)
    for index, text in replay:
        message = form_data['messages'][index]
        if text not in (message.get('content') or ''):
            message['content'] = (message.get('content') or '') + '\n\nBijlage (brontekst):\n' + text
        if len(message['content']) > MAX_TEXT:
            raise ValueError('attachment_text_limit')
        if index == last_user and text not in extracted:
            extracted.append(text)
    if extracted:
        last = next((m for m in reversed(form_data['messages']) if m.get('role') == 'user'), None)
        if last is None:
            raise ValueError('user_message_missing')
        missing = [text for text in extracted if text not in (last.get('content') or '')]
        if missing:
            last['content'] = (last.get('content') or '') + '\n\nBijlagen (brontekst):\n' + '\n\n'.join(missing)
        if len(last['content']) > MAX_TEXT:
            raise ValueError('attachment_text_limit')


def wrap_storage(storage):
    """Cover all storage providers and base64/capture uploads, before durable write."""
    original = storage.upload_file
    def upload(file, filename, tags):
        user_id = UPLOAD_USER.get()
        if user_id is None or user_id != tags.get('OpenWebUI-User-Id'):
            return original(file, filename, tags)
        start = file.tell()
        data = file.read(MAX_BYTES + 1)
        try:
            if not looks_like_image(data):
                if Path(filename).suffix.lower() in IMAGE_SUFFIXES:
                    raise Weigering('invalid_image')
                # Leave document storage/size policy unchanged.
                file.seek(start)
                return original(file, filename, tags)
            return original(io.BytesIO(sanitize(data, filename)), filename, tags)
        except Weigering as error:
            raise http_fout(error)
    storage.upload_file = upload
    return storage


# ---- Excel and PowerPoint as attachment (tsk-2026-11-28-204) ----
# Measured 28 Nov on Open WebUI 0.11.4 without `unstructured`: the fallback readers drop the TABLES and the SPEAKER NOTES of a
# presentation, read the first row of a sheet as column names (a sheet without header loses its first line to "Unnamed"), and put a
# 50,000 row sheet into the message until the 200,000 character limit breaks the chat. These two readers keep the structure (rows as
# "a | b | c", tables as rows, notes), skip hidden sheets, and stop at a limit with a marker line instead of failing.
XLSX_MAX_ROWS = 500        # rows read per sheet
XLSX_MAX_COLS = 100        # columns read per row
XLSX_MAX_CELLS = 100_000   # cells looked at per file (empty ones too)
ZIP_MAX_ENTRIES = 3000
ZIP_MAX_TOTAL = 50 * 1024 * 1024       # uncompressed, all parts together (Argus 28-11: <= 50 MB)
ZIP_MAX_PART = 20 * 1024 * 1024        # uncompressed, one part (Argus 30-11: <= 20 MB)
MAX_OFFICE_PARSES = 2                  # office parses at once in this process (memory, Argus 28-11)
OFFICE_SLOTS = threading.BoundedSemaphore(MAX_OFFICE_PARSES)
OFFICE_WAIT = 30                       # seconds a parse waits for a slot; then the file is refused (no thread waits for ever)
ZIP_MAX_RATIO = 250                    # a part that expands more than this (and is over 1 MB) is a zip bomb
XLSX_MAX_SCAN = 20_000     # rows looked at per sheet (empty rows count), against a sheet that declares a million empty rows
OFFICE_MAX_CHARS = MAX_TEXT - 30_000   # room left for the question and the heading, like join_pages in the worker
PPTX_MAX_SLIDES = 200


def _cel(value):
    import datetime
    if value is None:
        return ''
    if isinstance(value, datetime.datetime):
        return value.date().isoformat() if value.time() == datetime.time(0) else value.isoformat(sep=' ', timespec='minutes')
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, float):
        return ('%.10g' % value)
    return str(value).replace('\r', ' ').replace('\n', ' ').strip()


def _dtd_patronen():
    out = []
    for text in ('<!DOCTYPE', '<!ENTITY'):
        for enc in ('utf-16-le', 'utf-16-be', 'utf-32-le', 'utf-32-be', 'cp037', 'cp500', 'cp1140'):
            out.append(text.encode(enc))        # EBCDIC is case sensitive, the others are looked up in the lowered window
    return out


_DTD_ASCII = (b'<!doctype', b'<!entity')
_DTD_ANDERE = _dtd_patronen()
_DTD_TAIL = max(len(p) for p in _DTD_ANDERE) - 1


def _heeft_dtd(window):
    """True when the bytes hold a DOCTYPE or ENTITY declaration in UTF-8/ASCII, UTF-16/32 (either order, with or without BOM,
    any alignment) or an EBCDIC code page. ASCII range is matched case insensitively (stricter than XML, on purpose)."""
    low = window.lower()
    for p in _DTD_ASCII:
        if p in low:
            return True
    for p in _DTD_ANDERE:
        if p in low or p in window:
            return True
    return False


def _lijkt_xml(eerste):
    """Could an XML parser take this part? A document starts (after an optional BOM and white space, in any width) with '<', or
    with the EBCDIC signature. Genuine binary parts (printer settings embed the text '<!DOCTYPE' inside a blob) fail this
    and are not scanned for a DTD; a part that is only white space in its first MB counts as XML."""
    for bom in (b'\xef\xbb\xbf', b'\xff\xfe', b'\xfe\xff'):
        if eerste.startswith(bom):
            eerste = eerste[len(bom):]
            break
    if eerste.startswith(b'\x4c\x6f\xa7\x94'):
        return True
    rest = eerste.lstrip(b' \t\r\n\x00')
    return not rest or rest[:1] == b'<'


TOEGESTANE_CODERINGEN = {'utf-8', 'utf8', 'utf-16', 'utf16', 'utf-16le', 'utf-16be'}


def _geen_utf32_of_ebcdic(eerste):
    """UTF-32 (BOM or the first '<') and the EBCDIC signature are refused for every part, XML-looking or not."""
    kop = eerste[:4]
    if kop in (b'\xff\xfe\x00\x00', b'\x00\x00\xfe\xff', b'<\x00\x00\x00', b'\x00\x00\x00<') or kop == b'\x4c\x6f\xa7\x94':
        raise Weigering('file_failed')


def _codering(eerste):
    """The codec an XML part must be read with, or Weigering (Argus 30-11, G1): only UTF-8 and UTF-16 are accepted. UTF-32, EBCDIC,
    a UTF-8 part with NUL bytes, and an XML declaration that names another encoding (UTF-7, latin-1 ...) are refused, so no parser
    ever chooses a codec we did not scan in."""
    _geen_utf32_of_ebcdic(eerste)
    if eerste.startswith(b'\xef\xbb\xbf'):
        codec, body = 'utf-8', eerste[3:]
    elif eerste.startswith((b'\xff\xfe', b'\xfe\xff')):
        codec, body = 'utf-16', eerste[2:]
    elif eerste[:2] == b'<\x00':
        codec, body = 'utf-16-le', eerste
    elif eerste[:2] == b'\x00<':
        codec, body = 'utf-16-be', eerste
    else:
        codec, body = 'utf-8', eerste
        if b'\x00' in body and body.strip(b' \t\r\n\x00'):
            raise Weigering('file_failed')
    kopregel = body[:300].decode(codec if codec != 'utf-16' else ('utf-16-le' if eerste[:2] == b'\xff\xfe' else 'utf-16-be'), 'ignore')
    gevonden = re.match(r'\s*<\?xml[^>]*?encoding\s*=\s*["\']([^"\']+)["\']', kopregel)
    if gevonden and gevonden.group(1).strip().lower() not in TOEGESTANE_CODERINGEN:
        raise Weigering('file_failed')
    return codec


def office_veilig_actief():
    """Office readers only run with defusedxml installed and active in openpyxl; otherwise every office file is refused."""
    try:
        import defusedxml  # noqa: F401
        import openpyxl.xml
        return bool(openpyxl.xml.DEFUSEDXML)
    except Exception:
        return False


def zip_veilig(path):
    """An .xlsx or .pptx is a zip: look at its table of contents before anything opens it (entries, uncompressed sizes, ratio).
    Raises Weigering('file_failed') for a container that would expand beyond what a family attachment ever needs."""
    import zipfile
    try:
        with zipfile.ZipFile(path) as z:
            parts = z.infolist()
            if len(parts) > ZIP_MAX_ENTRIES:
                raise Weigering('file_failed')
            total = 0
            for part in parts:
                total += part.file_size
                if part.file_size > ZIP_MAX_PART or total > ZIP_MAX_TOTAL:
                    raise Weigering('file_failed')
                if part.file_size > 1_000_000 and part.file_size > ZIP_MAX_RATIO * max(part.compress_size, 1):
                    raise Weigering('file_failed')
            # entity expansion (billion laughs): an office part never declares a DTD or entities. Every WHOLE part is scanned,
            # whatever its name, in every encoding an XML parser may read, counting the bytes actually read (headers can lie).
            gelezen_totaal = 0
            for part in parts:
                if part.is_dir():
                    continue
                gelezen = 0
                tail, xml, decoder = b'', None, None
                with z.open(part) as stream:
                    while True:
                        chunk = stream.read(1024 * 1024)
                        if not chunk:
                            break
                        gelezen += len(chunk)
                        gelezen_totaal += len(chunk)
                        if gelezen > ZIP_MAX_PART or gelezen_totaal > ZIP_MAX_TOTAL:
                            raise Weigering('file_failed')
                        if xml is None:
                            _geen_utf32_of_ebcdic(chunk)
                            xml = _lijkt_xml(chunk)
                            if xml:
                                decoder = codecs.getincrementaldecoder(_codering(chunk))('strict')
                        if not xml:
                            continue
                        window = tail + chunk
                        if _heeft_dtd(window):
                            raise Weigering('file_failed')
                        tail = window[-_DTD_TAIL:]
                        try:
                            decoder.decode(chunk)   # a part that is not valid UTF-8/UTF-16 is refused (G1)
                        except UnicodeDecodeError:
                            raise Weigering('file_failed')
                if decoder is not None:
                    try:
                        decoder.decode(b'', final=True)
                    except UnicodeDecodeError:
                        raise Weigering('file_failed')
    except zipfile.BadZipFile as error:
        raise Weigering('file_failed') from error


def xlsx_text(path):
    """Visible sheets as text: 'Blad: naam' then one line per non-empty row, cells joined with ' | '."""
    import openpyxl
    bron = open(path, 'rb')   # a file object: openpyxl otherwise judges the stored file by its extension
    wb = openpyxl.load_workbook(bron, read_only=True, data_only=True)
    try:
        out, size, hidden, cells = [], 0, [], 0
        for ws in wb.worksheets:
            if getattr(ws, 'sheet_state', 'visible') != 'visible':
                hidden.append(ws.title)
                continue
            out.append('Blad: ' + ws.title)
            rows = 0
            for scanned, row in enumerate(ws.iter_rows(max_col=XLSX_MAX_COLS, values_only=True), 1):
                cellen = [_cel(v) for v in row[:XLSX_MAX_COLS]]
                cells += len(cellen)
                if cells > XLSX_MAX_CELLS:
                    out.append('[verder niet gelezen, het bestand heeft te veel cellen]')
                    return '\n'.join(out)
                while cellen and not cellen[-1]:
                    cellen.pop()
                if cellen:
                    rows += 1
                    if rows > XLSX_MAX_ROWS:
                        out.append('[blad %s: verder niet gelezen, meer dan %d rijen]' % (ws.title, XLSX_MAX_ROWS))
                        break
                    line = ' | '.join(cellen)
                    size += len(line) + 1
                    if size > OFFICE_MAX_CHARS:
                        out.append('[verder niet gelezen, het bestand is te lang]')
                        return '\n'.join(out)
                    out.append(line)
                if scanned >= XLSX_MAX_SCAN:
                    out.append('[blad %s: verder niet gelezen]' % ws.title)
                    break
        if hidden:
            out.append('[verborgen bladen niet gelezen: %s]' % ', '.join(hidden))
        return '\n'.join(out)
    finally:
        wb.close()
        bron.close()


def _pptx_shapes(shapes, depth=0):
    for shape in shapes:
        if getattr(shape, 'shape_type', None) == 6 and depth < 5:   # a group of shapes
            yield from _pptx_shapes(shape.shapes, depth + 1)
        else:
            yield shape


def pptx_text(path):
    """Slides as text: 'Dia n: title', then text, tables as rows and the speaker notes ('Notities: ...')."""
    from pptx import Presentation
    prs = Presentation(path)
    out, size = [], 0
    for number, slide in enumerate(prs.slides, 1):
        if number > PPTX_MAX_SLIDES:
            out.append('[verder niet gelezen, meer dan %d dia\'s]' % PPTX_MAX_SLIDES)
            break
        title = slide.shapes.title
        titel = title.text_frame.text.strip() if title is not None and title.has_text_frame else ''
        part = ['Dia %d: %s' % (number, titel) if titel else 'Dia %d:' % number]
        for shape in _pptx_shapes(slide.shapes):
            if shape is title:
                continue
            if getattr(shape, 'has_table', False) and shape.has_table:
                for row in shape.table.rows:
                    cells = [c.text.replace('\n', ' ').strip() for c in row.cells]
                    if any(cells):
                        part.append(' | '.join(cells))
            elif getattr(shape, 'has_text_frame', False) and shape.has_text_frame:
                for paragraph in shape.text_frame.paragraphs:
                    text = ''.join(r.text for r in paragraph.runs).strip() or paragraph.text.strip()
                    if text:
                        part.append(('  ' * min(paragraph.level, 3)) + text)
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text.strip() if slide.notes_slide.notes_text_frame is not None else ''
            if notes:
                part.append('Notities: ' + notes.replace('\n', ' '))
        block = '\n'.join(part)
        size += len(block) + 1
        if size > OFFICE_MAX_CHARS:
            out.append('[verder niet gelezen, het bestand is te lang]')
            break
        out.append(block)
    return '\n'.join(out)


def _gelimiteerd(reader, path):
    if not OFFICE_SLOTS.acquire(timeout=OFFICE_WAIT):   # at most MAX_OFFICE_PARSES parses at once, and nobody waits for ever
        raise Weigering('file_wait')
    try:
        return reader(path)
    finally:
        OFFICE_SLOTS.release()


OFFICE_OUD_EXT = {'.xls', '.ppt', '.xlt', '.pps', '.pot', '.xlm', '.xla'}
OFFICE_EXT = OFFICE_OUD_EXT | {'.xlsx', '.xlsm', '.xlsb', '.xltx', '.xltm', '.pptx', '.pptm', '.ppsx', '.ppsm', '.potx', '.potm'}
OFFICE_OUD_CT = {'application/vnd.ms-excel', 'application/vnd.ms-powerpoint', 'application/msexcel', 'application/mspowerpoint'}
OFFICE_CT = OFFICE_OUD_CT | {'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                             'application/vnd.openxmlformats-officedocument.spreadsheetml.template',
                             'application/vnd.ms-excel.sheet.macroenabled.12', 'application/vnd.ms-excel.sheet.binary.macroenabled.12',
                             'application/vnd.openxmlformats-officedocument.presentationml.presentation',
                             'application/vnd.openxmlformats-officedocument.presentationml.slideshow',
                             'application/vnd.ms-powerpoint.presentation.macroenabled.12'}


def _zip_aantal(f, grootte):
    """Entry count from the zip's end record, read without opening the archive; None when there is no zip end record."""
    f.seek(max(0, grootte - 65557))
    staart = f.read()
    i = staart.rfind(b'PK\x05\x06')
    if i < 0 or len(staart) < i + 22:
        return None
    return int.from_bytes(staart[i + 10:i + 12], 'little')


def office_soort(file, path):
    """'xlsx', 'pptx' or None, decided by the CONTENTS (Argus 30-11, N2), never by the extension alone. The extension and the content
    type only say what the sender claims: a claimed Office file that is not a readable xlsx/pptx container is refused (Weigering),
    the old binary formats (.xls, .ppt, or an OLE container) are refused, and a container with xl/workbook.xml or
    ppt/presentation.xml is read by this reader under any name. Anything else is None (Open WebUI's own reader). A path that
    does not exist is None."""
    import zipfile
    suffix = Path(getattr(file, 'filename', '') or '').suffix.lower()
    meta = getattr(file, 'meta', None) or {}
    ctype = str(meta.get('content_type') or '').split(';')[0].strip().lower()
    beweerd = suffix in OFFICE_EXT or ctype in OFFICE_CT
    oud = suffix in OFFICE_OUD_EXT or ctype in OFFICE_OUD_CT
    try:
        with open(path, 'rb') as f:
            kop = f.read(8)
            grootte = os.fstat(f.fileno()).st_size
            aantal = _zip_aantal(f, grootte) if kop.startswith(b'PK') else None
    except OSError:
        if beweerd or oud:
            raise Weigering('file_failed')   # Codex 5: an unreadable header of a claimed Office file is a refusal, not a pass
        return None   # ole_weren refuses the unreadable file on the new path
    if oud or (beweerd and kop.startswith(OLE_MAGIC)):
        raise Weigering('oud_office')       # .xls/.ppt: Open WebUI's reader needs far more memory for them (851 MB measured)
    if not kop.startswith(b'PK') or aantal is None:
        if beweerd:
            raise Weigering('file_failed')
        return None
    if aantal > ZIP_MAX_ENTRIES or aantal == 0xFFFF:
        if beweerd:
            raise Weigering('file_failed')
        return None
    try:
        with zipfile.ZipFile(path) as z:
            namen = set(z.namelist())
    except (zipfile.BadZipFile, OSError):
        if beweerd:
            raise Weigering('file_failed')
        return None
    xlsx, pptx = 'xl/workbook.xml' in namen, 'ppt/presentation.xml' in namen
    if xlsx and pptx:
        raise Weigering('file_failed')
    if xlsx or pptx:
        return 'xlsx' if xlsx else 'pptx'
    if beweerd:
        raise Weigering('file_failed')
    return None


async def office_documents(file, path):
    """Documents for an xlsx or pptx attachment (by contents, see office_soort), or None for any other file."""
    from langchain_core.documents import Document
    soort = await asyncio.to_thread(office_soort, file, path)
    if soort is None:
        return None
    if os.path.getsize(path) > MAX_BYTES:
        raise Weigering('attachment_size')
    if not office_veilig_actief():
        raise Weigering('file_failed')
    try:
        await asyncio.to_thread(zip_veilig, path)
        text = await asyncio.to_thread(_gelimiteerd, xlsx_text if soort == 'xlsx' else pptx_text, path)
    except Weigering:
        raise
    except Exception as error:
        raise Weigering('file_failed') from error
    return [Document(page_content=text, metadata={'source': file.filename})]


OLE_BINAIR_EXT = {'.doc', '.dot', '.msg', '.oft', '.pst', '.wps', '.wpd', '.vsd', '.pub', '.mpp'}
OLE_BINAIR_CT = {'application/msword', 'application/vnd.ms-outlook', 'application/vnd.ms-word.document.macroenabled.12',
                 'application/vnd.ms-word.template.macroenabled.12', 'application/vnd.ms-works', 'application/vnd.ms-publisher',
                 'application/vnd.ms-project', 'application/vnd.visio'}


def ole_weren(file, path):
    """P3 (Argus 30-11): Open WebUI's own reader takes .doc and .msg for everyone and reads old binary containers with far more memory
    than the hardened readers (851 MB measured for a .xls). On the new path a file is refused (Weigering 'oud_office') when it claims
    to be an old binary Office/Outlook format by its extension or content type, or when it is an OLE container under ANY name. The
    check reads 8 bytes. A file that is none of these is left to the own reader as before."""
    suffix = Path(getattr(file, 'filename', '') or '').suffix.lower()
    meta = getattr(file, 'meta', None) or {}
    ctype = str(meta.get('content_type') or '').split(';')[0].strip().lower()
    if suffix in OLE_BINAIR_EXT or ctype in OLE_BINAIR_CT:
        raise Weigering('oud_office')
    try:
        with open(path, 'rb') as f:
            kop = f.read(8)
    except OSError:
        raise Weigering('file_failed')   # Codex 5: a header that cannot be read is not checked, so it is not passed on to the own reader
    if kop.startswith(OLE_MAGIC):
        raise Weigering('oud_office')


async def extract_documents(request, loader_config, file, path, user, build_loader):
    """Per-user local OWUI extraction, without changing global RAG configuration.

    routers/retrieval.py:2025-2038 normally uses the global extraction engine.
    loaders/main.py:713-719 selects its PDFLoader; loaders/pdf.py:22-56 extracts
    page text. Blank/scanned pages use the same configured vision backend.
    """
    from langchain_core.documents import Document
    if await nieuw(user.id):   # the hardened Office reader: test groups only for now (Argus NO-GO for p1-3, 30-11)
        office = await office_documents(file, path)
        if office is not None:
            if not any(doc.page_content.strip() for doc in office):
                raise ValueError('file_extraction_empty')
            return office
        await asyncio.to_thread(ole_weren, file, path)   # P3: what the Office reader leaves must not reach Open WebUI's own reader as OLE
    if not await scoped(user.id):
        loader = build_loader(request, loader_config)
    else:
        from open_webui.retrieval.loaders.main import Loader
        loader = Loader(engine='', PDF_EXTRACT_IMAGES=False)
    loader.user = user
    loader.metadata = {'file_id': file.id, 'file_name': file.filename,
                       'file_content_type': file.meta.get('content_type')}
    docs = await loader.aload(file.filename, file.meta.get('content_type'), path)
    if await scoped(user.id) and Path(file.filename).suffix.lower() == '.pdf' and (
            not docs or any(not doc.page_content.strip() for doc in docs)):
        with open(path, 'rb') as stream:
            data = stream.read(MAX_BYTES + 1)
        if not 0 < len(data) <= MAX_BYTES:
            raise Weigering('attachment_size')
        try:
            from pypdf import PdfReader
            pages = len(PdfReader(io.BytesIO(data)).pages)
        except Exception:
            pages = 1   # unreadable here: the worker decides
        if pages > MAX_PDF_PAGES:
            raise Weigering('page_limit')
        text = await asyncio.to_thread(vision, data)
        docs = [Document(page_content=text, metadata={'source': file.filename})]
    if await scoped(user.id) and (not docs or not any(doc.page_content.strip() for doc in docs)):
        raise ValueError('file_extraction_empty')
    return docs
