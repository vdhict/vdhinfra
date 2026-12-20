#!/usr/bin/python3 -I
# Tests for ollama-autoupdate.py. Fakes only: no network, no launchctl, no codesign, no real runtime touched.
# Usage: /usr/bin/python3 -I hack/ops/studio/test_ollama_autoupdate.py
import datetime
import hashlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="au-test-")
os.environ["PKA_OLLAMA_AU_STATE"] = os.path.join(TMP, "state")
spec = importlib.util.spec_from_file_location("au", os.path.join(HERE, "ollama-autoupdate.py"))
au = importlib.util.module_from_spec(spec)
spec.loader.exec_module(au)

UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 12, 10, 2, 30, tzinfo=UTC)
MACHO = b"\xcf\xfa\xed\xfe" + b"\0" * 60


def make_tgz(path, extra=None):
    with tarfile.open(path, "w:gz") as t:
        for name, data in [("ollama", MACHO), ("libggml.1.1.1.dylib", MACHO), ("LICENSE", b"text")]:
            i = tarfile.TarInfo(name); i.size = len(data); i.mode = 0o755; t.addfile(i, io.BytesIO(data))
        s = tarfile.TarInfo("libggml.dylib"); s.type = tarfile.SYMTYPE; s.linkname = "libggml.1.1.1.dylib"; t.addfile(s)
        for e in extra or []:
            t.addfile(e, io.BytesIO(b"x") if e.isfile() else None)
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def release(tag="v0.40.22", sha="0" * 64, size=1, published="2026-12-08T03:00:00Z", **kw):
    r = {"tag_name": tag, "draft": False, "prerelease": False, "published_at": published,
         "assets": [{"name": "ollama-darwin.tgz", "digest": "sha256:" + sha, "size": size,
                     "browser_download_url": "https://example.invalid/ollama-darwin.tgz"},
                    {"name": "sha256sum.txt", "digest": "sha256:" + "1" * 64, "size": 10,
                     "browser_download_url": "https://example.invalid/sha256sum.txt"}]}
    r.update(kw)
    return r


class FakeHost(au.Host):
    """Records every side effect; runtimes and GitHub are dicts."""

    def __init__(self, tgz_src=None, sha=None, rel=None, hour=3):
        super().__init__(self.rec)
        self.lines, self.calls, self.alerts = [], [], []
        self.ver = {11435: "v0.40.21", 11434: "v0.40.21"}
        self.busy = set()
        self.smoke_ok = {"bench": True, "household": True}
        self.flip_ok = True
        self.team = au.TEAM
        self.mtplx_pids = ["676", "676"]
        self.tgz_src, self.sha = tgz_src, sha
        self.rel = rel
        self.hour = hour
        self.sums_text = None
        self.download_bytes = None
        self.hh_check_ok = True
        self.free = 40.0
        self.raise_in = {}  # name -> exception to raise in that step (C1)

    def rec(self, m):
        self.lines.append(m)

    def now(self):
        return NOW

    def local_hour(self):
        return self.hour

    def http_json(self, url, timeout=30):
        if self.rel is None:
            raise OSError("offline")
        return self.rel

    def http_text(self, url, timeout=30):
        return self.sums_text if self.sums_text is not None else "%s  ./ollama-darwin.tgz\n%s  ./ollama-linux.tgz\n" % (self.sha, "2" * 64)

    def download(self, url, dest):
        self.calls.append(("download", url))
        if self.download_bytes is not None:
            open(dest, "wb").write(self.download_bytes)
        else:
            shutil.copy(self.tgz_src, dest)

    def run(self, argv, check=True, env=None, timeout=900):
        self.calls.append(tuple(argv))
        if argv[0] == "/usr/bin/codesign":
            if "-dv" in argv:
                return types.SimpleNamespace(returncode=0, stdout="", stderr="Identifier=ai.ollama.ollama\nTeamIdentifier=%s\n" % self.team)
            if self.team != au.TEAM:
                raise au.Refused("codesign rc=3")
        if argv[0] in ("/usr/bin/tar", "/bin/cp"):
            return super().run(argv, check, env, timeout)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    def version(self, port):
        return self.ver[port]

    def idle(self, port):
        return port not in self.busy

    def plist_tag(self, inst):
        return self.ver[inst["port"]]

    def _maybe_raise(self, step):
        e = self.raise_in.get(step)
        if e is not None:
            raise e

    def hh_ollama_check(self, tag):
        self.calls.append(("hh_check", tag))
        self._maybe_raise("hh_check")
        return self.hh_check_ok

    def flip(self, name, tag):
        self.calls.append(("flip", name, tag))
        if tag != "v0.40.21":
            self._maybe_raise("flip")
        if self.flip_ok or tag in ("v0.40.21",):
            self.ver[au.INSTANCES[name]["port"]] = tag
            return True
        return False

    def smoke(self, inst):
        name = "bench" if inst["port"] == 11435 else "household"
        self.calls.append(("smoke", name))
        self._maybe_raise("smoke")
        return self.smoke_ok[name]

    def mtplx_state(self):
        return self.mtplx_pids.pop(0) if self.mtplx_pids else "676"

    def mtplx_healthy(self):
        self._maybe_raise("mtplx")
        return True

    def paused(self):
        return False

    def free_pct(self):
        return self.free

    def alert(self, title, body):
        self.alerts.append((title, body))
        self._maybe_raise("alert")


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(dir=TMP)
        au.STATE = os.path.join(self.d, "state")
        for n, i in au.INSTANCES.items():
            i["runtime"] = os.path.join(self.d, n)
            os.makedirs(i["runtime"])
        self.tgz = os.path.join(self.d, "src.tgz")
        self.sha = make_tgz(self.tgz)

    def host(self, **kw):
        kw.setdefault("rel", release(sha=self.sha, size=os.path.getsize(self.tgz)))
        return FakeHost(self.tgz, self.sha, **kw)

    def state(self):
        return json.load(open(os.path.join(au.STATE, "state.json")))

    def health(self):
        return json.load(open(os.path.join(au.STATE, "health.json")))

    def flips(self, h):
        return [c for c in h.calls if c[0] == "flip"]


class Pure(unittest.TestCase):
    def test_tag(self):
        self.assertEqual(au.parse_tag("v0.40.21"), (0, 40, 21))
        for t in ("v0.40.21-rc1", "0.40.21", "latest", ""):
            self.assertIsNone(au.parse_tag(t))
        self.assertGreater(au.parse_tag("v0.40.100"), au.parse_tag("v0.40.21"))

    def test_release_refusals(self):
        for r, why in [(release(prerelease=True), "prerelease"), (release(draft=True), "draft"),
                       (release(tag="v0.41.0-rc0"), "vX.Y.Z"), (release(published="2026-12-10T00:00:00Z"), "old")]:
            with self.assertRaisesRegex(au.Refused, why):
                au.pick_release(r, NOW)
        r = release(); r["assets"][0]["digest"] = None
        with self.assertRaisesRegex(au.Refused, "digest"):
            au.pick_release(r, NOW)
        r = release(); r["assets"] = r["assets"][:1]
        with self.assertRaisesRegex(au.Refused, "lacks"):
            au.pick_release(r, NOW)
        self.assertEqual(au.pick_release(release(), NOW)[0], "v0.40.22")

    def test_sums(self):
        self.assertEqual(au.sums_lookup("%s  ./ollama-darwin.tgz\n" % ("a" * 64)), "a" * 64)
        with self.assertRaises(au.Refused):
            au.sums_lookup("%s  ./ollama-darwin.tgz\n%s  ollama-darwin.tgz\n" % ("a" * 64, "b" * 64))
        with self.assertRaises(au.Refused):
            au.sums_lookup("%s  ./ollama-linux.tgz\n" % ("a" * 64))

    def test_members(self):
        def ti(name, typ=tarfile.REGTYPE, link=""):
            i = tarfile.TarInfo(name); i.type = typ; i.linkname = link; return i
        au.check_members([ti("ollama"), ti("lib"), ti("a.dylib", tarfile.SYMTYPE, "a.1.dylib")])
        for bad in [ti("/etc/x"), ti("../x"), ti("a/../../x"), ti("l", tarfile.SYMTYPE, "/usr/lib/x"),
                    ti("l", tarfile.SYMTYPE, "../../x"), ti("h", tarfile.LNKTYPE, "ollama"), ti("dev", tarfile.CHRTYPE)]:
            with self.assertRaises(au.Refused, msg=bad.name):
                au.check_members([bad])

    def test_window_and_health(self):
        self.assertTrue(au.in_hh_window(3)); self.assertTrue(au.in_hh_window(4)); self.assertFalse(au.in_hh_window(5))
        self.assertFalse(au.in_hh_window(2)); self.assertFalse(au.in_hh_window(14))
        h = au.new_health({"last_ok": "x", "consecutive_failures": 2}, False, NOW)
        self.assertEqual((h["last_ok"], h["consecutive_failures"]), ("x", 3))
        h = au.new_health(h, True, NOW)
        self.assertEqual((h["last_ok"], h["consecutive_failures"]), ("2026-12-10T02:30:00Z", 0))


class Runs(Base):
    def test_dry_run_changes_nothing(self):
        h = self.host()
        self.assertEqual(au.run_once(h, True), 0)
        self.assertFalse(os.path.exists(au.STATE))
        self.assertEqual([c for c in h.calls if c[0] in ("flip", "download")], [])
        self.assertEqual(h.alerts, [])

    def test_noop_when_current(self):
        h = self.host(rel=release(tag="v0.40.21", sha=self.sha))
        self.assertEqual(au.run_once(h, False), 0)
        self.assertEqual(self.flips(h), [])
        self.assertEqual(self.health()["consecutive_failures"], 0)
        self.assertEqual(h.alerts, [])

    def test_bench_happy_path(self):
        h = self.host()
        self.assertEqual(au.run_once(h, False), 0)
        self.assertEqual(self.flips(h), [("flip", "bench", "v0.40.22")])
        self.assertTrue(os.path.isfile(os.path.join(self.d, "bench", "v0.40.22", "ollama")))
        self.assertTrue(os.path.isfile(os.path.join(self.d, "bench", "dl-v0.40.22", "ollama-darwin.tgz")))
        req = [c for c in h.calls if c[0] == "/usr/bin/codesign" and "-R=" + au.REQUIREMENT in c]
        self.assertEqual(len(req), 2)  # both Mach-O files, not the licence text
        s = self.state()
        self.assertEqual((s["candidate"], s["candidate_sha256"]), ("v0.40.22", self.sha))
        self.assertEqual(h.ver[11434], "v0.40.21")  # household never in the same run
        self.assertEqual(len(h.alerts), 1)

    def test_sha_mismatch_refuses_before_flip(self):
        for case in ("api", "sums", "download"):
            h = self.host()
            if case == "api":
                h.rel = release(sha="f" * 64, size=os.path.getsize(self.tgz))
            elif case == "sums":
                h.sums_text = "%s  ./ollama-darwin.tgz\n" % ("e" * 64)
            else:
                h.download_bytes = b"tampered"
            with self.assertRaises(au.Refused, msg=case):
                au.run_once(h, False)
            self.assertEqual(self.flips(h), [], case)
            self.assertFalse(os.path.exists(os.path.join(self.d, "bench", "v0.40.22")), case)

    def test_wrong_team_refuses_and_discards_partial(self):
        h = self.host(); h.team = "AAAAAAAAAA"
        with self.assertRaises(au.Refused):
            au.run_once(h, False)
        self.assertEqual(self.flips(h), [])
        self.assertFalse(os.path.exists(os.path.join(self.d, "bench", "v0.40.22")))
        self.assertFalse(os.path.exists(os.path.join(self.d, "bench", "v0.40.22.partial")))
        self.assertTrue(os.listdir(os.path.join(au.STATE, "discard")))

    def test_evil_tar_refused(self):
        e = tarfile.TarInfo("../escape"); e.size = 1
        self.sha = make_tgz(self.tgz, [e])
        h = self.host()
        with self.assertRaisesRegex(au.Refused, "escapes"):
            au.run_once(h, False)
        self.assertEqual(self.flips(h), [])

    def test_bench_red_flips_back_and_marks_bad(self):
        h = self.host(); h.smoke_ok["bench"] = False
        self.assertEqual(au.run_once(h, False), 1)
        self.assertEqual(self.flips(h), [("flip", "bench", "v0.40.22"), ("flip", "bench", "v0.40.21")])
        self.assertEqual(h.ver[11435], "v0.40.21")
        self.assertIn("v0.40.22", self.state()["bad"])
        self.assertEqual(self.health()["consecutive_failures"], 1)
        h2 = self.host()
        au.run_once(h2, False)
        self.assertEqual(self.flips(h2), [])  # a bad tag is never retried

    def test_cooldown_window_and_household(self):
        au.run_once(self.host(), False)
        h = self.host(); h.ver[11435] = "v0.40.22"
        au.run_once(h, False)                                 # same night: cooling
        self.assertEqual(self.flips(h), [])
        self.assertIn("cooling", self.state()["last_result"])
        global NOW
        saved = NOW
        try:
            NOW = saved + datetime.timedelta(hours=48)
            h = self.host(hour=14); h.ver[11435] = "v0.40.22"
            au.run_once(h, False)                             # cooled, but daytime
            self.assertEqual(self.flips(h), [])
            h = self.host(hour=3); h.ver[11435] = "v0.40.22"; h.busy.add(11434)
            au.run_once(h, False)                             # night, but :11434 busy
            self.assertEqual(self.flips(h), [])
            h = self.host(hour=3, rel=release(tag="v0.40.23", sha=self.sha)); h.ver[11435] = "v0.40.22"
            self.assertEqual(au.run_once(h, False), 0)        # night: household first, even with a newer release out
            self.assertEqual(self.flips(h), [("flip", "household", "v0.40.22")])
            self.assertTrue(os.path.isfile(os.path.join(self.d, "household", "v0.40.22", "ollama")))
            self.assertNotIn("candidate", self.state())
        finally:
            NOW = saved

    def test_household_red_flips_back(self):
        au.run_once(self.host(), False)
        global NOW
        saved = NOW
        try:
            NOW = saved + datetime.timedelta(hours=49)
            h = self.host(hour=3); h.ver[11435] = "v0.40.22"; h.mtplx_pids = ["676", "999"]  # MTPLX restarted
            self.assertEqual(au.run_once(h, False), 1)
            self.assertEqual(self.flips(h), [("flip", "household", "v0.40.22"), ("flip", "household", "v0.40.21")])
            self.assertEqual(h.ver[11434], "v0.40.21")
            self.assertIn("v0.40.22", self.state()["bad"])
            self.assertIn("rood", h.alerts[-1][0])
        finally:
            NOW = saved

    def test_github_down_still_allows_household(self):
        au.run_once(self.host(), False)
        global NOW
        saved = NOW
        try:
            NOW = saved + datetime.timedelta(hours=50)
            h = self.host(hour=4, rel=None); h.rel = None; h.ver[11435] = "v0.40.22"
            self.assertEqual(au.run_once(h, False), 0)
            self.assertEqual(self.flips(h), [("flip", "household", "v0.40.22")])
        finally:
            NOW = saved


class Conditions(Base):
    """Argus C1-C3, one test (or more) per condition (C4)."""

    def cooled_household(self, **kw):
        """Bench takes v0.40.22 now; the clock then moves 49 h on (restored after the test); night, bench serves it."""
        global NOW
        au.run_once(self.host(), False)
        start = NOW
        self.addCleanup(lambda: globals().__setitem__("NOW", start))
        NOW = start + datetime.timedelta(hours=49)
        h = self.host(hour=3, **kw); h.ver[11435] = "v0.40.22"
        return h

    def test_c1_timeout_in_bench_smoke_flips_back_and_marks_bad(self):
        h = self.host(); h.raise_in["smoke"] = au.subprocess.TimeoutExpired("x", 300)
        self.assertEqual(au.run_once(h, False), 1)
        self.assertEqual(self.flips(h), [("flip", "bench", "v0.40.22"), ("flip", "bench", "v0.40.21")])
        self.assertIn("v0.40.22", self.state()["bad"])

    def test_c1_exception_in_flip_flips_back(self):
        h = self.host(); h.raise_in["flip"] = au.subprocess.TimeoutExpired("zsh", 180)
        self.assertEqual(au.run_once(h, False), 1)
        self.assertEqual(self.flips(h)[-1], ("flip", "bench", "v0.40.21"))
        self.assertIn("v0.40.22", self.state()["bad"])

    def test_c1_household_timeout_in_mtplx_and_hh_check_flip_back(self):
        for step in ("mtplx", "hh_check", "smoke"):
            self.setUp()
            h = self.cooled_household(); h.raise_in[step] = au.subprocess.TimeoutExpired("sh", 180)
            self.assertEqual(au.run_once(h, False), 1, step)
            self.assertEqual(self.flips(h), [("flip", "household", "v0.40.22"), ("flip", "household", "v0.40.21")], step)
            self.assertEqual(h.ver[11434], "v0.40.21", step)
            self.assertIn("v0.40.22", self.state()["bad"], step)

    def test_c1_hung_alert_keeps_bad_on_disk(self):
        h = self.host(); h.smoke_ok["bench"] = False; h.raise_in["alert"] = au.subprocess.TimeoutExpired("pka-alert", 60)
        self.assertEqual(au.run_once(h, False), 1)
        self.assertIn("v0.40.22", self.state()["bad"])
        self.assertEqual(self.health()["consecutive_failures"], 1)
        h2 = self.host()
        au.run_once(h2, False)
        self.assertEqual(self.flips(h2), [])  # not retried the next night

    def test_c1_run_converts_timeout(self):
        p = au.Host(lambda m: None).run(["/bin/sleep", "5"], check=False, timeout=0.2)
        self.assertEqual(p.returncode, 124)
        with self.assertRaisesRegex(au.Refused, "timed out"):
            au.Host(lambda m: None).run(["/bin/sleep", "5"], check=True, timeout=0.2)

    def test_c2_empty_model_list_is_red(self):
        logs = []
        self.assertFalse(au.Host(logs.append).smoke({"port": 11435, "models": []}))
        saved = au.INSTANCES["household"]["models"]
        au.INSTANCES["household"]["models"] = []
        try:
            h = self.host()
            with self.assertRaisesRegex(au.Refused, "empty"):
                au.run_once(h, False)
            self.assertEqual(self.flips(h), [])
        finally:
            au.INSTANCES["household"]["models"] = saved

    def test_c2_models_json_empty_list_refused(self):
        home = tempfile.mkdtemp(dir=TMP)
        cfg = os.path.join(home, ".config", "pka-ollama-autoupdate"); os.makedirs(cfg)
        json.dump({"household": []}, open(os.path.join(cfg, "models.json"), "w"))
        env = dict(os.environ, HOME=home)
        code = ("import importlib.util,sys;s=importlib.util.spec_from_file_location('a',sys.argv[1]);m=importlib.util.module_from_spec(s);"
                "s.loader.exec_module(m);print(len(m.INSTANCES['household']['models']))")
        out = au.subprocess.run([sys.executable, "-I", "-c", code, os.path.join(HERE, "ollama-autoupdate.py")],
                                env=env, capture_output=True, text=True).stdout.strip()
        self.assertEqual(out, "0")  # the override lands, and run_once refuses an empty list (test above)

    def test_c3_exposed_bind_check_red_flips_back(self):
        h = self.cooled_household(); h.hh_check_ok = False
        self.assertEqual(au.run_once(h, False), 1)
        self.assertIn(("hh_check", "v0.40.22"), h.calls)
        self.assertEqual(self.flips(h), [("flip", "household", "v0.40.22"), ("flip", "household", "v0.40.21")])
        self.assertIn("v0.40.22", self.state()["bad"])

    def test_c3_household_green_needs_hh_check(self):
        h = self.cooled_household()
        self.assertEqual(au.run_once(h, False), 0)
        self.assertIn(("hh_check", "v0.40.22"), h.calls)

    def test_c3_shadow_check_uses_running_version_and_real_rc(self):
        home = tempfile.mkdtemp(dir=TMP)
        b, l = os.path.join(home, "bin"), os.path.join(home, "lib"); os.makedirs(b); os.makedirs(l)
        common = "# owners' file\nHH_PORT=11434\nHH_VERSION=0.34.0\nHH_TEAM=3MU9H2V9Y9\n"
        open(os.path.join(l, "common.sh"), "w").write(common)
        open(os.path.join(l, "listen-verdict.sh"), "w").write("true\n")
        open(os.path.join(b, "check-household-ollama"), "w").write(
            '#!/bin/sh\nHERE="$(cd "$(dirname "$0")/.." && pwd)"\n. "$HERE/lib/common.sh"\n'
            'echo "expect $HH_VERSION"; [ "$HH_VERSION" = "$WANT" ] && exit 0; echo FAILED; exit 1\n')
        saved = (au.HH_CHECK, au.HH_LIB)
        au.HH_CHECK, au.HH_LIB = os.path.join(b, "check-household-ollama"), l
        try:
            logs = []
            host = au.Host(logs.append)
            os.environ["WANT"] = "0.40.22"
            self.assertTrue(host.hh_ollama_check("v0.40.22"))
            os.environ["WANT"] = "0.34.0"
            self.assertFalse(host.hh_ollama_check("v0.40.22"))   # rc 1 is captured as red, not a pipeline 0
            self.assertIn("rc=1", logs[-1])
            self.assertEqual(open(os.path.join(l, "common.sh")).read(), common)  # owners' file untouched
            open(os.path.join(l, "common.sh"), "w").write(common + "HH_VERSION=0.1.0\n")
            with self.assertRaisesRegex(au.Refused, "2 HH_VERSION"):
                host.hh_ollama_check("v0.40.22")
        finally:
            au.HH_CHECK, au.HH_LIB = saved
            os.environ.pop("WANT", None)


class Wq339(Base):
    def test_low_disk_skips_bench_download_and_flip(self):
        h = self.host(); h.free = 14.9
        self.assertEqual(au.run_once(h, False), 1)
        self.assertEqual([c for c in h.calls if c[0] in ("flip", "download")], [])
        self.assertFalse(os.path.exists(os.path.join(self.d, "bench", "v0.40.22")))
        hl = self.health()
        self.assertEqual((hl["skipped"], hl["disk_free_pct"], hl["consecutive_failures"]), ("disk", 14.9, 1))
        self.assertIn("skipped: disk", hl["result"])
        self.assertEqual(len(h.alerts), 1)
        self.assertIn("schijf", h.alerts[0][0])
        self.assertNotIn("bad", self.state())  # not marked bad: it runs once there is room
        h2 = self.host()                        # room again -> the same release goes ahead
        self.assertEqual(au.run_once(h2, False), 0)
        self.assertEqual(self.flips(h2), [("flip", "bench", "v0.40.22")])
        self.assertNotIn("skipped", self.health())

    def test_low_disk_skips_household_flip(self):
        global NOW
        au.run_once(self.host(), False)
        start = NOW
        self.addCleanup(lambda: globals().__setitem__("NOW", start))
        NOW = start + datetime.timedelta(hours=49)
        h = self.host(hour=3); h.ver[11435] = "v0.40.22"; h.free = 10.0
        self.assertEqual(au.run_once(h, False), 1)
        self.assertEqual(self.flips(h), [])
        self.assertEqual(self.state()["candidate"], "v0.40.22")
        self.assertEqual(self.health()["skipped"], "disk")

    def test_low_disk_noop_night_stays_green(self):
        h = self.host(rel=release(tag="v0.40.21", sha=self.sha)); h.free = 5.0
        self.assertEqual(au.run_once(h, False), 0)
        self.assertEqual(h.alerts, [])
        self.assertEqual(self.health()["disk_free_pct"], 5.0)

    def test_low_disk_dry_run_reports_and_writes_nothing(self):
        h = self.host(); h.free = 12.0
        self.assertEqual(au.run_once(h, True), 0)
        self.assertFalse(os.path.exists(au.STATE))
        self.assertEqual(h.alerts, [])

    def test_free_pct_real_statvfs(self):
        pct = au.Host(lambda m: None).free_pct()
        self.assertTrue(0.0 <= pct <= 100.0)

    def test_attachments_describe_model_in_household_smoke(self):
        self.assertIn("qwen3-vl:8b-instruct", au.INSTANCES["household"]["models"])
        h = self.host()
        seen = []
        h.api = lambda port, path, body=None, timeout=300: (seen.append(body["model"]) or {"done": True, "eval_count": 1})
        self.assertTrue(au.Host.smoke(h, au.INSTANCES["household"]))
        self.assertIn("qwen3-vl:8b-instruct", seen)


class Wq343DiskMeasurementFails(Base):
    """wq-343 (Argus, non-blocking): the disk measurement itself failing must be a loud failed run, never a silent
    skip or a green run, and must not flip, download or leave the lock behind."""

    def run_main(self, exc):
        h = self.host()
        def boom():
            raise exc
        h.free_pct = boom
        saved = (au.Host, au.HOME)
        au.HOME = self.d
        os.makedirs(os.path.join(self.d, "Library", "Logs"))
        au.Host = lambda log: h
        try:
            rc = au.main([])
        finally:
            au.Host, au.HOME = saved
        return rc, h

    def check(self, exc, needle):
        rc, h = self.run_main(exc)
        self.assertEqual(rc, 1)
        self.assertEqual([c for c in h.calls if c[0] in ("flip", "download")], [])
        hl = self.health()
        self.assertEqual(hl["consecutive_failures"], 1)
        self.assertIn("FAILED", hl["result"])
        self.assertIn(needle, hl["result"])
        self.assertNotIn("skipped", hl)
        self.assertEqual(len(h.alerts), 1)
        self.assertIn("gefaald", h.alerts[0][0])
        self.assertFalse(os.path.exists(os.path.join(au.STATE, "lock")))   # lock released

    def test_statvfs_oserror_is_a_failed_run(self):
        self.check(OSError(2, "No such file or directory"), "No such file")

    def test_zero_blocks_is_a_failed_run(self):
        self.check(ZeroDivisionError("float division by zero"), "division")

    def test_next_night_recovers(self):
        self.run_main(OSError(5, "Input/output error"))
        h = self.host()
        self.assertEqual(au.run_once(h, False), 0)
        self.assertEqual(self.health()["consecutive_failures"], 0)


class Wq339Bench(Base):
    def test_attachments_describe_model_in_bench_smoke(self):
        self.assertIn("qwen3-vl:8b-instruct", au.INSTANCES["bench"]["models"])
        h = self.host()
        seen = []
        h.api = lambda port, path, body=None, timeout=300: (seen.append((port, body["model"])) or {"done": True, "eval_count": 1})
        self.assertTrue(au.Host.smoke(h, au.INSTANCES["bench"]))
        self.assertIn((11435, "qwen3-vl:8b-instruct"), seen)

    def test_attachments_model_red_at_bench_flips_back(self):
        h = self.host()
        h.api = lambda port, path, body=None, timeout=300: (
            {"error": "model failed to load"} if body["model"] == "qwen3-vl:8b-instruct" else {"done": True, "eval_count": 1})
        h.smoke = lambda inst: au.Host.smoke(h, inst)
        self.assertEqual(au.run_once(h, False), 1)
        self.assertEqual(self.flips(h), [("flip", "bench", "v0.40.22"), ("flip", "bench", "v0.40.21")])
        self.assertIn("v0.40.22", self.state()["bad"])


class Guard(unittest.TestCase):
    def test_flip_script_pin(self):
        repo_flip = os.path.join(HERE, "..", "chg-2026-12-01-003-ollama-flip.sh")
        self.assertEqual(au.sha256_file(repo_flip), au.FLIP_SHA256)

    def test_no_rm_in_script(self):
        src = open(os.path.join(HERE, "ollama-autoupdate.py")).read()
        for word in ("shutil.rmtree", "os.remove(", "os.unlink(", '"rm"', "'rm'", "/bin/rm"):
            self.assertNotIn(word, src)

    def test_plist_not_loaded_and_well_formed(self):
        import plistlib
        p = plistlib.load(open(os.path.join(HERE, "com.sander.pka-ollama-autoupdate.plist"), "rb"))
        self.assertEqual(p["StartCalendarInterval"], {"Hour": 3, "Minute": 30})
        self.assertNotIn("RunAtLoad", p)
        self.assertEqual(p["ProgramArguments"][:2], ["/usr/bin/python3", "-I"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
