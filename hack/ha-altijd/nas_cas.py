#!/usr/bin/env python3
"""The NAS adapter of the lock: a small compare-and-swap endpoint with If-Match (card tsk-2026-12-21-122).

Why an endpoint: an SMB or NFS share has no atomic "write only if unchanged" (Argus 21-12, V6). So one
small process on the NAS owns the record file and does the check and the write under one lock; the
two guards and the watcher talk to it over HTTP. Python 3.9 stdlib only.

    GET  /lock   200, ETag "<seq>", body {"seq", "record"} (record null while it was never written)
    PUT  /lock   If-Match: "<seq>" (or If-None-Match: * for the very first write)
                 200 and the new ETag when it was still that version, 412 when not, 428 without a precondition

seq (the "volgnummer") goes up by one at every write and is also written to a second file (the mark).
The server fails closed (503) when the record is gone or older than the mark, so a lost or restored
record is not mistaken for a free lock. The client does the same on its side: it remembers the highest
seq it has seen and raises StoreError when the NAS shows a lower one or loses the record. A client that
just started has no memory; for that the server's mark is the guard.

Authentication: a bearer token per role (main, slim). A token may only write records whose owner is its
role ("main/<instance>" for main) or FREE, and a release must keep the role it takes over from. Tokens
come from a mode-600 file (name, one JSON object role -> token), never from the command line. TLS: give
certfile and keyfile; without them the endpoint is for a trusted network only (README, V6).

The instance in "main/<instance>" is the pod UID (pod_uid(), from the downward API) and the server only
accepts that shape (strict_instance, on by default in serve()). It is still the caller's word: proving it
with a credential per pod stays open (README V6). The mark lives on another volume than the record:
serve() refuses a mark_dir on the same device (same_volume_ok=True only for tests). One server process
only: a flock on the data directory refuses a second.
"""
from __future__ import annotations

import fcntl
import hmac
import http.client
import json
import os
import socketserver
import re
import socket
import ssl
import sys
import threading
import urllib.parse
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Dict, Optional, Tuple

from lease import FREE, MAIN, SLIM, Record, Store, StoreError

PATH = "/lock"
MAX_BODY = 4096


def _etag(seq: int) -> str:
    return '"%d"' % seq


def _int(v, low: int = 0) -> int:
    """A JSON integer, strictly: not 1.9, not "1", not true."""
    if type(v) is not int or v < low:
        raise ValueError("not an integer")
    return v


def _record_from(d) -> Optional[Record]:
    if d is None:
        return None
    if not isinstance(d, dict):
        raise ValueError("record is not an object")
    owner, prev, ttl = d["owner"], d.get("prev", ""), d["ttl_s"]
    if not isinstance(owner, str) or not isinstance(prev, str):
        raise ValueError("owner and prev are strings")
    if type(ttl) not in (int, float) or not 0 < ttl < 1e9:
        raise ValueError("ttl_s is a positive number")
    return Record(owner, _int(d["fence"]), _int(d["beat"]), float(ttl), prev)


def _role(owner: str) -> str:
    return owner.split("/", 1)[0]


_UID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
POD_UID_FILE = "/etc/podinfo/uid"


def pod_uid(env=None, uid_file: str = POD_UID_FILE) -> str:
    """The pod UID, from the downward API file or POD_UID. Never a hostname or a guess: no UID, no instance."""
    env = os.environ if env is None else env
    raw = None
    try:
        with open(uid_file) as f:
            raw = f.read(100).strip()
    except OSError:
        raw = (env.get("POD_UID") or "").strip()
    if not _UID.fullmatch(raw or ""):
        raise ValueError("no valid pod UID (downward API file or POD_UID)")
    return raw


def _device(path: str) -> int:
    return os.stat(path).st_dev


class Refused(Exception):
    def __init__(self, status: int, why: str):
        super().__init__(why)
        self.status, self.why = status, why


class CasCore:
    """The state and the rules, without HTTP, so the simulator can use the same logic.

    Two files in `directory`: lock.json (seq and record) and mark (the highest seq ever written). Each is
    replaced through a temp file with fsync of the file and of the directory.
    """

    def __init__(self, directory: Optional[str] = None, mark_dir: Optional[str] = None, strict_instance: bool = False):
        self.strict_instance = strict_instance
        self.dir = directory
        self.mark_dir = mark_dir or directory   # better on another volume: a restore of one must not take both back
        self._mu = threading.Lock()
        self._seq, self._rec, self._mark = 0, None, 0
        self._flock = None
        if directory:
            os.makedirs(directory, exist_ok=True)
            if mark_dir:
                os.makedirs(mark_dir, exist_ok=True)
            self._flock = open(os.path.join(directory, ".flock"), "w")
            try:
                fcntl.flock(self._flock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                self._flock.close()
                raise RuntimeError("another server already owns " + directory)
            self._mark = self._read_mark()
            self._load()

    # persistence
    def _path(self, name):
        return os.path.join(self.dir, name)

    def _read_mark(self) -> int:
        try:
            with open(os.path.join(self.mark_dir, "mark")) as f:
                return _int(int(f.read().strip()))   # an empty mark is damaged, not 0
        except FileNotFoundError:
            return 0
        except (ValueError, OSError):   # damaged, empty or unreadable (permissions, a directory, I/O)
            return -1   # never equal to a seq, so the server refuses (503)

    def _load(self):
        try:
            with open(self._path("lock.json")) as f:
                d = json.load(f)
            seq, rec = _int(d["seq"]), _record_from(d["record"])
            if (seq == 0) != (rec is None):   # a record exists from the first write on, and only then
                raise ValueError("seq and record disagree")
            self._seq, self._rec = seq, rec
        except FileNotFoundError:
            self._seq, self._rec = 0, None
        except (ValueError, KeyError, TypeError):
            self._seq, self._rec = -1, None   # unreadable: refuse, never a free lock

    def _replace(self, name: str, text: str):
        d = self.mark_dir if name == "mark" else self.dir
        tmp = os.path.join(d, name + ".tmp")
        with open(tmp, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, os.path.join(d, name))
        fd = os.open(d, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _sound(self):
        if self.dir:   # the files may have been replaced behind our back: look again
            self._load()
            if self._read_mark() != self._mark:   # a mark that moved while we run is never believed
                raise Refused(503, "mark changed behind the server's back: refusing until an operator looks")
        if self._seq < 0 or (self.dir and self._seq != self._mark):   # older, newer (mark lost) or damaged
            raise Refused(503, "record lost, damaged or not the version of its mark: refusing until an operator looks")

    # the two operations
    def get(self) -> Tuple[int, Optional[Record]]:
        with self._mu:
            self._sound()
            return self._seq, self._rec

    def put(self, role: str, if_match: Optional[str], if_none_match: Optional[str], new: Record) -> int:
        with self._mu:
            self._sound()
            if if_match is None and if_none_match is None:
                raise Refused(428, "If-Match required")
            if if_none_match is not None:
                if if_none_match.strip() != "*" or self._rec is not None or self._mark:
                    raise Refused(412, "record exists")
            elif if_match.strip() != _etag(self._seq):
                raise Refused(412, "stale ETag")
            self._check_role(role, new)
            seq = self._seq + 1
            if self.dir:   # the mark first: a crash in between leaves a mark ahead, which refuses (fail closed)
                self._replace("mark", str(seq))
                self._replace("lock.json", json.dumps({"seq": seq, "record": asdict(new)}))
            self._seq, self._rec, self._mark = seq, new, max(self._mark, seq)
            return seq

    def _check_role(self, role: str, new: Record):
        if role not in (MAIN, SLIM):
            raise Refused(403, "unknown role")
        if new.owner == FREE:
            if new.prev and _role(new.prev) != role:
                raise Refused(403, "release of somebody else's lock")
            if self._rec is not None and self._rec.owner != FREE and _role(self._rec.owner) != role:
                raise Refused(403, "release of somebody else's lock")
        elif _role(new.owner) != role:
            raise Refused(403, "owner does not match the token")
        if self.strict_instance and new.owner != FREE and role == MAIN and not _UID.fullmatch(new.owner[len(MAIN) + 1:]):
            raise Refused(403, "main must name its pod UID as instance")
        old = self._rec
        # only the exact shapes lease.py writes (acquire, renew, release), and the operator's free first record
        if old is None:
            ok = new.beat == 0 and new.prev == "" and (new.fence == 1 if new.owner != FREE else True)
        elif new.owner == FREE:   # release: by the holder, same fence, beat + 1, prev names the holder
            ok = (old.owner != FREE and new.fence == old.fence and new.beat == old.beat + 1 and new.prev == old.owner
                  and new.ttl_s == old.ttl_s)
        elif new.owner == old.owner and new.fence == old.fence:   # renew
            ok = old.owner != FREE and new.beat == old.beat + 1 and new.prev == "" and new.ttl_s == old.ttl_s
        else:   # take, from a free, an expired or an own earlier record
            ok = new.fence == old.fence + 1 and new.beat == 0 and new.prev == ""
        if not ok:
            raise Refused(409, "not a step the lock makes")


def make_handler(core: CasCore, tokens: Dict[str, str]):
    def who(header: Optional[str]) -> Optional[str]:
        if not header or not header.startswith("Bearer "):
            return None
        given = header[7:].encode()
        found = None
        for role, tok in tokens.items():   # no early exit: the time does not tell which token matched
            if hmac.compare_digest(given, tok.encode()):
                found = role
        return found

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 10

        def setup(self):   # the TLS handshake runs here, in the request thread, with a timeout (not in accept)
            if isinstance(self.request, ssl.SSLSocket):
                self.request.settimeout(self.timeout)
                self.request.do_handshake()
            super().setup()

        def log_message(self, *a):   # no log of tokens or bodies
            pass

        def _send(self, status, body=None, etag=None):
            data = json.dumps(body).encode() if body is not None else b""
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            if etag:
                self.send_header("ETag", etag)
            self.send_header("Connection", "close")   # an early refusal leaves the body unread: no reuse
            self.close_connection = True
            self.end_headers()
            self.wfile.write(data)

        def _auth(self):
            role = who(self.headers.get("Authorization"))
            if self.path != PATH:
                self._send(404, {"error": "not found"})
                return None
            if role is None:
                self._send(401, {"error": "unauthorized"})
            return role

        def do_GET(self):
            if self._auth() is None:
                return
            try:
                seq, rec = core.get()
            except Refused as e:
                return self._send(e.status, {"error": e.why})
            self._send(200, {"seq": seq, "record": asdict(rec) if rec else None}, _etag(seq))

        def do_PUT(self):
            role = self._auth()
            if role is None:
                return
            try:
                n = int(self.headers.get("Content-Length", "-1"))
                if not 0 < n <= MAX_BODY:
                    raise ValueError
                new = _record_from(json.loads(self.rfile.read(n)))
                if new is None:
                    raise ValueError("a write needs a record")
                seq = core.put(role, self.headers.get("If-Match"), self.headers.get("If-None-Match"), new)
            except Refused as e:
                return self._send(e.status, {"error": e.why})
            except (ValueError, KeyError, TypeError):
                return self._send(400, {"error": "bad request"})
            self._send(200, {"seq": seq}, _etag(seq))

    return H


def _distinct(tokens):
    if len(set(tokens.values())) != len(tokens):
        raise ValueError("two roles share a token")


def load_tokens(path: str) -> Dict[str, str]:
    """Role -> token from a file that only its owner may read."""
    if os.stat(path).st_mode & 0o077:
        raise PermissionError("token file must be mode 600")
    with open(path) as f:
        tokens = json.load(f)
    if not tokens or not all(r in (MAIN, SLIM) and isinstance(t, str) and len(t) >= 16 for r, t in tokens.items()):
        raise ValueError("token file: role main/slim -> token of 16 characters or more")
    _distinct(tokens)
    return tokens


class _Server(ThreadingHTTPServer):
    request_queue_size = 128   # the stock 5 resets connections when guards and the watcher arrive together

    def handle_error(self, request, client_address):   # a failed handshake or a dropped client: no traceback spam
        if not isinstance(sys.exc_info()[1], (ConnectionError, socket.timeout, ssl.SSLError, EOFError)):
            super().handle_error(request, client_address)   # a real bug stays visible

    def server_bind(self):   # the stock one does a reverse DNS lookup that can take 30 s on a NAS
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[0], self.server_address[1]


def serve(directory: str, tokens: Dict[str, str], mark_dir: Optional[str] = None, host="127.0.0.1", port=0,
          certfile=None, keyfile=None, strict_instance: bool = True, same_volume_ok: bool = False):
    _distinct(tokens)
    if not same_volume_ok:
        if not mark_dir:
            raise ValueError("mark_dir is required: the mark belongs on another volume than the record")
        os.makedirs(directory, exist_ok=True)
        os.makedirs(mark_dir, exist_ok=True)
        if _device(directory) == _device(mark_dir):
            raise ValueError("mark_dir is on the same volume as the record: a restore would take both back")
    core = CasCore(directory, mark_dir, strict_instance)
    srv = _Server((host, port), make_handler(core, tokens))
    srv.daemon_threads, srv.block_on_close = True, False
    if certfile:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(certfile, keyfile)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
    srv.core = core
    return srv


# The client, the Store the lock code uses.

class CasStore(Store):
    """read() and swap() over any transport: transport(method, headers, body) -> (status, headers, json).

    Remembers the highest seq seen. A lower one, or a record that was there and is gone, is StoreError
    (fail closed), never a free lock. swap() is for the record the last read() returned: any other `old`
    is a refusal without a write.
    """

    def __init__(self, transport: Callable):
        self._t = transport
        self._high = 0
        self._last: Tuple[Optional[Record], Optional[str]] = (None, None)   # record and ETag of the last read
        self._have_read, self._seq = False, 0

    def _check(self, seq: int, rec):
        if seq < self._high:
            raise StoreError("NAS shows an older record (seq %d, seen %d)" % (seq, self._high))
        if self._high > 0 and rec is None:
            raise StoreError("NAS lost the record")
        self._high = seq

    def read(self) -> Optional[Record]:
        status, hdr, body = self._call("GET", {}, None)
        if status != 200:
            raise StoreError("NAS answered %d" % status)
        try:
            seq, rec = _int(body["seq"]), _record_from(body["record"])
            if (seq == 0) != (rec is None):
                raise ValueError("seq and record disagree")
        except (KeyError, TypeError, ValueError):
            raise StoreError("NAS answer not understood")
        self._check(seq, rec)
        if hdr.get("ETag", hdr.get("Etag")) != _etag(seq):
            raise StoreError("ETag and body disagree")
        self._last, self._have_read, self._seq = (rec, _etag(seq)), True, seq
        return rec

    def swap(self, old: Optional[Record], new: Record) -> bool:
        rec, etag = self._last
        if not self._have_read or rec != old:
            return False   # not the version this client looked at: nothing to compare against
        self._have_read, read_seq = False, self._seq   # a version is used once
        precond = {"If-None-Match": "*"} if old is None else {"If-Match": etag}
        status, hdr, body = self._call("PUT", precond, asdict(new))
        if status == 412:
            return False
        if status == 200:
            try:
                seq = _int(body["seq"])
            except (KeyError, TypeError, ValueError):
                raise StoreError("NAS answer not understood")
            if seq != read_seq + 1 or hdr.get("ETag", hdr.get("Etag")) != _etag(seq):
                raise StoreError("NAS acknowledged a write that is not the next version")   # outcome unknown
            self._high = max(self._high, seq)
            return True
        raise StoreError("NAS answered %d" % status)   # 401, 403, 428, 503...: not a success, not a refusal of the swap

    def _call(self, method, headers, body):
        try:
            return self._t(method, headers, body)
        except StoreError:
            raise
        except (OSError, http.client.HTTPException, ValueError) as e:
            raise StoreError("no answer from the NAS: %s" % type(e).__name__)


def http_transport(url: str, token: str, timeout: float = 5.0, cafile: Optional[str] = None) -> Callable:
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("url must be http(s)://host:port")

    def call(method, headers, body):
        if u.scheme == "https":
            conn = http.client.HTTPSConnection(u.hostname, u.port, timeout=timeout,
                                               context=ssl.create_default_context(cafile=cafile))
        else:
            conn = http.client.HTTPConnection(u.hostname, u.port, timeout=timeout)
        try:
            data = json.dumps(body).encode() if body is not None else None
            h = {"Authorization": "Bearer " + token, **headers}
            if data is not None:
                h["Content-Type"] = "application/json"
            conn.request(method, PATH, body=data, headers=h)
            r = conn.getresponse()
            raw = r.read(MAX_BODY * 4)
            return r.status, dict(r.getheaders()), (json.loads(raw) if raw else None)
        finally:
            conn.close()

    return call


def core_transport(core: CasCore, role: str, reachable: Callable[[], bool] = lambda: True) -> Callable:
    """The same rules in process, for the simulator. `reachable` False: no answer."""

    def call(method, headers, body):
        if not reachable():
            raise StoreError("NAS not reachable")
        try:
            if method == "GET":
                seq, rec = core.get()
                return 200, {"ETag": _etag(seq)}, {"seq": seq, "record": asdict(rec) if rec else None}
            seq = core.put(role, headers.get("If-Match"), headers.get("If-None-Match"), _record_from(body))
            return 200, {"ETag": _etag(seq)}, {"seq": seq}
        except Refused as e:
            return e.status, {}, {"error": e.why}

    return call
