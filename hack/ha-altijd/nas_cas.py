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
come from a mode-600 file (name, one JSON object role -> token), never from the command line. TLS is
required on both sides (insecure_ok=True only for tests); a renewed certificate file is picked up without
a restart, and a broken one leaves the old certificate in use.

A credential per pod (V6): main shows a Kubernetes service account token that the kubelet makes for this
one pod (projected volume, own audience). PodTokens checks the signature against the cluster's public
keys and takes the pod UID from the signed claims; the core then only accepts "main/<that UID>". With
PodTokens on, a fixed token for main is refused. The NAS never asks the cluster anything, so it also
works while the cluster is away, until the token expires.

    GET  /metrics   failure counts, certificate end date, record health and sequence number, no login


The instance in "main/<instance>" is the pod UID (pod_uid(), from the downward API) and the server only
accepts that shape (strict_instance, on by default in serve()). The mark lives on another volume than the record:
serve() refuses a mark_dir on the same device (same_volume_ok=True only for tests). One server process
only: a flock on the data directory refuses a second.
"""
from __future__ import annotations

import argparse
import base64
import collections
import fcntl
import hashlib
import hmac
import http.client
import json
import os
import socketserver
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Dict, Optional, Tuple

from lease import FREE, MAIN, SLIM, Record, Store, StoreError, StoreRefused

PATH = "/lock"
MAX_BODY = 4096
POD_AUDIENCE = "ha-altijd-cas"   # the token is of no use anywhere else, and no other token is of use here
CLIENT_TIMEOUT_S = 5.0           # what a guard waits for one answer; the server must be done well before that
SYNOACL = "/usr/syno/bin/synoacltool"   # present on DSM only


def _remaining(end: float) -> float:
    left = end - time.monotonic()
    if left <= 0:
        raise TimeoutError("pod verification deadline reached")
    return left


def _no_dsm_acl(path: str, tool: Optional[str] = None, end: Optional[float] = None):
    """DSM can put an ACL on a file next to the mode bits, and then the bits do not say who can write (M4).

    Only the answer "It's Linux mode" (no ACL) passes; an ACL, an error or an unknown answer is a refusal.
    Without the tool there is no DSM ACL to ask about. The wording is what DSM is known to print and has not
    been measured on our NAS: nas_proef.py rights shows the real answer.
    """
    tool = SYNOACL if tool is None else tool
    if not os.path.exists(tool):
        return
    r = subprocess.run([tool, "-get", path], capture_output=True, text=True, errors="replace",
                       timeout=5 if end is None else _remaining(end))
    if "It's Linux mode" not in r.stdout + r.stderr:
        raise PermissionError("DSM ACL on this path (or the answer is not understood), keep it outside a shared "
                              "folder: " + path)


class FairSlots:
    """A semaphore that serves in order of arrival. The stock one lets a thread that just released take the slot
    again before the one that waited, so a flood of bad tokens could keep the real one out (M1)."""

    def __init__(self, n: int):
        self._mu, self._free, self._queue = threading.Lock(), n, collections.deque()

    def acquire(self, timeout: float) -> bool:
        with self._mu:
            if self._free and not self._queue:
                self._free -= 1
                return True
            turn = threading.Event()
            self._queue.append(turn)
        if turn.wait(timeout):
            return True
        with self._mu:
            if turn.is_set():   # handed over between the timeout and the lock
                return True
            self._queue.remove(turn)
            return False

    def release(self):
        with self._mu:
            if self._queue:
                self._queue.popleft().set()   # the slot goes straight to the oldest waiter
            else:
                self._free += 1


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


def _source(path: str, mountinfo: str = "/proc/self/mountinfo") -> Optional[str]:
    """What the mount of `path` comes from (Linux), None when unknown. Two shares or btrfs subvolumes of one
    NAS volume have different device numbers but the same source; for host:/volume1/x that is host:/volume1."""
    try:
        with open(mountinfo) as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    real, best, src = os.path.realpath(path), "", None
    for line in lines:
        left, sep, right = line.partition(" - ")
        if not sep:
            continue
        mp = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), left.split()[4])
        if (real == mp or real.startswith(mp.rstrip("/") + "/")) and len(mp) >= len(best):
            best, src = mp, right.split()[1]
    m = re.match(r"([^/]+:/+[^/]+)", src or "")
    return m.group(1) if m else src


class Counts:
    """Numbers only: never an address, a token or a body. One line per period on stderr when something failed."""

    def __init__(self, period_s: float = 60.0, out=None, clock=time.monotonic):
        self._mu, self._n, self._new = threading.Lock(), {}, {}
        self._period, self._out, self._clock, self._last = period_s, out, clock, None

    def add(self, kind: str, reason: str):
        with self._mu:
            for d in (self._n, self._new):
                d[(kind, reason)] = d.get((kind, reason), 0) + 1
        self.flush()

    def get(self, kind: str, reason: Optional[str] = None) -> int:
        with self._mu:
            return sum(v for (k, r), v in self._n.items() if k == kind and reason in (None, r))

    def flush(self):   # also called from the server loop, so the last failures of a burst are printed too
        with self._mu:
            now = self._clock()
            if not self._new or (self._last is not None and now - self._last < self._period):
                return
            line = " ".join("%s/%s=%d" % (k, r, v) for (k, r), v in sorted(self._new.items()))
            self._new, self._last = {}, now
        print("nas_cas failures since last line: " + line, file=self._out or sys.stderr, flush=True)

    KINDS = {"handshake": ("timeout", "tls", "dropped"), "credential": ("missing", "wrong"), "cert_reload": ("failed",)}

    def text(self, cert_end: Optional[float]) -> str:
        out = []
        for kind, reasons in self.KINDS.items():
            name = "ha_altijd_cas_%s_failures_total" % kind
            out.append("# TYPE %s counter" % name)
            out += ['%s{reason="%s"} %d' % (name, r, self.get(kind, r)) for r in reasons]
        if cert_end is not None:
            out += ["# TYPE ha_altijd_cas_cert_not_after_seconds gauge",
                    "ha_altijd_cas_cert_not_after_seconds %d" % cert_end]
        return "\n".join(out) + "\n"


def _b64(part: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", part):
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _der_sig(raw: bytes) -> bytes:
    """ES256 in a JWT is r and s of 32 bytes each; openssl wants them as a DER sequence."""
    if len(raw) != 64:
        raise ValueError("ES256 signature has another length")

    def num(b):
        b = b.lstrip(b"\0") or b"\0"
        b = b"\0" + b if b[0] & 0x80 else b
        return b"\x02" + bytes([len(b)]) + b
    body = num(raw[:32]) + num(raw[32:])
    return b"\x30" + bytes([len(body)]) + body


class PodTokens:
    """Bearer token -> pod UID. Bound service account tokens, checked offline with the cluster's public keys.

    `keys_dir` holds the public signing keys (*.pem, more than one during a rotation). The signature check is
    openssl's, not our own. Checked claims: issuer, audience, exp and nbf, namespace, service account, pod uid.
    """

    SKEW_S = 60
    MAX_LIFE_S = 25 * 3600   # the component asks for 24 h; a longer token is not one of ours
    SLOTS = 4                # openssl checks at the same time: the claims are read before the signature (L3)
    WAIT_S = 2.0             # longest wait for a slot
    CHECK_S = 3.5            # slot wait, ACL checks and OpenSSL share this budget

    def __init__(self, keys_dir: str, issuer: str, audience: str, namespace: str, account: str, clock=time.time):
        self._dir, self._iss, self._aud, self._ns, self._sa, self._clock = keys_dir, issuer, audience, namespace, account, clock
        if not all((issuer, audience, namespace, account)):
            raise ValueError("issuer, audience, namespace and service account are all required")
        self._slots = FairSlots(self.SLOTS)
        if not self._keys():
            raise ValueError("no public key (*.pem) in " + keys_dir)
        subprocess.run(["openssl", "version"], check=True, capture_output=True, timeout=5)

    def _keys(self, end: Optional[float] = None):
        """Whoever can write a key here can make tokens: refuse when the directory or a key is not ours alone."""
        keys = sorted(os.path.join(self._dir, n) for n in os.listdir(self._dir) if n.endswith(".pem"))
        for p in [self._dir] + keys:
            st = os.stat(p)
            if st.st_mode & 0o022 or st.st_uid not in (0, os.geteuid()):
                raise PermissionError("writable by others, or owned by another user: " + p)
            _no_dsm_acl(p, end=end)
        return keys

    def _signed(self, alg: str, signed: bytes, sig: bytes) -> bool:
        if alg == "ES256":
            sig = _der_sig(sig)
        elif alg != "RS256":   # none, HS256 and the rest: never
            return False
        end = time.monotonic() + self.CHECK_S
        if not self._slots.acquire(min(self.WAIT_S, _remaining(end))):
            return False
        try:
            with tempfile.NamedTemporaryFile(prefix="cas-sig-") as f:
                f.write(sig)
                f.flush()
                for k in self._keys(end):
                    r = subprocess.run(["openssl", "dgst", "-sha256", "-verify", k, "-signature", f.name],
                                       input=signed, capture_output=True, timeout=_remaining(end))
                    if r.returncode == 0:
                        return time.monotonic() < end
                return False
        finally:
            self._slots.release()

    def uid(self, token: str) -> Optional[str]:
        """The pod UID, or None for anything that is not a good token of our pod."""
        try:
            if len(token) > MAX_BODY:
                return None
            head, body, sig = token.split(".")
            c = json.loads(_b64(body))
            k8s, now = c["kubernetes.io"], self._clock()
            aud = c["aud"] if isinstance(c["aud"], list) else [c["aud"]]
            uid = k8s["pod"]["uid"]
            good = (c["iss"] == self._iss and self._aud in aud and k8s["namespace"] == self._ns
                    and k8s["serviceaccount"]["name"] == self._sa and isinstance(uid, str) and _UID.fullmatch(uid)
                    and now < _int(c["exp"]) + self.SKEW_S and _int(c.get("nbf", 0)) - self.SKEW_S <= now
                    and _int(c["iat"]) - self.SKEW_S <= now   # else exp - iat bounds nothing (M3)
                    and _int(c["exp"]) - _int(c["iat"]) <= self.MAX_LIFE_S)
            if good and self._signed(json.loads(_b64(head)).get("alg"), (head + "." + body).encode(), _b64(sig)):
                return uid
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError, OSError, subprocess.SubprocessError):
            pass   # RecursionError: deeply nested JSON (L1, Python 3.9 and 3.11)
        return None


class Refused(Exception):
    def __init__(self, status: int, why: str):
        super().__init__(why)
        self.status, self.why = status, why


class CasCore:
    """The state and the rules, without HTTP, so the simulator can use the same logic.

    Two files in `directory`: lock.json (seq and record) and mark (the highest seq ever written). Each is
    replaced through a temp file with fsync of the file and of the directory.
    """

    def __init__(self, directory: Optional[str] = None, mark_dir: Optional[str] = None,
                 strict_instance: bool = False, *, create_dirs: bool = True):
        self.strict_instance = strict_instance
        self.dir = directory
        self.mark_dir = mark_dir or directory   # better on another volume: a restore of one must not take both back
        self._mu = threading.Lock()
        self._seq, self._rec, self._mark = 0, None, 0
        self._flock = None
        if directory and create_dirs:
            os.makedirs(directory, exist_ok=True)
            if mark_dir:
                os.makedirs(mark_dir, exist_ok=True)
        if directory:
            self._flock = open(os.path.join(directory, ".flock"), "w")
            try:
                fcntl.flock(self._flock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                self._flock.close()
                raise RuntimeError("another server already owns " + str(directory))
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
        except (ValueError, KeyError, TypeError, RecursionError):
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

    def put(self, role: str, if_match: Optional[str], if_none_match: Optional[str], new: Record,
            instance: Optional[str] = None) -> int:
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
            self._check_instance(instance, new)
            seq = self._seq + 1
            if self.dir:   # the mark first: a crash in between leaves a mark ahead, which refuses (fail closed)
                self._replace("mark", str(seq))
                self._replace("lock.json", json.dumps({"seq": seq, "record": asdict(new)}))
            self._seq, self._rec, self._mark = seq, new, max(self._mark, seq)
            return seq

    def _check_instance(self, instance: Optional[str], new: Record):
        """The caller proved to be this pod: it writes its own name and releases only its own lock."""
        if instance is None:
            return
        mine = MAIN + "/" + instance
        if new.owner != FREE and new.owner != mine:
            raise Refused(403, "owner is not the pod of this credential")
        if new.owner == FREE and (self._rec is None or self._rec.owner != mine):
            raise Refused(403, "release of another pod's lock")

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


def make_handler(core: CasCore, tokens: Dict[str, str], pods: Optional[PodTokens] = None,
                 counts: Optional[Counts] = None, cert_end: Callable[[], Optional[float]] = lambda: None):
    counts = counts or Counts()

    def who(header: Optional[str]) -> Optional[Tuple[str, Optional[str]]]:
        """(role, pod UID or None) of the credential, None when it is no good."""
        if not header or not header.startswith("Bearer "):
            counts.add("credential", "missing")
            return None
        given = header[7:].encode()
        found = None
        for role, tok in tokens.items():   # no early exit: the time does not tell which token matched
            if hmac.compare_digest(given, tok.encode()):
                found = role
        if found:
            return found, None
        uid = pods.uid(header[7:]) if pods else None
        if uid:
            return MAIN, uid
        counts.add("credential", "wrong")
        return None

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 10

        def setup(self):   # the TLS handshake runs here, in the request thread, with a timeout (not in accept)
            if isinstance(self.request, ssl.SSLSocket):
                self.request.settimeout(self.timeout)
                try:
                    self.request.do_handshake()
                except OSError as e:   # ssl.SSLError and socket.timeout are OSErrors too
                    counts.add("handshake", "timeout" if isinstance(e, socket.timeout) else
                               "tls" if isinstance(e, ssl.SSLError) and not isinstance(e, ssl.SSLEOFError) else "dropped")
                    raise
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
            if self.path != PATH:
                self._send(404, {"error": "not found"})
                return None
            caller = who(self.headers.get("Authorization"))
            if caller is None:
                self._send(401, {"error": "unauthorized"})
            return caller

        def _metrics(self):
            text = "# TYPE ha_altijd_cas_record_ok gauge\n"
            try:
                seq, _ = core.get()
            except Exception:
                # Keep the scrape available without exposing the error or record.
                text += "ha_altijd_cas_record_ok 0\n"
            else:
                text += ("ha_altijd_cas_record_ok 1\n"
                         "# TYPE ha_altijd_cas_record_seq gauge\n"
                         "ha_altijd_cas_record_seq %d\n" % seq)
            data = (text + counts.text(cert_end())).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.close_connection = True
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/metrics":
                return self._metrics()
            if self._auth() is None:
                return
            try:
                seq, rec = core.get()
            except Refused as e:
                return self._send(e.status, {"error": e.why})
            self._send(200, {"seq": seq, "record": asdict(rec) if rec else None}, _etag(seq))

        def do_PUT(self):
            caller = self._auth()
            if caller is None:
                return
            role, instance = caller
            try:
                n = int(self.headers.get("Content-Length", "-1"))
                if not 0 < n <= MAX_BODY:
                    raise ValueError
                new = _record_from(json.loads(self.rfile.read(n)))
                if new is None:
                    raise ValueError("a write needs a record")
                seq = core.put(role, self.headers.get("If-Match"), self.headers.get("If-None-Match"), new,
                               instance)
            except Refused as e:
                return self._send(e.status, {"error": e.why})
            except (ValueError, KeyError, TypeError, RecursionError):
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
    _no_dsm_acl(path)
    with open(path) as f:
        tokens = json.load(f)
    if not tokens or not all(r in (MAIN, SLIM) and isinstance(t, str) and len(t) >= 16 for r, t in tokens.items()):
        raise ValueError("token file: role main/slim -> token of 16 characters or more")
    _distinct(tokens)
    return tokens


class _Tls:
    """The certificate in use. Looks at the files again every `every_s`; a new pair is tried in a context of its
    own first, so a half-delivered or broken renewal never takes the working certificate away."""

    def __init__(self, certfile: str, keyfile: str, counts: Counts, every_s: float = 30.0):
        self._files, self._counts, self._every = (certfile, keyfile), counts, every_s
        self._seen = self._stamp()
        self.ctx, self.end = self._load()   # at the start a bad certificate is an error, not a count
        self._looked = time.monotonic()

    def _stamp(self):
        out = []
        for p in self._files:
            with open(p, "rb") as f:   # the content: a restored or same-second file still counts as new
                out.append(hashlib.sha256(f.read()).digest())
        return out

    def _load(self):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(*self._files)
        end = subprocess.run(["openssl", "x509", "-noout", "-enddate", "-in", self._files[0]], check=True,
                             capture_output=True, text=True, timeout=5).stdout
        return ctx, float(ssl.cert_time_to_seconds(end.strip().split("=", 1)[1]))

    def look(self):
        if time.monotonic() - self._looked < self._every:
            return
        self._looked = time.monotonic()
        try:
            stamp = self._stamp()
            if stamp != self._seen:
                self.ctx, self.end = self._load()
                self._seen = stamp   # only after success: a pair that arrives in two steps is tried again
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            self._counts.add("cert_reload", "failed")


class _Server(ThreadingHTTPServer):
    request_queue_size = 128   # the stock 5 resets connections when guards and the watcher arrive together
    tls: Optional[_Tls] = None
    counts: Optional[Counts] = None

    def get_request(self):
        sock, addr = super().get_request()
        if self.tls is None:
            return sock, addr
        try:   # no handshake here: that runs in the request thread (setup)
            return self.tls.ctx.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), addr
        except (OSError, ValueError) as e:
            sock.close()
            self.counts.add("handshake", "dropped")
            raise OSError("connection gone before the handshake") from e

    def service_actions(self):   # every turn of serve_forever, also without traffic
        if self.tls:
            self.tls.look()
        if self.counts:
            self.counts.flush()

    def handle_error(self, request, client_address):   # a failed handshake or a dropped client: no traceback spam
        if not isinstance(sys.exc_info()[1], (ConnectionError, socket.timeout, ssl.SSLError, EOFError)):
            super().handle_error(request, client_address)   # a real bug stays visible

    def server_bind(self):   # the stock one does a reverse DNS lookup that can take 30 s on a NAS
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[0], self.server_address[1]


def serve(directory: str, tokens: Dict[str, str], mark_dir: Optional[str] = None, host="127.0.0.1", port=0,
          certfile=None, keyfile=None, strict_instance: bool = True, same_volume_ok: bool = False,
          insecure_ok: bool = False, pods: Optional[PodTokens] = None, counts: Optional[Counts] = None,
          cert_look_s: float = 30.0):
    """insecure_ok and same_volume_ok exist for the tests; main() below cannot set them."""
    _distinct(tokens)
    if not (certfile and keyfile) and not insecure_ok:
        raise ValueError("certfile and keyfile are required: tokens never go over plain HTTP")
    if not insecure_ok and pods is None:
        raise ValueError("pods is required: main proves its pod with its own credential (V6)")
    if pods is not None and MAIN in tokens:
        raise ValueError("no fixed token for main next to the pod credential: it would bypass it")
    if not same_volume_ok:
        if not mark_dir:
            raise ValueError("mark_dir is required: the mark belongs on another volume than the record")
        os.makedirs(directory, exist_ok=True)
        os.makedirs(mark_dir, exist_ok=True)
        if _device(directory) == _device(mark_dir):
            raise ValueError("mark_dir is on the same volume as the record: a restore would take both back")
        if _source(directory) is not None and _source(directory) == _source(mark_dir):
            raise ValueError("mark_dir comes from the same volume as the record (another share or subvolume of it)")
    core = CasCore(directory, mark_dir, strict_instance)
    counts = counts or Counts()
    try:
        tls = _Tls(certfile, keyfile, counts, cert_look_s) if certfile else None
        srv = _Server((host, port), make_handler(core, tokens, pods, counts, lambda: tls.end if tls else None))
    except BaseException:
        core._flock.close()   # a failed start does not keep the directory
        raise
    srv.daemon_threads, srv.block_on_close = True, False
    srv.tls, srv.counts = tls, counts
    srv.core = core
    return srv


def main(argv=None):
    """The server on the NAS. Every guard is on and none has a switch here."""
    p = argparse.ArgumentParser(description="CAS endpoint of the Home Assistant lock")
    for name in ("data-dir", "mark-dir", "cert", "key", "token-file", "pod-keys-dir", "pod-issuer", "host"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--pod-audience", default=POD_AUDIENCE)
    p.add_argument("--pod-namespace", default="home-automation")
    p.add_argument("--pod-account", default="home-assistant")
    a = p.parse_args(argv)
    pods = PodTokens(a.pod_keys_dir, a.pod_issuer, a.pod_audience, a.pod_namespace, a.pod_account)
    serve(a.data_dir, load_tokens(a.token_file), a.mark_dir, a.host, a.port, a.cert, a.key, pods=pods).serve_forever()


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
        if status == 503:
            raise StoreRefused("NAS refuses the lock (503)")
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
        except ConnectionRefusedError:
            raise StoreRefused("nothing listens on the lock port")
        except (OSError, http.client.HTTPException, ValueError, RecursionError) as e:
            raise StoreError("no answer from the NAS: %s" % type(e).__name__)


def http_transport(url: str, token, timeout: float = CLIENT_TIMEOUT_S, cafile: Optional[str] = None,
                   insecure_ok: bool = False) -> Callable:
    """`token` is the token or a function that gives it: the kubelet replaces a pod token while we run."""
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("url must be http(s)://host:port")
    if not insecure_ok and (u.scheme != "https" or not cafile):
        raise ValueError("https and a CA file are required: tokens never go over plain HTTP")

    def call(method, headers, body):
        if u.scheme == "https":
            conn = http.client.HTTPSConnection(u.hostname, u.port, timeout=timeout,
                                               context=ssl.create_default_context(cafile=cafile))
        else:
            conn = http.client.HTTPConnection(u.hostname, u.port, timeout=timeout)
        try:
            data = json.dumps(body).encode() if body is not None else None
            h = {"Authorization": "Bearer " + (token() if callable(token) else token), **headers}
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


if __name__ == "__main__":
    main()
