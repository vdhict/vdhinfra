#!/usr/bin/env python3
"""The NAS adapter: a CAS endpoint with If-Match (Argus V6). Real HTTP on 127.0.0.1, real files, stdlib only."""
import base64
import contextlib
import http.client
import io
import io
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nas_cas  # noqa: E402
import nas_herstel  # noqa: E402
from lease import CAS_FLAG, FREE, MAIN, SLIM, Lease, MainGuard, Record, StoreError, StoreRefused, open_store  # noqa: E402

TOK = {MAIN: "m" * 24, SLIM: "s" * 24}


def serve_test(*a, **kw):
    """The old tests use one temp volume and free-text instances; the new tests below use the strict defaults."""
    kw.setdefault("same_volume_ok", True)
    kw.setdefault("strict_instance", False)
    kw.setdefault("insecure_ok", True)
    return nas_cas.serve(*a, **kw)


def plain(url, token, **kw):
    """Plain HTTP exists for the tests only."""
    return nas_cas.http_transport(url, token, insecure_ok=True, **kw)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="cas-test-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.start()

    def start(self):
        self.srv = serve_test(os.path.join(self.dir, "data"), TOK)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
        self.thread.start()

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.srv.core._flock.close()

    def tearDown(self):
        self.stop()

    def seed_free(self):
        """The operator's one-time first write: a free record. An empty NAS is not a free lock."""
        s = self.store(SLIM)
        s.read()
        self.assertTrue(s.swap(None, Record(FREE, 7, 0, 90)))

    def store(self, role=MAIN):
        return nas_cas.CasStore(plain("http://127.0.0.1:%d" % self.port, TOK[role]))

    def raw(self, method, headers=None, body=None, token=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = dict(headers or {})
        if token:
            h["Authorization"] = "Bearer " + token
        c.request(method, "/lock", body=json.dumps(body) if body is not None else None, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, r.getheader("ETag"), (json.loads(data) if data else None)


class Cas(Base):
    def test_concurrent_writers_exactly_one_wins(self):
        """Many writers read the same version and write at once: one 200, all the others 412."""
        n = 24
        first = self.store()
        self.assertIsNone(first.read())
        self.assertTrue(first.swap(None, Record(MAIN + "/x", 1, 0, 90)))
        stores = [self.store() for _ in range(n)]
        for s in stores:
            self.assertEqual(s.read().fence, 1)
        gate, out = threading.Barrier(n), []

        def go(i, s):
            gate.wait()
            out.append(s.swap(s._last[0], Record(MAIN + "/p%d" % i, 2, 0, 90)))

        ts = [threading.Thread(target=go, args=(i, s)) for i, s in enumerate(stores)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(out.count(True), 1, out)
        self.assertEqual(out.count(False), n - 1)
        self.assertEqual(self.store().read().fence, 2)

    def test_concurrent_first_write_exactly_one(self):
        n, gate, out = 16, threading.Barrier(16), []
        stores = [self.store() for _ in range(n)]
        for s in stores:
            s.read()

        def go(i):
            gate.wait()
            out.append(stores[i].swap(None, Record(MAIN + "/p%d" % i, 1, 0, 90)))

        ts = [threading.Thread(target=go, args=(i,)) for i in range(n)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(out.count(True), 1, out)

    def test_concurrent_leases_exactly_one_acquires(self):
        """The real lease code over the real endpoint: 12 main instances ask at the same moment."""
        self.seed_free()
        n, gate, out = 12, threading.Barrier(12), []

        def go(i):
            st, lease = self.store(), Lease(MAIN + "/pod%d" % i)
            gate.wait()
            out.append(lease.acquire(0, st))

        ts = [threading.Thread(target=go, args=(i,)) for i in range(n)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(out.count(True), 1, out)

    def test_stale_etag_gives_412(self):
        self.assertEqual(self.raw("GET", token=TOK[MAIN])[0], 200)
        rec = {"owner": "main/a", "fence": 1, "beat": 0, "ttl_s": 90, "prev": ""}
        self.assertEqual(self.raw("PUT", {"If-None-Match": "*"}, rec, TOK[MAIN])[0], 200)
        etag = self.raw("GET", token=TOK[MAIN])[1]
        rec2 = dict(rec, beat=1)
        self.assertEqual(self.raw("PUT", {"If-Match": etag}, rec2, TOK[MAIN])[0], 200)
        self.assertEqual(self.raw("PUT", {"If-Match": etag}, dict(rec, beat=2), TOK[MAIN])[0], 412)   # the old one
        self.assertEqual(self.raw("PUT", {"If-None-Match": "*"}, rec, TOK[MAIN])[0], 412)   # not first any more
        self.assertEqual(self.raw("PUT", {}, rec, TOK[MAIN])[0], 428)   # no precondition, no write
        self.assertEqual(self.raw("GET", token=TOK[MAIN])[2]["record"]["beat"], 1)

    def test_swap_for_another_version_than_the_one_read_is_refused_without_a_write(self):
        a, b = self.store(), self.store()
        a.read()
        self.assertTrue(a.swap(None, Record(MAIN + "/a", 1, 0, 90)))
        b.read()   # b sees fence 1
        self.assertTrue(a.swap(a.read(), Record(MAIN + "/a", 1, 1, 90)))   # the record moves on
        self.assertFalse(b.swap(b._last[0], Record(MAIN + "/b", 2, 0, 90)))   # 412
        self.assertFalse(b.swap(Record(MAIN + "/zzz", 9, 9, 9), Record(MAIN + "/b", 2, 0, 90)))   # not what b read
        self.assertEqual(self.store().read().beat, 1)

    def test_a_version_is_used_once(self):
        s = self.store()
        s.read()
        self.assertTrue(s.swap(None, Record(MAIN + "/a", 1, 0, 90)))
        self.assertFalse(s.swap(None, Record(MAIN + "/a", 2, 0, 90)))   # without a new read: no


class Authentication(Base):
    def test_no_token_wrong_token_and_wrong_role(self):
        rec = {"owner": "main/a", "fence": 1, "beat": 0, "ttl_s": 90, "prev": ""}
        self.assertEqual(self.raw("GET")[0], 401)
        self.assertEqual(self.raw("GET", token="x" * 24)[0], 401)
        self.assertEqual(self.raw("PUT", {"If-None-Match": "*"}, rec)[0], 401)
        # the slim token may not write a main record, and the other way round
        self.assertEqual(self.raw("PUT", {"If-None-Match": "*"}, rec, TOK[SLIM])[0], 403)
        self.assertEqual(self.raw("PUT", {"If-None-Match": "*"}, dict(rec, owner="slim"), TOK[MAIN])[0], 403)
        self.assertIsNone(self.raw("GET", token=TOK[MAIN])[2]["record"])   # nothing was written
        self.assertEqual(self.raw("PUT", {"If-None-Match": "*"}, dict(rec, owner="slim"), TOK[SLIM])[0], 200)

    def test_nobody_releases_the_lock_of_the_other_role(self):
        self.assertEqual(self.raw("PUT", {"If-None-Match": "*"},
                                  {"owner": "slim", "fence": 1, "beat": 0, "ttl_s": 90}, TOK[SLIM])[0], 200)
        etag = self.raw("GET", token=TOK[MAIN])[1]
        free = {"owner": FREE, "fence": 1, "beat": 1, "ttl_s": 90, "prev": "slim"}
        self.assertEqual(self.raw("PUT", {"If-Match": etag}, free, TOK[MAIN])[0], 403)
        self.assertEqual(self.raw("PUT", {"If-Match": etag}, free, TOK[SLIM])[0], 200)

    def test_garbage_and_oversize_bodies(self):
        self.assertEqual(self.raw("PUT", {"If-None-Match": "*"}, {"owner": 1}, TOK[MAIN])[0], 400)
        self.assertEqual(self.raw("PUT", {"If-None-Match": "*"}, {"x": "y" * 9000}, TOK[MAIN])[0], 400)
        self.assertEqual(self.raw("GET", token=TOK[MAIN])[2]["seq"], 0)

    def test_token_file_must_be_private_and_long(self):
        p = os.path.join(self.dir, "tok")
        with open(p, "w") as f:
            json.dump(TOK, f)
        os.chmod(p, 0o644)
        with self.assertRaises(PermissionError):
            nas_cas.load_tokens(p)
        os.chmod(p, 0o600)
        self.assertEqual(nas_cas.load_tokens(p), TOK)
        with open(p, "w") as f:
            json.dump({"main": "short"}, f)
        with self.assertRaises(ValueError):
            nas_cas.load_tokens(p)


class LostOrRestored(Base):
    def seed(self, n=3):
        s = self.store()
        s.read()
        self.assertTrue(s.swap(None, Record(MAIN + "/a", 1, 0, 90)))
        for i in range(n - 1):
            self.assertTrue(s.swap(s.read(), Record(MAIN + "/a", 1, i + 1, 90)))
        return s

    def test_client_notices_a_record_put_back(self):
        """The NAS restores an older snapshot of the record (and its mark): the client has seen a higher seq."""
        s = self.seed()
        data = os.path.join(self.dir, "data")
        shutil.copy(os.path.join(data, "lock.json"), os.path.join(self.dir, "old"))   # seq 3
        self.assertTrue(s.swap(s.read(), Record(MAIN + "/a", 1, 3, 90)))   # seq 4
        self.stop()
        os.replace(os.path.join(self.dir, "old"), os.path.join(data, "lock.json"))
        with open(os.path.join(data, "mark"), "w") as f:
            f.write("3")   # a snapshot restore also took the mark back
        self.start()
        with self.assertRaises(StoreError):
            s.read()
        # a client that was started now knows nothing: it sees the old record as the truth (the limit, README)
        self.assertEqual(self.store().read().beat, 2)

    def test_server_refuses_when_the_record_is_older_than_its_mark(self):
        self.seed()
        self.stop()
        data = os.path.join(self.dir, "data")
        with open(os.path.join(data, "lock.json"), "w") as f:   # an older record, mark not restored
            json.dump({"seq": 1, "record": {"owner": "main/a", "fence": 1, "beat": 0, "ttl_s": 90}}, f)
        self.start()
        self.assertEqual(self.raw("GET", token=TOK[MAIN])[0], 503)
        with self.assertRaises(StoreError):
            self.store().read()

    def test_record_gone_is_not_a_free_lock(self):
        s = self.seed()
        self.stop()
        os.unlink(os.path.join(self.dir, "data", "lock.json"))
        self.start()
        self.assertEqual(self.raw("GET", token=TOK[MAIN])[0], 503)   # the mark remembers
        self.assertEqual(self.raw("PUT", {"If-None-Match": "*"},
                                  {"owner": "main/b", "fence": 1, "beat": 0, "ttl_s": 90}, TOK[MAIN])[0], 503)
        with self.assertRaises(StoreError):
            s.read()

    def test_record_gone_client_side_with_an_obedient_server(self):
        """Even a server that answers 'empty' does not make a free lock for a client that saw a record."""
        s = self.seed()
        status = lambda *a: (200, {}, {"seq": 0, "record": None})   # noqa: E731
        s._t = status
        with self.assertRaises(StoreError):
            s.read()

    def test_damaged_file_refuses(self):
        self.seed()
        self.stop()
        with open(os.path.join(self.dir, "data", "lock.json"), "w") as f:
            f.write("{not json")
        self.start()
        self.assertEqual(self.raw("GET", token=TOK[MAIN])[0], 503)

    def test_a_record_file_too_deep_to_parse_refuses(self):   # L1
        self.seed()
        with mock.patch.object(nas_cas.json, "load", side_effect=RecursionError):
            status = self.raw("GET", token=TOK[MAIN])[0]
        self.assertEqual(status, 503)

    def test_record_survives_a_restart(self):
        self.seed()
        self.stop()
        self.start()
        s = self.store()
        self.assertEqual((s.read().owner, s.read().beat), ("main/a", 2))
        self.assertEqual(self.raw("GET", token=TOK[MAIN])[2]["seq"], 3)

    def test_second_server_on_the_same_directory_is_refused(self):
        with self.assertRaises(RuntimeError):
            serve_test(os.path.join(self.dir, "data"), TOK)


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.paths("initial")

    def paths(self, case):
        self.data, self.marks = self.root / (case + "-data"), self.root / (case + "-marks")
        self.data.mkdir()
        self.marks.mkdir()
        self.record, self.mark = self.data / "lock.json", self.marks / "mark"
        self.args = ["--data-dir", str(self.data), "--mark-dir", str(self.marks)]

    def start(self):
        self.core = nas_cas.CasCore(self.data, self.marks)
        self.addCleanup(self.core._flock.close)

    def check_status(self, verdict):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(nas_herstel.main(["status"] + self.args), int(verdict != "ok"))
        self.assertIn("record seq=", out.getvalue())
        self.assertIn("mark=", out.getvalue())
        self.assertTrue(out.getvalue().strip().endswith("verdict=" + verdict), out.getvalue())

    def test_damage_and_repair_with_the_same_client(self):
        def transport(*args):
            return nas_cas.core_transport(self.core, MAIN)(*args)

        for verdict in ("record older than mark", "record newer than mark", "record gone",
                        "mark gone", "record damaged", "mark damaged", "both gone"):
            with self.subTest(verdict=verdict):
                self.paths(verdict)
                self.start()
                client = nas_cas.CasStore(transport)
                self.assertTrue(client.swap(client.read(), Record(MAIN + "/pod", 1, 0, 150)))
                original = self.record.read_bytes()
                rec = Record(MAIN + "/pod", 1, 1, 150)
                self.assertTrue(client.swap(client.read(), rec))
                self.assertEqual(client.read(), rec)
                seq = self.core.get()[0]
                if verdict == "record older than mark":
                    self.record.write_bytes(original)
                elif verdict == "record newer than mark":
                    self.mark.write_text(str(seq - 1))
                elif verdict == "record damaged":
                    self.record.write_bytes(b"\xff")
                elif verdict == "mark damaged":
                    self.mark.write_bytes(b"")
                else:
                    if verdict in ("record gone", "both gone"):
                        self.record.unlink()
                    if verdict in ("mark gone", "both gone"):
                        self.mark.unlink()
                self.assertEqual(transport("GET", {}, None)[0], 503)
                with self.assertRaisesRegex(StoreError, "503"):
                    client.read()
                self.core._flock.close()
                self.check_status(verdict)
                originals = {p: p.read_bytes() for p in (self.record, self.mark) if p.exists()}
                with mock.patch.object(time, "time", return_value=100):
                    new_seq = nas_herstel.repair(self.data, self.marks, beide_weg=verdict == "both gone")
                for path, contents in originals.items():
                    self.assertIn(contents, [p.read_bytes() for p in path.parent.glob(path.name + ".voor-herstel-*")])
                self.check_status("ok")
                self.start()
                self.assertEqual(transport("GET", {}, None)[0], 200)
                ttl = 90 if verdict in ("record damaged", "record gone", "both gone") else 150
                repaired = client.read()
                self.assertEqual(repaired, Record("herstel", 101, 0, ttl, ""))
                self.assertEqual(new_seq, 101)
                self.assertEqual(self.core.get()[0], new_seq)
                self.core._flock.close()

    def test_no_surviving_sequence_above_the_clock(self):
        # A second loss just after repair can erase both copies of a higher sequence.
        with mock.patch.object(time, "time", return_value=100):
            self.mark.write_text("200")
            self.assertEqual(nas_herstel.repair(self.data, self.marks), 201)
            self.start()
            client = nas_cas.CasStore(nas_cas.core_transport(self.core, MAIN))
            client.read()
            self.core._flock.close()
            self.mark.unlink()
            self.record.unlink()
            self.assertEqual(nas_herstel.repair(self.data, self.marks, beide_weg=True), 101)
            self.start()
            client._t = nas_cas.core_transport(self.core, MAIN)
            with self.assertRaisesRegex(StoreError, "older record"):
                client.read()

    def test_record_and_mark_rolled_back_together(self):
        """Argus on PR 479: both files restored from the same moment agree, but clients saw more."""
        def transport(*args):
            return nas_cas.core_transport(self.core, MAIN)(*args)
        self.start()
        client = nas_cas.CasStore(transport)
        self.assertTrue(client.swap(client.read(), Record(MAIN + "/pod", 1, 0, 90)))
        old = self.record.read_bytes(), self.mark.read_bytes()
        for beat in (1, 2, 3):
            self.assertTrue(client.swap(client.read(), Record(MAIN + "/pod", 1, beat, 90)))
        seen = self.core.get()[0]
        self.core._flock.close()
        self.record.write_bytes(old[0])
        self.mark.write_bytes(old[1])
        self.check_status("ok")
        self.start()
        with self.assertRaisesRegex(StoreError, "older record"):
            client.read()
        self.core._flock.close()
        for too_low in (None, 0, 1):
            with self.assertRaisesRegex(RuntimeError, "are ok"):
                nas_herstel.repair(self.data, self.marks, min_seq=too_low)
        with mock.patch.object(time, "time", return_value=0):   # a NAS clock that is far behind
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(nas_herstel.main(["repair", "--min-seq", str(seen)] + self.args), 0)
        self.start()
        self.assertEqual(client.read().owner, "herstel")
        self.assertEqual(self.core.get()[0], seen + 1)

    def test_failed_verification_is_reported(self):
        self.mark.write_text("2")
        with mock.patch.object(nas_cas.CasCore, "get", side_effect=nas_cas.Refused(503, "refused")):
            with self.assertRaises(nas_cas.Refused):
                nas_herstel.repair(self.data, self.marks)
        self.start()   # flock was released even on failure

    def test_partial_record_and_existing_copies(self):
        self.record.write_text('{"seq": 501, "record": {"fence": 600, "ttl_s": 125.5}}')
        self.mark.write_text("420")
        self.check_status("record damaged")
        earlier = self.record.with_name("lock.json.voor-herstel-100")
        earlier.write_bytes(b"earlier")
        with mock.patch.object(time, "time", return_value=100):
            self.assertEqual(nas_herstel.repair(self.data, self.marks), 502)
        self.assertEqual(earlier.read_bytes(), b"earlier")
        self.start()
        self.assertEqual(self.core.get(), (502, Record("herstel", 601, 0, 125.5)))

    def test_crash_after_mark_with_only_one_original(self):
        replace = os.replace

        def crash(src, dst):
            self.assertTrue(self.record.exists() or self.mark.exists())
            if Path(dst) == self.record:
                raise OSError("power cut")
            replace(src, dst)

        for missing in (self.record, self.mark):
            with self.subTest(missing=missing), mock.patch.object(time, "time", return_value=100):
                self.record.write_text('{"seq": 300, "record": {"owner": "slim", "fence": 7, "beat": 1, "ttl_s": 90}}')
                self.mark.write_text("300")
                missing.unlink()
                with mock.patch.object(os, "replace", crash), self.assertRaisesRegex(OSError, "power cut"):
                    nas_herstel.repair(self.data, self.marks)
                self.assertEqual(self.mark.read_text(), "301")
                self.start()
                with self.assertRaises(nas_cas.Refused) as exc:
                    self.core.get()
                self.assertEqual(exc.exception.status, 503)
                self.core._flock.close()
                self.assertEqual(nas_herstel.repair(self.data, self.marks), 302)
                self.check_status("ok")

    def test_refusals_and_read_only_status(self):
        self.check_status("both gone")
        self.assertEqual(list(self.data.iterdir()) + list(self.marks.iterdir()), [])
        with self.assertRaisesRegex(RuntimeError, "both gone"):
            nas_herstel.repair(self.data, self.marks)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(nas_herstel.main(["repair"] + self.args + ["--beide-weg"]), 0)
        with self.assertRaisesRegex(RuntimeError, "ok"):
            nas_herstel.repair(self.data, self.marks, beide_weg=True)
        self.start()
        self.mark.write_text("damaged")
        with self.assertRaisesRegex(RuntimeError, "another server"):
            nas_herstel.repair(self.data, self.marks)
        self.assertEqual(self.mark.read_text(), "damaged")
        self.assertFalse(list(self.data.glob("*.voor-herstel-*")))
        missing = self.data / "missing"
        for command in (nas_herstel.repair, nas_herstel.status):
            with self.assertRaises(OSError):
                command(self.data, missing)
            with self.assertRaises(OSError):
                command(missing, self.marks)
        self.assertFalse(missing.exists())


class Steps(Base):
    """Review of 22-12: the server only accepts the steps Lease makes: renew or release (beat + 1), take (fence + 1)."""

    def test_only_lease_steps(self):
        s = self.store(SLIM)
        s.read()
        self.assertTrue(s.swap(None, Record(SLIM, 1, 0, 90)))
        for new in (Record(SLIM, 1, 0, 90),            # no step
                    Record(SLIM, 1, 7, 90),            # beat jumps
                    Record(SLIM, 0, 1, 90),            # fence down
                    Record(SLIM, 5, 0, 90),            # fence jumps
                    Record(SLIM, 2, 1, 90)):           # take with a beat
            s.read()
            with self.assertRaises(StoreError, msg=str(new)):
                s.swap(s._last[0], new)
        for new in (Record(SLIM, 1, 1, 90), Record(FREE, 1, 2, 90, SLIM), Record(SLIM, 2, 0, 90)):
            self.assertTrue(s.swap(s.read(), new), new)

    def test_main_cannot_renew_a_slim_record_as_main(self):
        s, m = self.store(SLIM), self.store(MAIN)
        s.read()
        self.assertTrue(s.swap(None, Record(SLIM, 1, 0, 90)))
        m.read()
        with self.assertRaises(StoreError):
            m.swap(m._last[0], Record(MAIN + "/a", 1, 1, 90))   # same fence: not a take

    def test_mark_lost_with_the_record_present_refuses(self):
        s = self.store()
        s.read()
        self.assertTrue(s.swap(None, Record(MAIN + "/a", 1, 0, 90)))
        self.stop()
        os.unlink(os.path.join(self.dir, "data", "mark"))
        self.start()
        self.assertEqual(self.raw("GET", token=TOK[MAIN])[0], 503)

    def test_mark_on_another_volume(self):
        self.stop()
        srv = serve_test(os.path.join(self.dir, "d2"), TOK, os.path.join(self.dir, "m2"))
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        t.start()
        try:
            st = nas_cas.CasStore(plain("http://127.0.0.1:%d" % srv.server_address[1], TOK[MAIN]))
            st.read()
            self.assertTrue(st.swap(None, Record(MAIN + "/a", 1, 0, 90)))
            self.assertTrue(os.path.exists(os.path.join(self.dir, "m2", "mark")))
            self.assertFalse(os.path.exists(os.path.join(self.dir, "d2", "mark")))
        finally:
            srv.shutdown()
            srv.server_close()
            srv.core._flock.close()
        self.start()   # tearDown stops it

    def test_two_roles_with_one_token_are_refused(self):
        with self.assertRaises(ValueError):
            serve_test(os.path.join(self.dir, "d3"), {MAIN: "q" * 24, SLIM: "q" * 24})

    def test_client_distrusts_an_ack_that_is_not_the_next_version(self):
        for ack in ({"seq": 0}, {"seq": 9}):   # unchanged, jumped
            st = nas_cas.CasStore(lambda m, h, b, ack=ack: (200, {"ETag": '"%d"' % ack["seq"]}, ack) if m == "PUT"
                                  else (200, {"ETag": '"0"'}, {"seq": 0, "record": None}))
            st.read()
            with self.assertRaises(StoreError):
                st.swap(None, Record(MAIN + "/a", 1, 0, 90))
        st = nas_cas.CasStore(lambda m, h, b: (200, {"ETag": '"2"'}, {"seq": 0, "record": None}))   # header and body disagree
        with self.assertRaises(StoreError):
            st.read()

    # review of 22-12 07:32 (third round): one test per point

    def test_h1_mark_wiped_or_set_back_while_the_server_runs_refuses(self):
        s = self.store()
        s.read()
        self.assertTrue(s.swap(None, Record(MAIN + "/a", 1, 0, 90)))
        self.assertTrue(s.swap(s.read(), Record(MAIN + "/a", 1, 1, 90)))
        mark = os.path.join(self.dir, "data", "mark")
        os.unlink(mark)   # no restart: the old max() would have hidden it behind the memory
        self.assertEqual(self.raw("GET", token=TOK[MAIN])[0], 503)
        with open(mark, "w") as f:
            f.write("1")   # set back
        self.assertEqual(self.raw("GET", token=TOK[MAIN])[0], 503)
        with open(mark, "w") as f:
            f.write("2")   # restored by the operator
        self.assertEqual(self.raw("GET", token=TOK[MAIN])[0], 200)

    def test_h2_null_record_is_only_valid_at_seq_0(self):
        s = self.store()
        s.read()
        self.assertTrue(s.swap(None, Record(MAIN + "/a", 1, 0, 90)))
        self.stop()
        data = os.path.join(self.dir, "data")
        with open(os.path.join(data, "lock.json"), "w") as f:
            json.dump({"seq": 1, "record": None}, f)   # mark is 1: it used to pass as an empty lock
        self.start()
        self.assertEqual(self.raw("GET", token=TOK[MAIN])[0], 503)
        c = nas_cas.CasStore(lambda m, h, b: (200, {"ETag": '"1"'}, {"seq": 1, "record": None}))
        with self.assertRaises(StoreError):   # the client refuses the same answer
            c.read()

    def test_first_write_of_an_owner_is_fence_1_and_null_body_is_400(self):
        s = self.store(SLIM)
        s.read()
        with self.assertRaises(StoreError):
            s.swap(None, Record(SLIM, 8, 0, 90))   # lease.py gives fence 1 on an empty store
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("PUT", "/lock", body=b"null", headers={"If-None-Match": "*", "Authorization": "Bearer " + TOK[SLIM]})
        self.assertEqual(c.getresponse().status, 400)   # a JSON null body: it used to end in an uncaught error
        c.close()
        s.read()
        self.assertTrue(s.swap(None, Record(SLIM, 1, 0, 90)))

    def test_free_seed_with_fence_0_and_unreadable_mark(self):
        s = self.store(SLIM)
        s.read()
        self.assertTrue(s.swap(None, Record(FREE, 0, 0, 90)))
        mark = os.path.join(self.dir, "data", "mark")
        with open(mark, "w") as f:
            f.write("abc")
        self.assertEqual(self.raw("GET", token=TOK[SLIM])[0], 503)
        self.assertEqual(self.raw("PUT", {"If-Match": '"1"'}, {"owner": SLIM, "fence": 1, "beat": 0, "ttl_s": 90}, TOK[SLIM])[0], 503)
        with open(mark, "w") as f:
            f.write("1")
        self.assertEqual(self.raw("GET", token=TOK[SLIM])[0], 200)

    def test_empty_mark_is_503_not_zero(self):
        s = self.store(SLIM)
        s.read()
        self.assertTrue(s.swap(None, Record(SLIM, 1, 0, 90)))
        mark = os.path.join(self.dir, "data", "mark")
        for content in ("", "  \n"):
            with open(mark, "w") as f:
                f.write(content)   # running server: an empty mark is not 0
            self.assertEqual(self.raw("GET", token=TOK[SLIM])[0], 503, repr(content))
        self.stop()
        with open(mark, "w") as f:
            f.write("")   # at start: it must not allow initialisation either
        os.unlink(os.path.join(self.dir, "data", "lock.json"))
        self.start()
        self.assertEqual(self.raw("GET", token=TOK[SLIM])[0], 503)
        self.assertEqual(self.raw("PUT", {"If-None-Match": "*"}, {"owner": SLIM, "fence": 1, "beat": 0, "ttl_s": 90}, TOK[SLIM])[0], 503)

    def test_mark_read_error_is_503(self):
        s = self.store(SLIM)
        s.read()
        self.assertTrue(s.swap(None, Record(SLIM, 1, 0, 90)))
        mark = os.path.join(self.dir, "data", "mark")
        os.chmod(mark, 0)
        try:
            if os.access(mark, os.R_OK):
                self.skipTest("running as a user that ignores file modes")
            self.assertEqual(self.raw("GET", token=TOK[SLIM])[0], 503)
        finally:
            os.chmod(mark, 0o600)
        self.assertEqual(self.raw("GET", token=TOK[SLIM])[0], 200)

    def test_mark_that_is_a_directory_is_503(self):
        s = self.store(SLIM)
        s.read()
        self.assertTrue(s.swap(None, Record(SLIM, 1, 0, 90)))
        mark = os.path.join(self.dir, "data", "mark")
        os.unlink(mark)
        os.mkdir(mark)   # a directory where the mark should be: IsADirectoryError
        try:
            self.assertEqual(self.raw("GET", token=TOK[SLIM])[0], 503)
        finally:
            os.rmdir(mark)

    def test_ttl_is_fixed_within_a_fence(self):
        s = self.store(SLIM)
        s.read()
        self.assertTrue(s.swap(None, Record(SLIM, 1, 0, 90)))
        with self.assertRaises(StoreError):
            s.swap(s.read(), Record(SLIM, 1, 1, 9999))   # renew with another ttl
        with self.assertRaises(StoreError):
            s.swap(s.read(), Record(FREE, 1, 1, 5, SLIM))   # release with another ttl
        self.assertTrue(s.swap(s.read(), Record(SLIM, 1, 1, 90)))
        self.assertTrue(s.swap(s.read(), Record(FREE, 1, 2, 90, SLIM)))
        self.assertTrue(s.swap(s.read(), Record(SLIM, 2, 0, 30)))   # a take may bring a new ttl

    def test_h3_exact_shapes_only(self):
        s = self.store(SLIM)
        s.read()
        self.assertTrue(s.swap(None, Record(FREE, 5, 0, 90)))
        for new in (Record(FREE, 5, 1, 90, SLIM),        # free to free
                    Record(FREE, 6, 0, 90),              # take that produces free
                    Record(SLIM, 5, 1, 90)):             # renew of a free record
            s.read()
            with self.assertRaises(StoreError, msg=str(new)):
                s.swap(s._last[0], new)
        self.assertTrue(s.swap(s.read(), Record(SLIM, 6, 0, 90)))
        for new in (Record(FREE, 6, 1, 90, MAIN + "/x"),  # release with the wrong prev
                    Record(FREE, 6, 1, 90),               # release without prev
                    Record(SLIM, 6, 1, 90, SLIM),         # renew with a prev
                    Record(SLIM, 7, 0, 90, SLIM)):        # take with a prev
            s.read()
            with self.assertRaises(StoreError, msg=str(new)):
                s.swap(s._last[0], new)
        self.assertTrue(s.swap(s.read(), Record(FREE, 6, 1, 90, SLIM)))

    def test_m_seq_and_fields_are_strict_integers(self):
        self.seed_free()
        for bad in (1.9, "1", True, -1):
            self.assertEqual(self.raw("PUT", {"If-Match": '"1"'},
                                      {"owner": SLIM, "fence": bad, "beat": 0, "ttl_s": 90}, TOK[SLIM])[0], 400, bad)
        self.stop()
        with open(os.path.join(self.dir, "data", "lock.json"), "w") as f:
            f.write('{"seq": 1.9, "record": {"owner": "slim", "fence": 7, "beat": 0, "ttl_s": 90}}')
        self.start()
        self.assertEqual(self.raw("GET", token=TOK[MAIN])[0], 503)   # seq 1.9 was cut to 1 and passed
        rec = {"owner": SLIM, "fence": 7, "beat": 0, "ttl_s": 90}
        c = nas_cas.CasStore(lambda m, h, b: (200, {"ETag": '"1"'}, {"seq": 1.9, "record": rec}))
        with self.assertRaises(StoreError):
            c.read()


class FailsClosed(Base):
    def test_no_answer_is_store_error_not_a_refusal(self):
        s = self.store()
        s.read()
        self.stop()
        with self.assertRaises(StoreError):
            s.read()
        self.start()   # a new port: the old client keeps knocking on the closed one
        with self.assertRaises(StoreError):
            s.swap(None, Record(MAIN + "/a", 1, 0, 90))

    def test_an_answer_too_deep_to_parse_is_store_error(self):   # L1
        def deep(method, headers, body):
            raise RecursionError
        with self.assertRaises(StoreError):
            nas_cas.CasStore(deep).read()

    def test_wrong_token_is_store_error_for_the_client(self):
        s = nas_cas.CasStore(plain("http://127.0.0.1:%d" % self.port, "z" * 24))
        with self.assertRaises(StoreError):
            s.read()

    def test_answer_lost_after_the_write_is_store_error_and_the_record_shows_the_write(self):
        real = plain("http://127.0.0.1:%d" % self.port, TOK[MAIN])

        def lossy(method, headers, body):
            out = real(method, headers, body)
            if method == "PUT":
                raise OSError("reply lost")
            return out
        s = nas_cas.CasStore(lossy)
        s.read()
        with self.assertRaises(StoreError):
            s.swap(None, Record(MAIN + "/a", 1, 0, 90))
        self.assertEqual(self.store().read().owner, "main/a")


class WithTheLeaseCode(Base):
    def test_main_and_slim_take_turns_over_http(self):
        ms, ss = self.store(MAIN), self.store(SLIM)
        guard, slim = MainGuard(instance="pod1"), Lease(SLIM)
        self.seed_free()
        self.assertTrue(slim.acquire(0, ss))
        self.assertFalse(guard.lease.acquire(0, ms))   # slim holds it
        self.assertTrue(slim.release(1, ss))
        self.assertTrue(guard.lease.acquire(2, ms))
        self.assertFalse(slim.acquire(3, ss))
        self.assertTrue(guard.lease.renew(12, ms))

    def test_flag_is_off_by_default_and_reads_the_token_from_a_file(self):
        sentinel = object()
        self.assertIs(open_store({}, sentinel), sentinel)
        self.assertIs(open_store({CAS_FLAG: "0"}, sentinel), sentinel)
        self.assertIs(open_store({CAS_FLAG: "true"}, sentinel), sentinel)   # only "1" counts
        p = os.path.join(self.dir, "t")
        with open(p, "w") as f:
            f.write(TOK[MAIN] + "\n")
        os.chmod(p, 0o600)
        env = {CAS_FLAG: "1", "HA_ALTIJD_NAS_URL": "https://127.0.0.1:1", "HA_ALTIJD_NAS_TOKEN_FILE": p,
               "HA_ALTIJD_NAS_CA": p}
        self.assertIsInstance(open_store(env, sentinel), nas_cas.CasStore)
        with self.assertRaises(KeyError):   # no CA named: not the system's CAs, no store at all
            open_store({k: v for k, v in env.items() if k != "HA_ALTIJD_NAS_CA"}, sentinel)
        with self.assertRaises(ValueError):
            open_store(dict(env, HA_ALTIJD_NAS_URL="http://127.0.0.1:%d" % self.port), sentinel)


UID_A = "0f8fad5b-d9cb-469f-a165-70867728950e"
UID_B = "7c9e6679-7425-40de-944b-e07fc1f90ae7"


class PodInstance(unittest.TestCase):
    """V6: the instance is the pod UID, not free text."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="cas-uid-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_pod_uid_from_the_downward_api_file(self):
        f = os.path.join(self.dir, "uid")
        with open(f, "w") as fh:
            fh.write(UID_A + "\n")
        self.assertEqual(nas_cas.pod_uid({}, f), UID_A)

    def test_pod_uid_from_the_environment_when_there_is_no_file(self):
        self.assertEqual(nas_cas.pod_uid({"POD_UID": UID_B}, os.path.join(self.dir, "none")), UID_B)

    def test_no_uid_or_a_hostname_is_an_error_never_a_fallback(self):
        for env in ({}, {"POD_UID": ""}, {"POD_UID": "home-assistant-0"}, {"POD_UID": UID_A.upper()}, {"POD_UID": UID_A + "x"}):
            with self.assertRaises(ValueError, msg=env):
                nas_cas.pod_uid(env, os.path.join(self.dir, "none"))

    def test_server_refuses_a_main_owner_that_is_not_a_pod_uid(self):
        core = nas_cas.CasCore(os.path.join(self.dir, "d"), strict_instance=True)
        self.addCleanup(core._flock.close)
        with self.assertRaises(nas_cas.Refused) as e:
            core.put(MAIN, None, "*", Record(MAIN + "/pod1", 1, 0, 90))
        self.assertEqual(e.exception.status, 403)
        with self.assertRaises(nas_cas.Refused):
            core.put(MAIN, None, "*", Record(MAIN, 1, 0, 90))
        self.assertEqual(core.put(MAIN, None, "*", Record(MAIN + "/" + UID_A, 1, 0, 90)), 1)

    def test_a_uid_with_a_trailing_newline_is_not_a_uid(self):
        self.assertFalse(nas_cas._UID.fullmatch(UID_A + "\n"))
        with self.assertRaises(ValueError):
            nas_cas.pod_uid({"POD_UID": UID_A + "\nx"}, os.path.join(self.dir, "none"))

    def test_serve_is_strict_by_default(self):
        srv = nas_cas.serve(os.path.join(self.dir, "d"), TOK, os.path.join(self.dir, "m"), same_volume_ok=True,
                            insecure_ok=True)
        self.addCleanup(srv.core._flock.close)
        self.addCleanup(srv.server_close)
        with self.assertRaises(nas_cas.Refused):
            srv.core.put(MAIN, None, "*", Record(MAIN + "/pod1", 1, 0, 90))

    def test_slim_owner_is_not_held_to_a_uid(self):
        core = nas_cas.CasCore(os.path.join(self.dir, "d"), strict_instance=True)
        self.addCleanup(core._flock.close)
        self.assertEqual(core.put(SLIM, None, "*", Record(SLIM, 1, 0, 90)), 1)


class MarkVolume(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="cas-vol-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_mark_on_the_same_volume_is_refused(self):
        with self.assertRaises(ValueError):
            nas_cas.serve(os.path.join(self.dir, "d"), TOK, os.path.join(self.dir, "m"), insecure_ok=True)

    def test_no_mark_dir_is_refused(self):
        with self.assertRaises(ValueError):
            nas_cas.serve(os.path.join(self.dir, "d"), TOK, insecure_ok=True)

    def test_mark_on_another_device_is_accepted(self):
        real, src = nas_cas._device, nas_cas._source
        nas_cas._device = lambda p: 1 if p.endswith("/d") else 2
        nas_cas._source = lambda p: "/dev/mapper/vol1" if p.endswith("/d") else "/dev/mapper/vol2"
        try:
            srv = nas_cas.serve(os.path.join(self.dir, "d"), TOK, os.path.join(self.dir, "m"), strict_instance=False,
                                insecure_ok=True)
        finally:
            nas_cas._device, nas_cas._source = real, src
        srv.core._flock.close()
        srv.server_close()

    def test_another_device_number_of_the_same_volume_is_refused(self):
        """Argus L4: two shares or btrfs subvolumes of one NAS volume have different st_dev."""
        dev, src = nas_cas._device, nas_cas._source
        nas_cas._device, nas_cas._source = (lambda p: 1 if p.endswith("/d") else 2), (lambda p: "/dev/mapper/vol1")
        try:
            with self.assertRaisesRegex(ValueError, "same volume"):
                nas_cas.serve(os.path.join(self.dir, "d"), TOK, os.path.join(self.dir, "m"), insecure_ok=True)
        finally:
            nas_cas._device, nas_cas._source = dev, src

    def test_source_of_a_mount(self):
        info = os.path.join(self.dir, "mountinfo")
        with open(info, "w") as f:
            f.write("1 0 0:1 / / rw - overlay overlay rw\n"
                    "2 1 0:41 /@a /data rw shared:1 - btrfs /dev/mapper/vol1 rw\n"
                    "3 1 0:42 /@b /mark rw - btrfs /dev/mapper/vol1 rw\n"
                    "4 1 0:43 / /other\\040one rw - ext4 /dev/mapper/vol2 rw\n"
                    "5 1 0:44 / /nfs1 rw - nfs4 nas:/volume1/a rw\n"
                    "6 1 0:45 / /nfs2 rw - nfs4 nas:/volume1/b rw\n")
        got = lambda p: nas_cas._source(p, info)
        self.assertEqual(got("/data/x"), got("/mark"))
        self.assertEqual(got("/other one/x"), "/dev/mapper/vol2")
        self.assertEqual(got("/nfs1"), got("/nfs2"))
        self.assertEqual(got("/database"), "overlay")   # /data is not a parent of /database
        self.assertIsNone(nas_cas._source("/data", os.path.join(self.dir, "none")))


def _cert(directory):
    """A throwaway self-signed certificate for 127.0.0.1, made with openssl."""
    crt, key = os.path.join(directory, "c.pem"), os.path.join(directory, "k.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                    "-keyout", key, "-out", crt, "-days", "1", "-subj", "/CN=127.0.0.1",
                    "-addext", "subjectAltName=IP:127.0.0.1"], check=True, capture_output=True)
    return crt, key


class Tls(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="cas-tls-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.crt, key = _cert(self.dir)
        self.key, self.out = key, io.StringIO()
        self.counts = nas_cas.Counts(out=self.out)
        self.srv = serve_test(os.path.join(self.dir, "d"), TOK, certfile=self.crt, keyfile=key, counts=self.counts,
                              cert_look_s=0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.srv.core._flock.close()

    def store(self, cafile, role=MAIN):
        return nas_cas.CasStore(nas_cas.http_transport("https://127.0.0.1:%d" % self.port, TOK[role], timeout=3, cafile=cafile))

    def test_round_trip_over_tls_with_the_right_ca(self):
        s = self.store(self.crt)
        self.assertIsNone(s.read())
        self.assertTrue(s.swap(None, Record(MAIN + "/a", 1, 0, 90)))
        self.assertEqual(s.read().owner, "main/a")

    def test_client_without_the_ca_refuses_the_server(self):
        other = tempfile.mkdtemp(prefix="cas-tls2-")
        self.addCleanup(shutil.rmtree, other, True)
        wrong, _ = _cert(other)
        with self.assertRaises(StoreError):
            self.store(wrong).read()

    def test_plain_http_to_the_tls_port_gets_nothing(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        with self.assertRaises((OSError, http.client.HTTPException)):
            c.request("GET", "/lock", headers={"Authorization": "Bearer " + TOK[MAIN]})
            c.getresponse().read()

    def test_a_silent_connection_does_not_block_the_others(self):
        """The handshake must not run in the accept loop: one client that never speaks would stop everybody."""
        silent = socket.create_connection(("127.0.0.1", self.port))
        self.addCleanup(silent.close)
        s = self.store(self.crt)
        self.assertIsNone(s.read())

    def test_the_server_demands_tls_1_2_or_newer(self):
        self.assertGreaterEqual(self.srv.tls.ctx.minimum_version, ssl.TLSVersion.TLSv1_2)

    def wait(self, what, seconds=5):
        end = time.monotonic() + seconds
        while not what() and time.monotonic() < end:
            time.sleep(0.02)
        self.assertTrue(what())

    # required, not optional (Argus L1)
    def test_no_certificate_no_server(self):
        for kw in ({}, {"certfile": self.crt}, {"keyfile": self.key}):
            with self.assertRaisesRegex(ValueError, "plain HTTP"):
                nas_cas.serve(os.path.join(self.dir, "x"), TOK, same_volume_ok=True, **kw)

    def test_client_refuses_plain_http_and_a_missing_ca(self):
        for url, ca in (("http://127.0.0.1:1", self.crt), ("https://127.0.0.1:1", None)):
            with self.assertRaisesRegex(ValueError, "plain HTTP"):
                nas_cas.http_transport(url, TOK[MAIN], cafile=ca)

    # renewal
    def test_a_renewed_certificate_is_used_without_a_restart(self):
        other = tempfile.mkdtemp(prefix="cas-new-")
        self.addCleanup(shutil.rmtree, other, True)
        crt, key = _cert(other)
        with self.assertRaises(StoreError):
            self.store(crt).read()
        old = os.path.join(other, "old.pem")
        shutil.copy(self.crt, old)
        before = self.srv.tls.ctx
        shutil.copy(crt, self.crt)   # half a renewal: the new certificate with the old key
        self.wait(lambda: self.counts.get("cert_reload"))
        self.assertIs(self.srv.tls.ctx, before)
        self.assertIsNone(self.store(old).read())   # the old pair still serves
        shutil.copy(key, self.key)
        self.wait(lambda: self.srv.tls.ctx is not before)
        self.assertIsNone(self.store(crt).read())

    # failed handshakes are visible (Argus L2)
    def metrics(self):
        c = http.client.HTTPSConnection("127.0.0.1", self.port, timeout=3, context=ssl.create_default_context(cafile=self.crt))
        self.addCleanup(c.close)
        c.request("GET", "/metrics")
        return c.getresponse().read().decode()

    def test_failed_handshakes_are_counted_and_reported_without_an_address(self):
        s = socket.create_connection(("127.0.0.1", self.port))
        s.sendall(b"GET /lock HTTP/1.1\r\nAuthorization: Bearer geheim\r\n\r\n")
        s.close()
        self.wait(lambda: self.counts.get("handshake"))
        self.wait(lambda: "handshake/" in self.out.getvalue())
        self.assertNotIn("127.0.0.1", self.out.getvalue())
        self.assertNotIn("geheim", self.out.getvalue())
        text = self.metrics()
        self.assertRegex(text, r'handshake_failures_total\{reason="(tls|dropped)"\} 1')
        end = int(text.rsplit(" ", 1)[1])
        self.assertTrue(time.time() < end < time.time() + 2 * 86400)

    def test_a_silent_handshake_counts_as_a_timeout(self):
        self.srv.RequestHandlerClass.timeout = 0.2
        s = socket.create_connection(("127.0.0.1", self.port))
        self.addCleanup(s.close)
        self.wait(lambda: self.counts.get("handshake", "timeout") == 1)

    def test_a_refused_credential_is_counted(self):
        s = nas_cas.CasStore(nas_cas.http_transport("https://127.0.0.1:%d" % self.port, "z" * 24, cafile=self.crt))
        with self.assertRaises(StoreError):
            s.read()
        self.assertEqual(self.counts.get("credential", "wrong"), 1)
        self.assertNotIn("z" * 24, self.metrics() + self.out.getvalue())


class CountLines(unittest.TestCase):
    def test_one_line_per_period_and_nothing_is_lost(self):
        now, out = [0.0], io.StringIO()
        c = nas_cas.Counts(60, out, lambda: now[0])
        for _ in range(500):
            c.add("handshake", "tls")
        self.assertEqual(len(out.getvalue().splitlines()), 1)
        now[0] = 61
        c.flush()
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("handshake/tls=499", lines[1])
        now[0] = 200
        c.flush()   # nothing new: silence
        self.assertEqual(len(out.getvalue().splitlines()), 2)


def _b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _raw_sig(der):
    """openssl's DER signature as the 64 bytes of ES256."""
    out, i = b"", 2
    for _ in range(2):
        n = der[i + 1]
        out += der[i + 2:i + 2 + n].lstrip(b"\0").rjust(32, b"\0")
        i += 2 + n
    return out


class PodCredential(unittest.TestCase):
    """V6: main proves which pod it is with its own service account token; its word alone counts for nothing."""

    ISS, NOW = "https://cluster.test", 1_800_000_000

    @classmethod
    def setUpClass(cls):
        cls.top = tempfile.mkdtemp(prefix="cas-pod-")
        cls.addClassCleanup(shutil.rmtree, cls.top, True)
        cls.keys = os.path.join(cls.top, "keys")
        os.mkdir(cls.keys)
        for name, opt in (("RS256", ["-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048"]),
                          ("ES256", ["-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:prime256v1"]),
                          ("foreign", ["-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048"])):
            key = os.path.join(cls.top, name + ".key")
            subprocess.run(["openssl", "genpkey", *opt, "-out", key], check=True, capture_output=True)
            if name != "foreign":
                subprocess.run(["openssl", "pkey", "-in", key, "-pubout", "-out", os.path.join(cls.keys, name + ".pem")],
                               check=True, capture_output=True)

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="cas-podd-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.now = self.NOW
        self.pods = nas_cas.PodTokens(self.keys, self.ISS, nas_cas.POD_AUDIENCE, "home-automation", "home-assistant",
                                      lambda: self.now)

    def token(self, uid=UID_A, alg="RS256", key=None, head=None, ns="home-automation", sa="home-assistant", **claims):
        c = {"iss": self.ISS, "aud": [nas_cas.POD_AUDIENCE], "exp": self.NOW + 3600, "nbf": self.NOW, "iat": self.NOW,
             "kubernetes.io": {"namespace": ns, "serviceaccount": {"name": sa, "uid": UID_B}, "pod": {"name": "x", "uid": uid}}}
        c.update(claims)
        signed = _b64(json.dumps(head or {"alg": alg}).encode()) + "." + _b64(json.dumps(c).encode())
        sig = subprocess.run(["openssl", "dgst", "-sha256", "-sign", os.path.join(self.top, (key or alg) + ".key")],
                             input=signed.encode(), check=True, capture_output=True).stdout
        return signed + "." + _b64(_raw_sig(sig) if alg == "ES256" else sig)

    def test_a_good_token_gives_the_uid_with_both_key_types(self):
        self.assertEqual(self.pods.uid(self.token()), UID_A)
        for _ in range(8):   # r and s of different lengths
            self.assertEqual(self.pods.uid(self.token(UID_B, "ES256")), UID_B)

    def test_every_wrong_token_is_refused(self):
        good = self.token()
        h, b, sig = good.split(".")
        other = self.token(UID_B).split(".")[1]
        bad = {"another key": self.token(key="foreign"), "issuer": self.token(iss="https://other"),
               "audience": self.token(aud=["https://kubernetes.default.svc"]), "namespace": self.token(ns="default"),
               "account": self.token(sa="default"), "expired": self.token(exp=self.NOW - 61),
               "not yet": self.token(nbf=self.NOW + 61), "uid shape": self.token("home-assistant-0"),
               "swapped body": ".".join((h, other, sig)), "no signature": h + "." + b + ".",
               "alg none": self.token(head={"alg": "none"}), "alg HS256": self.token(head={"alg": "HS256"}),
               "no pod": self.token(**{"kubernetes.io": {"namespace": "home-automation"}}),
               "no expiry": self.token(exp=None), "junk": "x", "junk body": "a.b.c", "list": "a." + _b64(b"[]") + ".c",
               "long": "a" * 5000}
        for why, tok in bad.items():
            self.assertIsNone(self.pods.uid(tok), why)

    def test_a_deeply_nested_token_is_refused_not_a_crash(self):
        deep = _b64(("[" * 1400 + "]" * 1400).encode())
        self.assertIsNone(self.pods.uid("a." + deep + ".c"))
        self.assertIsNone(self.pods.uid(self.token().split(".")[0] + "." + deep + ".c"))

    def test_a_token_that_lives_too_long_or_has_no_iat_is_refused(self):
        self.assertIsNotNone(self.pods.uid(self.token(exp=self.NOW + 25 * 3600)))
        self.assertIsNone(self.pods.uid(self.token(exp=self.NOW + 25 * 3600 + 1)))
        self.assertIsNone(self.pods.uid(self.token(iat=None)))

    def test_a_token_from_the_future_is_refused(self):   # M3: exp minus iat alone accepts iat years ahead
        ahead = 10 * 365 * 86400
        self.assertIsNone(self.pods.uid(self.token(iat=self.NOW + ahead, exp=self.NOW + ahead + 3600)))
        self.assertIsNotNone(self.pods.uid(self.token(iat=self.NOW + 60, exp=self.NOW + 3660)))
        self.assertIsNone(self.pods.uid(self.token(iat=self.NOW + 61, exp=self.NOW + 3661)))

    def test_slot_wait_and_acl_checks_share_one_deadline(self):
        tok = self.token()
        now = [0.0]
        calls = []

        def acquire(timeout):
            now[0] += 1.5
            return True

        def run(cmd, **kw):
            calls.append((cmd[0], kw["timeout"]))
            now[0] += 1
            return subprocess.CompletedProcess(cmd, 0, "It's Linux mode", "")

        with mock.patch.object(nas_cas, "SYNOACL", __file__), mock.patch.object(nas_cas, "time") as clock, \
                mock.patch.object(self.pods, "_slots") as slots, mock.patch.object(subprocess, "run", run):
            clock.monotonic.side_effect = lambda: now[0]
            slots.acquire.side_effect = acquire
            self.assertIsNone(self.pods.uid(tok))
            self.assertEqual(calls, [(__file__, 2.0), (__file__, 1.0)])
            slots.release.assert_called_once()

    def test_openssl_cannot_extend_the_deadline(self):
        tok = self.token()
        for result in (0, 1):
            with self.subTest(result=result), mock.patch.object(nas_cas, "time") as clock, \
                    mock.patch.object(subprocess, "run") as run:
                clock.monotonic.return_value = 0
                def verify(cmd, **kw):
                    clock.monotonic.return_value = self.pods.CHECK_S
                    return subprocess.CompletedProcess(cmd, result)
                run.side_effect = verify
                self.assertIsNone(self.pods.uid(tok))
                run.assert_called_once()

    def test_not_more_than_four_signature_checks_at_the_same_time(self):   # L3
        tok, real = self.token(), subprocess.run
        mu, go, running, peak = threading.Lock(), threading.Event(), [0], [0]

        def held(*a, **kw):
            with mu:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            try:
                go.wait(3)
                return real(*a, **kw)
            finally:
                with mu:
                    running[0] -= 1
        with mock.patch.object(nas_cas.subprocess, "run", held):
            threads = [threading.Thread(target=self.pods.uid, args=(tok,)) for _ in range(12)]
            for t in threads:
                t.start()
            time.sleep(0.5)   # all twelve have had the time to get to openssl
            go.set()
            for t in threads:
                t.join(10)
        self.assertEqual(peak[0], 4)

    def test_a_flood_of_forged_tokens_does_not_keep_the_real_one_out(self):   # M1
        tok, stop, real = self.token(), threading.Event(), subprocess.run
        forged = tok[:tok.rindex(".") + 1] + "A" * 342

        def slow(*a, **kw):   # a NAS that takes its time for one openssl check
            time.sleep(0.05)
            return real(*a, **kw)

        def flood():
            while not stop.is_set():
                self.pods.uid(forged)
        with mock.patch.object(nas_cas.subprocess, "run", slow):
            threads = [threading.Thread(target=flood, daemon=True) for _ in range(16)]
            for t in threads:
                t.start()
            time.sleep(0.3)
            try:
                took = []
                for _ in range(5):
                    start = time.monotonic()
                    self.assertEqual(self.pods.uid(tok), UID_A)
                    took.append(time.monotonic() - start)
            finally:
                stop.set()
                for t in threads:
                    t.join(10)
        self.assertLess(max(took), nas_cas.PodTokens.CHECK_S)

    def test_a_key_with_a_dsm_acl_is_refused(self):   # M4
        def acl(path, tool=None, end=None):
            if str(path).endswith(".pem"):
                raise PermissionError("acl")
        with mock.patch.object(nas_cas, "_no_dsm_acl", acl):
            with self.assertRaises(PermissionError):
                nas_cas.PodTokens(self.keys, self.ISS, "a", "b", "c")

    def test_keys_of_another_user_are_refused(self):   # L4
        tok = self.token()
        self.assertEqual(self.pods.uid(tok), UID_A)
        other = os.stat(self.keys).st_uid + 1
        real = os.stat

        def owned_by_other(path, *a, **kw):
            st = real(path, *a, **kw)
            if not str(path).startswith(self.keys):
                return st
            return os.stat_result(tuple(st)[:4] + (other,) + tuple(st)[5:10])
        with mock.patch.object(nas_cas.os, "stat", owned_by_other):
            with self.assertRaises(PermissionError):
                nas_cas.PodTokens(self.keys, self.ISS, "a", "b", "c")
            self.assertIsNone(self.pods.uid(tok), "changed while running")

    def test_keys_others_can_write_are_refused(self):
        keys = os.path.join(self.dir, "pubkeys")
        shutil.copytree(self.keys, keys)
        pem = os.path.join(keys, "RS256.pem")
        for path, safe in ((keys, 0o755), (pem, 0o644)):
            pods = nas_cas.PodTokens(keys, self.ISS, nas_cas.POD_AUDIENCE, "home-automation", "home-assistant",
                                     lambda: self.now)
            for bit in (0o020, 0o002):
                os.chmod(path, safe | bit)
                with self.assertRaises(PermissionError):
                    nas_cas.PodTokens(keys, self.ISS, "a", "b", "c")
                self.assertIsNone(pods.uid(self.token()), "changed while running")
            os.chmod(path, safe)
            self.assertEqual(pods.uid(self.token()), UID_A)

    def test_a_token_ends(self):
        tok = self.token()
        self.assertEqual(self.pods.uid(tok), UID_A)
        self.now += 3600 + 61
        self.assertIsNone(self.pods.uid(tok))

    def test_no_public_key_is_an_error_at_the_start(self):
        with self.assertRaises(ValueError):
            nas_cas.PodTokens(self.dir, self.ISS, "a", "b", "c")

    def test_a_fixed_main_token_or_no_pod_check_is_refused_by_serve(self):
        crt, key = _cert(self.dir)
        args = dict(same_volume_ok=True, certfile=crt, keyfile=key)
        with self.assertRaisesRegex(ValueError, "fixed token for main"):
            nas_cas.serve(os.path.join(self.dir, "d"), TOK, pods=self.pods, **args)
        with self.assertRaisesRegex(ValueError, "pods is required"):
            nas_cas.serve(os.path.join(self.dir, "d"), {SLIM: TOK[SLIM]}, **args)

    def test_over_https_a_pod_writes_only_its_own_lock(self):
        crt, key = _cert(self.dir)
        srv = nas_cas.serve(os.path.join(self.dir, "d"), {SLIM: TOK[SLIM]}, same_volume_ok=True, certfile=crt,
                            keyfile=key, pods=self.pods, counts=nas_cas.Counts(out=io.StringIO()))
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(srv.core._flock.close)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        url = "https://127.0.0.1:%d" % srv.server_address[1]
        files = {}
        for uid in (UID_A, UID_B):
            files[uid] = os.path.join(self.dir, uid)
            with open(files[uid], "w") as f:
                f.write(self.token(uid))

        def store(uid):
            return open_store({CAS_FLAG: "1", "HA_ALTIJD_NAS_URL": url, "HA_ALTIJD_NAS_CA": crt,
                               "HA_ALTIJD_NAS_TOKEN_FILE": files[uid]})
        slim = nas_cas.CasStore(nas_cas.http_transport(url, TOK[SLIM], cafile=crt))
        slim.read()
        self.assertTrue(slim.swap(None, Record(FREE, 7, 0, 90)))
        a, b = store(UID_A), store(UID_B)
        with self.assertRaisesRegex(StoreError, "403"):   # B's credential, A's name
            b.swap(b.read(), Record(MAIN + "/" + UID_A, 8, 0, 90))
        self.assertTrue(a.swap(a.read(), Record(MAIN + "/" + UID_A, 8, 0, 90)))
        with self.assertRaisesRegex(StoreError, "403"):   # B cannot renew or release A's lock
            b.swap(b.read(), Record(MAIN + "/" + UID_A, 8, 1, 90))
        with self.assertRaisesRegex(StoreError, "403"):
            b.swap(b.read(), Record(FREE, 8, 1, 90, MAIN + "/" + UID_A))
        self.assertTrue(b.swap(b.read(), Record(MAIN + "/" + UID_B, 9, 0, 90)))   # a take in its own name is a normal step
        self.assertTrue(b.swap(b.read(), Record(FREE, 9, 1, 90, MAIN + "/" + UID_B)))
        # the kubelet replaces the file: the same store goes on with the new token
        self.now += 7200
        with self.assertRaisesRegex(StoreError, "401"):
            b.read()
        with open(files[UID_B], "w") as f:
            f.write(self.token(UID_B, exp=self.now + 3600))
        self.assertEqual(b.read().owner, FREE)
        conn = http.client.HTTPSConnection("127.0.0.1", srv.server_address[1], timeout=5,
                                           context=ssl.create_default_context(cafile=crt))
        self.addCleanup(conn.close)
        conn.request("PUT", "/lock", body=b"[" * 2000 + b"]" * 2000, headers={"Authorization": "Bearer " + TOK[SLIM]})
        self.assertEqual(conn.getresponse().status, 400)


class Component(unittest.TestCase):
    """L2: the same component fits Home Assistant and the twin, so a proof on the twin proves something."""

    def test_both_patch_targets_match_main_and_twin(self):
        top = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "kubernetes", "main")
        for name in ("kustomization.yaml", "helmrelease-patch.yaml"):
            with open(os.path.join(top, "components", "ha-altijd", name)) as f:
                targets = re.findall(r"kind: (?:HelmRelease|Deployment)\n\s+name: (\S*\|\S*)", f.read())
            self.assertEqual(len(targets), 1, name)
            for app in ("home-assistant", "ha-twin"):
                self.assertTrue(re.fullmatch(targets[0], app), (name, app))


class FairShare(unittest.TestCase):   # M1
    def test_a_waiter_gets_the_slot_before_the_one_that_released_it(self):
        slots, order = nas_cas.FairSlots(1), []
        self.assertTrue(slots.acquire(1))

        def waiter(name):
            slots.acquire(5)
            order.append(name)
            slots.release()
        threads = [threading.Thread(target=waiter, args=(n,)) for n in range(5)]
        for t in threads:
            t.start()
            time.sleep(0.05)   # arrival order
        slots.release()
        self.assertTrue(slots.acquire(5))   # the releaser asks again at once: it queues behind all five
        self.assertEqual(order, [0, 1, 2, 3, 4])
        for t in threads:
            t.join(5)

    def test_a_waiter_that_gives_up_loses_no_slot(self):
        slots = nas_cas.FairSlots(1)
        self.assertTrue(slots.acquire(1))
        self.assertFalse(slots.acquire(0.01))
        slots.release()
        self.assertTrue(slots.acquire(0.01))
        self.assertFalse(slots.acquire(0.01))

    def test_the_server_is_done_before_the_client_gives_up(self):
        self.assertLess(nas_cas.PodTokens.WAIT_S, nas_cas.PodTokens.CHECK_S)
        self.assertLess(nas_cas.PodTokens.CHECK_S, nas_cas.CLIENT_TIMEOUT_S - 1)
        self.assertEqual(nas_cas.http_transport.__defaults__[0], nas_cas.CLIENT_TIMEOUT_S)


class DsmAcl(unittest.TestCase):   # M4
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def tool(self, text, code=0):
        p = os.path.join(self.dir, "synoacltool")
        with open(p, "w") as f:
            f.write('#!/bin/sh\ncat <<"X"\n%s\nX\nexit %d\n' % (text, code))
        os.chmod(p, 0o755)
        return p

    def test_only_linux_mode_passes(self):
        nas_cas._no_dsm_acl(self.dir, self.tool("(synoacltool.c, 350)It's Linux mode", 255))
        for text in ("ACL version: 1\n  [0] user:x:allow:rwxpdDaARWcCo:fd-- (level:0)", "", "command failed"):
            with self.assertRaises(PermissionError):
                nas_cas._no_dsm_acl(self.dir, self.tool(text))

    def test_without_the_tool_there_is_nothing_to_ask(self):
        nas_cas._no_dsm_acl(self.dir, os.path.join(self.dir, "none"))

    def test_token_file_with_an_acl_is_refused(self):
        path = os.path.join(self.dir, "tokens")
        with open(path, "w") as f:
            f.write('{"slim": "0123456789abcdef"}')
        os.chmod(path, 0o600)
        with mock.patch.object(nas_cas, "SYNOACL", self.tool("ACL version: 1")):
            with self.assertRaises(PermissionError):
                nas_cas.load_tokens(path)


class NasProof(unittest.TestCase):
    """nas_proef.py, the kit for the proof on the real NAS, against a server here."""

    def test_measure_needs_answers_from_each_worker_during_reads(self):
        import nas_proef
        import email.utils

        response = mock.Mock(status=200)
        response.getheader.side_effect = lambda name: email.utils.formatdate(usegmt=True)
        response.read.return_value = b'{"seq":1}'
        sent = threading.local()

        def answer():
            if not getattr(sent, "forged", False):
                return response
            refused = mock.Mock(status=verdict)
            refused.getheader.side_effect = response.getheader.side_effect
            refused.read.return_value = b""
            return refused

        def request(method, path, body, headers):
            bearer = headers.get("Authorization", "")
            sent.forged = bearer.startswith("Bearer real.A")
            if bearer.startswith("Bearer real.A"):
                if not reading.is_set():
                    if not getattr(worker, "warm", False):
                        worker.warm = True
                        return  # warmup answers must not count
                    raise OSError()
                if getattr(worker, "answered", False):
                    completed.wait(2)  # previous answer has been counted
                    worker.answered = False
                    raise OSError()
                if not available.acquire(False):
                    raise OSError()
                worker.answered = True
            elif bearer == "Bearer real.sig":
                if baseline.is_set():
                    reading.set()
                    completed.wait(2)
                baseline.set()

        for active, verdict in ((0, 401), (1, 401), (2, 401), (2, 200), (2, 503)):
            worker, out = threading.local(), io.StringIO()
            baseline, reading = threading.Event(), threading.Event()
            available = threading.Semaphore(active)
            completed = threading.Barrier(active + 1)
            connection = mock.Mock(request=request)
            connection.getresponse.side_effect = answer
            with self.subTest(active=active, verdict=verdict), contextlib.redirect_stdout(out), \
                    mock.patch.object(ssl, "create_default_context"), \
                    mock.patch("builtins.open", mock.mock_open(read_data='{"slim":"s"}')), \
                    mock.patch.object(nas_proef, "pod_credential", return_value="real.sig"), \
                    mock.patch.object(http.client, "HTTPSConnection", return_value=connection):
                rc = nas_proef.measure(".", "https://localhost", floods=2, tries=1)
                passed = active == 2 and verdict == 401
                self.assertEqual(rc, int(not passed), out.getvalue())
                self.assertEqual("PASSED" in out.getvalue(), passed)

    def test_prepare_and_measure(self):
        import nas_proef
        top = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, top)
        d = os.path.join(top, "kit")
        nas_proef.prepare(d, "127.0.0.1")
        pods = nas_cas.PodTokens(os.path.join(d, "pubkeys"), nas_proef.ISSUER, nas_cas.POD_AUDIENCE,
                                 nas_proef.NAMESPACE, nas_proef.ACCOUNT)
        srv = nas_cas.serve(os.path.join(top, "data"), nas_cas.load_tokens(os.path.join(d, "tokens.json")),
                            certfile=os.path.join(d, "tls.crt"), keyfile=os.path.join(d, "tls.key"),
                            same_volume_ok=True, pods=pods)
        self.addCleanup(srv.server_close)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = nas_proef.measure(d, "https://127.0.0.1:%d" % srv.server_port, floods=4, tries=3)
        self.assertEqual(rc, 0, out.getvalue())
        self.assertIn("PASSED", out.getvalue())
        with self.assertRaises(FileExistsError):
            nas_proef.prepare(d, "127.0.0.1")


class StillOff(unittest.TestCase):
    """Red on purpose the moment somebody wires step 4 in. Then: Argus verdict first, and this class goes away."""

    def test_no_manifest_uses_the_lock(self):
        top = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "kubernetes")
        own = (os.path.join("home-automation", "ha-altijd"), os.path.join("components", "ha-altijd"))
        seen, hits = 0, []
        for d, _, names in os.walk(top):
            if d.endswith(own) or os.path.dirname(d).endswith(own):
                continue
            for n in names:
                if n.endswith((".yaml", ".yml", ".json")):
                    seen += 1
                    with open(os.path.join(d, n), encoding="utf-8", errors="replace") as f:
                        hits += [os.path.join(d, n) for line in f
                                 if not line.lstrip().startswith("#") and ("ha-altijd" in line or CAS_FLAG in line)]
        self.assertGreater(seen, 100)
        self.assertEqual(hits, [])


class RecordMetrics(Base):
    def metrics(self):
        with contextlib.closing(http.client.HTTPConnection(*self.srv.server_address, timeout=5)) as conn:
            conn.request("GET", "/metrics")
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            return response.read().decode()

    def test_readable(self):
        self.assertIn("ha_altijd_cas_record_seq 0\n", self.metrics())
        self.seed_free()
        store = self.store()
        self.assertTrue(store.swap(store.read(), Record(MAIN + "/sample", 8, 0, 90)))
        text = self.metrics()
        self.assertIn("ha_altijd_cas_record_ok 1\n", text)
        self.assertIn("ha_altijd_cas_record_seq 2\n", text)
        self.assertNotIn("sample", text)
        self.assertNotIn("owner", text)

    def test_unreadable(self):
        for error in (nas_cas.Refused(503, "private"), OSError("private")):
            with self.subTest(error=error), mock.patch.object(self.srv.core, "get", side_effect=error):
                text = self.metrics()
                self.assertIn("ha_altijd_cas_record_ok 0\n", text)
                self.assertNotIn("ha_altijd_cas_record_seq", text)
                self.assertNotIn("private", text)


class Refusal(unittest.TestCase):
    def raised(self, transport):
        try:
            nas_cas.CasStore(transport).read()
        except StoreError as e:
            return type(e)

    def test_only_the_servers_503_is_a_refusal(self):
        def refused(*a):
            raise ConnectionRefusedError()
        self.assertIs(self.raised(lambda *a: (503, {}, {})), StoreRefused)
        self.assertIs(self.raised(refused), StoreError)
        self.assertIs(self.raised(lambda *a: (500, {}, {})), StoreError)


if __name__ == "__main__":
    unittest.main()
