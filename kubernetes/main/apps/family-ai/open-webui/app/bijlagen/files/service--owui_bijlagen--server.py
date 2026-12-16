"""Studio-only authenticated OCR worker. Run as python -m service.owui_bijlagen.server.

Bind address is an explicit deployment setting; Ollama itself stays on loopback.
No request/image logs, no upload persistence. Reader uses the shared vision lock.
"""
import hmac
import sys
import subprocess
import tempfile
import threading
import time
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from service.studiemateriaal.core import StudioReader, LAYOUT_BOXES_VERSION
from service.owui_bijlagen import MAX_BYTES, MAX_PDF_PAGES, MAX_PIXELS, MAX_TEXT, PHOTO_MAX_SIDE, Weigering, is_heif, sanitize

SECONDS_PER_PAGE = 2     # a page read by Apple Vision, rendering included: measured (VALIDATION.md); pages that need the model are bounded by the deadline below
CLIENT_BUDGET = 280      # Open WebUI gives up at 300 s
DEADLINE_MARGIN = 10     # the reader stops starting model pages this long before the client gives up
KEEP_ALIVE = '20m'       # the vision model stays loaded this long after a page; '0' unloads at once (the old behaviour)
OCR_MODEL = 'glm-ocr:latest'   # used for pages Apple Vision cannot read, when installed; else the vision model


SIPS = '/usr/bin/sips'
SANDBOX_EXEC = '/usr/bin/sandbox-exec'
HEIC_SECONDS = 30
HEIC_MAX_OUT = 60 * 1024 * 1024
# The converter may read the system (its frameworks), write only into its own temporary folder (plus the one scratch file sips itself
# makes in the user temp folder) and use no network at all. Measured 28 Nov on macOS: writes elsewhere and https both fail inside it.
SANDBOX_PROFILE = '(version 1)(deny default)(allow process*)(allow file-read*)(deny file-read* (subpath "/Users"))(allow mach-lookup)(allow sysctl-read)(allow iokit-open)' \
                  '(allow file-write* (subpath (param "TMP")) (regex #"^/private/var/folders/[^/]+/[^/]+/T/[^/]+$"))(allow file-read* (subpath (param "TMP")))(deny network*)'
# Reading the home folders is refused too (the worker's token file and state live there; the converter needs the system and its own folder only).
DESCRIBE_MODEL = 'qwen3-vl:8b-instruct'   # a model that answers directly: qwen3-vl:8b (thinking) spent all 500 tokens thinking and said nothing (measured 28 Nov)


def heic_aan():
    """HEIC conversion is OFF until Atlas sets OWUI_ATTACHMENT_HEIC=sandbox, after the sandbox profile has had its own review (Codex 28 Nov:
    the profile still reads most of the system; the allow-list version needs a sandbox trace on the Studio). Off = the old refusal."""
    return os.environ.get('OWUI_ATTACHMENT_HEIC', 'uit') == 'sandbox'


def heif_pixels(data):
    """Largest image size declared in the first 64 KB of a HEIF container (the 'ispe' boxes), or None. Read before any decoding, so a
    small file that declares an enormous picture is refused without the decoder ever seeing it."""
    groot, i, kop = 0, 0, data[:65536]
    while True:
        i = kop.find(b'ispe', i)
        if i < 0 or i + 16 > len(kop):
            break
        w, h = int.from_bytes(kop[i + 8:i + 12], 'big'), int.from_bytes(kop[i + 12:i + 16], 'big')
        groot = max(groot, w * h)
        i += 4
    return groot or None


def heic_naar_jpeg(data, sips=SIPS, sandbox=SANDBOX_EXEC):
    """iPhone photo (HEIC/HEIF) to JPEG bytes with macOS' own converter, here on the Studio and not in the open-webui process
    (Argus 17-11 C1: a native HEIC parser belongs in a sandboxed helper). The helper runs without network and with write access to
    one private temporary folder only, with a time and an output limit, and its output goes through sanitize() like any photo
    (pixels only: EXIF, location and profiles stay behind). Fails closed: no sandbox tool or converter means the photo is refused."""
    if not heic_aan() or not (os.path.isfile(sips) and os.path.isfile(sandbox)):
        raise Weigering('heic')
    pixels = heif_pixels(data)
    if pixels is None or pixels > MAX_PIXELS:
        raise Weigering('image_limit' if pixels else 'heic')
    with tempfile.TemporaryDirectory(prefix='bijlage-') as tmp:
        tmp = os.path.realpath(tmp)
        src, dst = os.path.join(tmp, 'in.heic'), os.path.join(tmp, 'out.jpg')
        with open(src, 'wb') as f:
            f.write(data)
        try:
            # ulimit: the converter may write at most HEIC_MAX_OUT bytes and use 40 s of CPU (a decoder gone wild is cut by the kernel)
            subprocess.run(['/bin/sh', '-c', 'ulimit -f %d; ulimit -t 40; exec "$@"' % (HEIC_MAX_OUT // 512), 'sh',
                            sandbox, '-D', 'TMP=' + tmp, '-p', SANDBOX_PROFILE, sips, '-s', 'format', 'jpeg', src, '--out', dst],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={},
                           timeout=HEIC_SECONDS, check=True)
            if not 0 < os.path.getsize(dst) <= HEIC_MAX_OUT:
                raise Weigering('heic')
            with open(dst, 'rb') as f:
                return f.read()
        except Weigering:
            raise
        except Exception:
            raise Weigering('heic')


def reason(error):
    """Refusal code for the overlay (WORKER_REASONS there). Sent in a header and in the body, not in the reason phrase."""
    code = error.args[0] if isinstance(error, ValueError) and error.args else ''
    if code == 'page_limit':
        return 'page_limit'
    if code == 'ocr_incomplete':
        return 'unreadable'
    if code == 'oud_office':
        return 'oud_office'
    if isinstance(error, Weigering) or code in ('invalid_image', 'image_limit', 'image_format', 'attachment_size'):
        return code if code in ('invalid_image', 'image_limit', 'image_format', 'heic', 'attachment_size') else 'invalid_image'
    return 'failed'


def refuse(handler, error):
    code = reason(error)
    body = json.dumps({'reden': code}).encode()
    handler.send_response(422, 'Unprocessable Entity')
    handler.send_header('X-Bijlage-Reden', code)
    handler.send_header('Content-Type', 'application/json')
    handler.send_header('Content-Length', str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


MARK_TOO_LONG = '[pagina %d: niet meer gelezen, het bestand is te lang]'
TEXT_RESERVE = 5_000     # room left in the 200,000 character message limit for the question and the attachment heading


def join_pages(pages, limit=MAX_TEXT - TEXT_RESERVE):
    """Join the page texts; when they would pass the text limit, cut on a page boundary and say from which page on
    (Argus L3/N1: 40 dense pages are about 240,000 characters). A first page that alone is too long stays an error."""
    out, size = [], 0
    for i, page in enumerate(pages):
        marker = MARK_TOO_LONG % (i + 1)
        if size + len(page) + 2 + len(marker) > limit and (i > 0 or len(page) + len(marker) > limit):
            if i == 0:
                break
            out.append(marker)
            return '\n\n'.join(out)
        out.append(page); size += len(page) + 2
    return '\n\n'.join(out)


def telregel(reader):
    """One line of counts for a described photo (T4, 16-12): how much text Vision found, whether the picture was read a second time larger and
    whether the check on that text fired. Never the text itself, never a name or a path."""
    st = getattr(reader, 'stats', None) or {}
    return 'beschrijf: ocr_tekens=%d ocr_woorden=%d opgeschaald=%d ocr_raak=%d' % tuple(int(st.get(k, 0)) for k in ('ocr_tekens', 'ocr_woorden', 'opgeschaald', 'ocr_raak'))


def ocr_tekst(reader, fout):
    """The OCR text of the gate (or of the photo-like exit) that the description must not repeat; a stand-in reader has none."""
    if len(fout.args) > 1 and isinstance(fout.args[1], str):
        return fout.args[1]
    return ''   # never the reader's shared gate_text: another request may have overwritten it; the error carries its own copy (Codex 6)


def handler(reader, token, inflight=1, waiters=3, wait_s=240):
    if not token:
        raise ValueError('missing_token')
    # Argus R1, bounded: one transcription at a time; at most `waiters` requests wait (each up to `wait_s`, below the
    # client's 300 s), anything beyond that answers 503 at once. Open WebUI processes a PDF in the background while a
    # photo is transcribed synchronously, so a strict "busy -> 503" failed a normal PDF + photo upload (canary p3,
    # 13-11). Threads stay bounded: inflight + waiters.
    slots = threading.BoundedSemaphore(inflight)
    queue = threading.BoundedSemaphore(inflight + waiters)

    class Handler(BaseHTTPRequestHandler):
        timeout = 30   # Argus C3: a slow client cannot hold a thread

        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path != '/transcribe' or not hmac.compare_digest(
                    self.headers.get('Authorization', ''), 'Bearer ' + token):
                self.send_error(403); return
            started = time.monotonic()
            if not queue.acquire(blocking=False):
                self.send_error(503, 'Busy'); return
            if not slots.acquire(timeout=wait_s):
                queue.release()
                self.send_error(503, 'Busy'); return
            try:
                n = int(self.headers.get('Content-Length', '0'))
                # Per request: the overlay says whether this user may have a photo without text described (test groups only for now).
                # No header, or anything but 'ja', means no: that photo is refused as before (Atlas 30-11, tsk-2026-11-28-204).
                beschrijf = self.headers.get('X-Bijlage-Beschrijf', '').strip().lower() == 'ja'
                if not 0 < n <= MAX_BYTES:
                    raise ValueError('size')
                data = self.rfile.read(n)
                if len(data) != n:
                    raise ValueError('short_read')
                if is_heif(data):
                    data = heic_naar_jpeg(data)
                ext = '.pdf' if data.startswith(b'%PDF-') else '.png'
                if ext == '.pdf':   # Argus C3: interactive page cap
                    import pypdfium2 as pdfium
                    doc = pdfium.PdfDocument(data)
                    try:
                        pages = len(doc)
                        if not 1 <= pages <= MAX_PDF_PAGES:
                            raise ValueError('page_limit')
                    finally:
                        doc.close()
                else:
                    pages = 1
                # Argus B1: never start a job whose answer would arrive after the client gave up
                if time.monotonic() - started + SECONDS_PER_PAGE * pages > CLIENT_BUDGET:
                    self.send_error(503, 'Busy'); return
                clean = data if ext == '.pdf' else sanitize(data, 'image.png', PHOTO_MAX_SIDE)
                deadline = started + CLIENT_BUDGET - DEADLINE_MARGIN
                try:
                    text = join_pages(reader.read(clean, ext, deadline=deadline, photo=beschrijf and ext != '.pdf'))
                except ValueError as nothing:
                    # A photo without text (a plant, an appliance, the fridge) is described instead of refused (tsk-2026-11-28-204).
                    # Only a single image and only when there was nothing to read; a PDF without text stays an error.
                    if not beschrijf or ext == '.pdf' or not nothing.args or nothing.args[0] not in ('ocr_incomplete', 'photo_like'):
                        raise
                    # 'photo_like': the OCR text of a photo (sign, plate, clothing) is NOT passed on; only the description is, with the words
                    # the OCR read cut out of it (Codex 1 and 2).
                    try:
                        text = reader.describe(clean, deadline=deadline, ocr=ocr_tekst(reader, nothing))
                        print(telregel(reader), file=sys.stderr, flush=True)
                    except (ValueError, AttributeError, TypeError):
                        raise ValueError('ocr_incomplete')   # no description possible: the old answer (not readable) stands
                if not text.strip() or len(text) > MAX_TEXT:
                    raise ValueError('text')
                body = json.dumps({'text': text}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('X-Bijlage-Layout', str(LAYOUT_BOXES_VERSION))   # coupling rule: the core that answers says which layout test it has
                self.end_headers(); self.wfile.write(body)
            except Exception as error:
                refuse(self, error)
            finally:
                slots.release()
                queue.release()
    return Handler


def read_token():
    """Argus S2: the token comes from a 0600 file named in the environment, never through argv."""
    path = os.environ['OWUI_ATTACHMENT_VISION_TOKEN_FILE']
    if os.stat(path).st_mode & 0o077:
        raise ValueError('token_file_mode')
    with open(path) as f:
        return f.read().strip()


def main():
    reader = StudioReader(os.environ['OWUI_ATTACHMENT_VISION_STATE'],
                          os.environ.get('OWUI_ATTACHMENT_VISION_MODEL', 'qwen3-vl:8b'),
                          keep_alive=os.environ.get('OWUI_ATTACHMENT_KEEP_ALIVE', KEEP_ALIVE),
                          ocr_model=os.environ.get('OWUI_ATTACHMENT_OCR_MODEL', OCR_MODEL),
                          describe_model=os.environ.get('OWUI_ATTACHMENT_DESCRIBE_MODEL', DESCRIBE_MODEL),
                          vocr=os.environ.get('OWUI_ATTACHMENT_VOCR') or os.path.join(os.environ['OWUI_ATTACHMENT_VISION_STATE'], 'vocr'))
    server = ThreadingHTTPServer((os.environ['OWUI_ATTACHMENT_BIND'],
                                 int(os.environ.get('OWUI_ATTACHMENT_PORT', '8099'))),
                                handler(reader, read_token()))
    server.serve_forever()


if __name__ == '__main__':
    main()
