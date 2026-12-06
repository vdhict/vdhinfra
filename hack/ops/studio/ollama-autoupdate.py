#!/usr/bin/python3 -I
# pka:summary=Daily 03:30 on the Studio: verify the latest stable Ollama release, canary it on bench :11435, then after a 48 h cool-down on household :11434, auto flip-back on a red smoke test
# tsk-2026-12-06-978 (Larry 034434), chg-2026-12-05-001 (studio.ollama), AGR-029 (outdated is a defect).
# NOT ENABLED until Argus has reviewed the supply-chain path (download + sha256 + codesign). Do not load the plist before.
#
# Usage (on the Studio, as the login user):
#   ollama-autoupdate.py --dry-run   query GitHub + both runtimes, print the plan; downloads, flips, writes, alerts nothing
#   ollama-autoupdate.py             one real run (what launchd does at 03:30)
#   ollama-autoupdate.py --check-household   read-only: check-household-ollama against the version :11434 serves
# Tests: /usr/bin/python3 -I hack/ops/studio/test_ollama_autoupdate.py  (fakes only; no network, no launchctl)
#
# One run does at most ONE flip, in this order:
#   1. latest = GET api.github.com/repos/ollama/ollama/releases/latest. Accept only draft=false, prerelease=false,
#      tag ^vX.Y.Z$, published >= MIN_RELEASE_AGE_H ago (a release pulled within a day never reaches us).
#   2. HOUSEHOLD step (only 03:00-05:00 Europe/Amsterdam): the candidate has run on bench for >= COOLDOWN_H with its
#      smoke green, bench still serves it, household is older, :11434 idle, household not paused (triage interlock).
#      Install the household copy (same verification), flip, smoke every household model + MTPLX untouched
#      (same pid, check-household-mtplx --read-only) + check-household-ollama (bind, listener pid, env drift).
#      Red, an exception or a timeout anywhere -> flip back to the previous version + mark the tag bad.
#   3. otherwise BENCH step: latest > bench, not marked bad, no candidate still cooling, :11435 idle.
#      Download into a fresh dir, size + sha256 must equal BOTH the release API asset digest AND sha256sum.txt,
#      tar members checked (regular files/dirs, relative symlinks inside the tree only), extracted into <tag>.partial,
#      EVERY Mach-O must satisfy the Developer-ID requirement for team 3MU9H2V9Y9 (codesign --strict + -R) and the
#      main binary's `codesign -dv` must show Identifier=ai.ollama.ollama + TeamIdentifier=3MU9H2V9Y9; only then
#      renamed to <tag>. Flip via ollama-flip.sh (its sha256 is pinned here), smoke, red -> flip back + mark bad.
# Never deletes: rejected downloads/partials are moved to $STATE/discard/. Old runtimes stay for rollback.
# Notifies only through `pka-alert --info` (TEAM channel, low priority; pka-alert clamps 23:00-07:00 to silent).
# Health file for the pka heartbeat: $STATE/health.json {last_run,last_ok,consecutive_failures,...}
#   wires.conf rows to add when enabled:
#   vdhllmsrv01|ollama-autoupdate|122400|jsonfield:$HOME/.local/state/pka-ollama-autoupdate/health.json:last_ok
#   vdhllmsrv01|ollama-autoupdate-failing|1|failcount:$HOME/.local/state/pka-ollama-autoupdate/health.json:consecutive_failures
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

HOME = os.path.expanduser("~")
REPO = "ollama/ollama"
ASSET = "ollama-darwin.tgz"
SUMS = "sha256sum.txt"
TEAM = "3MU9H2V9Y9"
IDENT = "ai.ollama.ollama"
# Developer ID only (Argus R1): intermediate = Developer ID CA, leaf = Developer ID Application, OU = Ollama's team.
# Measured 2026-12-06: all 32 Mach-O in v0.40.21 satisfy it; a wrong OU fails (rc 3).
REQUIREMENT = ('anchor apple generic and certificate 1[field.1.2.840.113635.100.6.2.6] exists and '
               'certificate leaf[field.1.2.840.113635.100.6.1.13] exists and certificate leaf[subject.OU] = "%s"' % TEAM)
MIN_FREE_PCT = 15.0  # wq-339: below this on the data volume, no download and no flip ("skipped: disk")
SMOKE_BUDGET_S = 1200  # Argus R3: wall-clock cap on one smoke run (all models together)
HH_CHECK = os.path.join(HOME, "household-ai", "bin", "check-household-ollama")
HH_LIB = os.path.join(HOME, "household-ai", "lib")
MIN_RELEASE_AGE_H = 24
COOLDOWN_H = 48
HH_WINDOW = (3, 5)  # local hours [start, end): a deliberate household change only at night
FLIP = os.path.join(HOME, "local-bench", "ollama-flip.sh")
# sha256 of vdhinfra hack/ops/chg-2026-12-01-003-ollama-flip.sh; a changed flip script stops the job.
FLIP_SHA256 = "f0b9d3ca932ce64ac33bfee2ed3c040d4359e408960a03099cd76e1ab86d0821"
STATE = os.environ.get("PKA_OLLAMA_AU_STATE", os.path.join(HOME, ".local", "state", "pka-ollama-autoupdate"))
ALERT = os.path.join(HOME, "pka-alert", "bin", "pka-alert")
MTPLX_CHECK = os.path.join(HOME, "household-ai", "bin", "check-household-mtplx")
HH_PAUSED = os.path.join(HOME, "household-ai", "state", "household-paused")
PROMPT = "Reply with the single word OK."  # fixed, synthetic, neutral

INSTANCES = {
    "bench": {
        "port": 11435, "label": "com.sander.pka-local-bench-ollama",
        "runtime": os.path.join(HOME, "local-bench", "runtime"),
        # qwen3-vl:8b-instruct too (attachments DESCRIBE_MODEL): same model store as household (measured 2026-12-06),
        # so a fault on it is caught at bench, not only at the household flip.
        "models": ["qwen4:35b-a3b", "qwen3.6:35b-a3b-mtp-64k", "qwen3:30b-a3b", "qwen3-vl:8b-instruct"],
    },
    "household": {
        "port": 11434, "label": "com.sander.pka-household-ollama",
        "runtime": os.path.join(HOME, "household-ai", "runtime", "ollama"),
        # household-ai PINS.md rows + the pinned glm-ocr and the mtp-64k variant measured 2026-12-06
        # qwen3-vl:8b-instruct = DESCRIBE_MODEL of the attachments route (bijlagen server.py:33), wq-339
        "models": ["qwen3-vl:8b", "qwen3-vl:8b-instruct", "qwen3.5:9b", "qwen3.8:27b", "qwen3:30b-a3b", "qwen3.6:35b-a3b-mtp-q4_K_M",
                   "qwen3.6:35b-a3b-mtp-64k", "glm-ocr:pin-89d735dd"],
    },
}

# Optional override, so a model list change is not a code change: {"bench": [...], "household": [...]}
_MODELS = os.path.join(HOME, ".config", "pka-ollama-autoupdate", "models.json")
if os.path.isfile(_MODELS):
    for _k, _v in json.load(open(_MODELS)).items():
        if _k in INSTANCES and isinstance(_v, list) and all(isinstance(x, str) for x in _v):
            INSTANCES[_k]["models"] = _v

TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")


class Refused(Exception):
    """A verification failed: nothing is flipped."""


# ---------------------------------------------------------------- pure helpers (unit tested)
def parse_tag(tag):
    m = TAG_RE.match(tag or "")
    return tuple(int(x) for x in m.groups()) if m else None


def utc(ts):
    return datetime.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)


def iso(dt):
    return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def pick_release(rel, now):
    """Return (tag, asset_dict, sums_asset_dict) for an acceptable stable release, else raise Refused."""
    if rel.get("draft") or rel.get("prerelease"):
        raise Refused("latest is draft/prerelease")
    tag = rel.get("tag_name", "")
    if not parse_tag(tag):
        raise Refused("tag %r is not vX.Y.Z" % tag)
    age_h = (now - utc(rel["published_at"])).total_seconds() / 3600
    if age_h < MIN_RELEASE_AGE_H:
        raise Refused("release %s only %.1f h old (< %d h)" % (tag, age_h, MIN_RELEASE_AGE_H))
    assets = {a.get("name"): a for a in rel.get("assets", [])}
    if ASSET not in assets or SUMS not in assets:
        raise Refused("release %s lacks %s or %s" % (tag, ASSET, SUMS))
    d = assets[ASSET].get("digest") or ""
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", d):
        raise Refused("asset digest missing or not sha256")
    return tag, assets[ASSET], assets[SUMS]


def sums_lookup(text, name=ASSET):
    hits = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") in (name, "./" + name) and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            hits.append(parts[0])
    if len(hits) != 1:
        raise Refused("%s has %d entries for %s" % (SUMS, len(hits), name))
    return hits[0]


def check_members(members):
    """Tar members: regular files, dirs and relative symlinks that stay inside the tree. Anything else refuses."""
    for m in members:
        n = m.name
        parts = n.replace("\\", "/").split("/")
        if n.startswith("/") or ".." in parts:
            raise Refused("tar member escapes: %s" % n)
        if m.issym():
            t = m.linkname
            tparts = os.path.normpath(os.path.join(os.path.dirname(n), t)).split("/")
            if t.startswith("/") or tparts[0] == ".." or ".." in tparts:
                raise Refused("tar symlink escapes: %s -> %s" % (n, t))
        elif not (m.isfile() or m.isdir()):
            raise Refused("tar member type not allowed: %s" % n)


def cooled(state, now):
    c = state.get("candidate")
    if not c or not state.get("candidate_bench_ok_at"):
        return False
    return (now - utc(state["candidate_bench_ok_at"])).total_seconds() >= COOLDOWN_H * 3600


def in_hh_window(local_hour):
    return HH_WINDOW[0] <= local_hour < HH_WINDOW[1]


def plan(state, latest, bench_v, hh_v, now, local_hour, bench_idle, hh_idle, hh_paused):
    """Decide one action: ('household', tag) | ('bench', tag) | ('none', reason)."""
    cand = state.get("candidate")
    bad = set(state.get("bad", []))
    if cand and cand not in bad and parse_tag(cand) > parse_tag(hh_v):
        if not cooled(state, now):
            return ("none", "candidate %s cooling on bench until %s" % (
                cand, iso(utc(state["candidate_bench_ok_at"]) + datetime.timedelta(hours=COOLDOWN_H))
                if state.get("candidate_bench_ok_at") else "bench smoke"))
        if bench_v != cand:
            return ("none", "bench no longer serves candidate %s (serves %s)" % (cand, bench_v))
        if not in_hh_window(local_hour):
            return ("none", "candidate %s ready; household only %02d:00-%02d:00" % (cand, HH_WINDOW[0], HH_WINDOW[1]))
        if hh_paused:
            return ("none", "household paused (triage interlock)")
        if not hh_idle:
            return ("none", "household :11434 busy, deferred")
        return ("household", cand)
    if latest is None:
        return ("none", "no acceptable release")
    if latest in bad:
        return ("none", "latest %s is marked bad" % latest)
    if parse_tag(latest) <= parse_tag(bench_v):
        return ("none", "bench %s is current (latest %s)" % (bench_v, latest))
    if not bench_idle:
        return ("none", "bench :11435 busy, deferred")
    return ("bench", latest)


def new_health(old, ok, now, **extra):
    h = {"last_run": iso(now), "last_ok": old.get("last_ok"),
         "consecutive_failures": int(old.get("consecutive_failures") or 0)}
    if ok:
        h["last_ok"], h["consecutive_failures"] = iso(now), 0
    else:
        h["consecutive_failures"] += 1
    h.update(extra)
    return {k: v for k, v in h.items() if v is not None}


# ---------------------------------------------------------------- side effects (faked in tests)
class Host:
    def __init__(self, log):
        self.log = log

    def now(self):
        return datetime.datetime.now(datetime.timezone.utc)

    def local_hour(self):
        return time.localtime().tm_hour

    def http_json(self, url, timeout=30):
        req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "studio-autoupdate"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)

    def http_text(self, url, timeout=30):
        return self.run(["/usr/bin/curl", "-sfL", "--proto", "=https", "--max-time", str(timeout), url]).stdout

    def download(self, url, dest):
        self.run(["/usr/bin/curl", "-sfL", "--proto", "=https", "--max-time", "900", "-o", dest, url])

    def run(self, argv, check=True, env=None, timeout=900):
        try:
            p = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=timeout)
        except subprocess.TimeoutExpired:
            if check:
                raise Refused("%s timed out after %d s" % (os.path.basename(argv[0]), timeout))
            return subprocess.CompletedProcess(argv, 124, "", "timeout after %d s" % timeout)
        if check and p.returncode != 0:
            raise Refused("%s rc=%d %s" % (os.path.basename(argv[0]), p.returncode, (p.stderr or p.stdout).strip()[-200:]))
        return p

    def api(self, port, path, body=None, timeout=300):
        url = "http://127.0.0.1:%d%s" % (port, path)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)

    def version(self, port):
        try:
            return "v" + self.api(port, "/api/version", timeout=5)["version"]
        except Exception:
            return None

    def idle(self, port):
        try:
            return self.api(port, "/api/ps", timeout=10).get("models") == []
        except Exception:
            return False

    def plist_tag(self, inst):
        f = os.path.join(HOME, "Library", "LaunchAgents", inst["label"] + ".plist")
        b = self.run(["/usr/libexec/PlistBuddy", "-c", "Print :ProgramArguments:0", f]).stdout.strip()
        return os.path.basename(os.path.dirname(b))

    def flip(self, name, tag):
        if sha256_file(FLIP) != FLIP_SHA256:
            raise Refused("ollama-flip.sh sha256 differs from the pin")
        p = self.run(["/bin/zsh", FLIP, name, tag], check=False, timeout=180)
        self.log("flip %s %s rc=%d %s" % (name, tag, p.returncode, p.stdout.strip().replace("\n", " | ")))
        return p.returncode == 0

    def smoke(self, inst):
        if not inst["models"]:
            self.log("smoke :%d RED: empty model list" % inst["port"])  # Argus C2: nothing tested is not green
            return False
        ok, end = True, time.time() + SMOKE_BUDGET_S
        for m in inst["models"]:
            t0 = time.time()
            left = end - t0
            try:
                if left < 5:
                    raise TimeoutError("smoke budget %d s spent" % SMOKE_BUDGET_S)
                r = self.api(inst["port"], "/api/generate", {
                    "model": m, "prompt": PROMPT, "stream": False, "think": False, "keep_alive": 0,
                    "options": {"num_predict": 1, "temperature": 0, "seed": 1}}, timeout=min(300, left))
                good = r.get("done") is True and int(r.get("eval_count") or 0) >= 1 and not r.get("error")
            except Exception as e:  # noqa: BLE001 - every failure is a red smoke
                good, r = False, {"error": type(e).__name__}
            self.log("smoke :%d %s %s %d ms" % (inst["port"], m, "OK" if good else "FAIL", (time.time() - t0) * 1000))
            ok = ok and good
        return ok

    def mtplx_state(self):
        p = self.run(["/bin/launchctl", "print", "gui/%d/com.sander.pka-household-mtplx" % os.getuid()], check=False)
        pid = re.search(r"^\tpid = (\d+)", p.stdout, re.M)
        return pid.group(1) if pid else None

    def mtplx_healthy(self):
        return self.run(["/bin/sh", MTPLX_CHECK, "--read-only"], check=False, timeout=180).returncode == 0

    def hh_ollama_check(self, tag):
        """Argus C3: run the household-ai owners' check-household-ollama (launchd state, listener pid == job pid,
        loopback-only bind, version, env drift) UNCHANGED, except that the expected version is the one we flipped to.
        Their lib/common.sh pins HH_VERSION=0.34.0 and is theirs to bump, so we run byte-identical copies of the
        check + lib in a fresh dir with only that one line rewritten. True only on the check's own exit code 0."""
        os.makedirs(STATE, exist_ok=True)
        d = tempfile.mkdtemp(prefix="hh-check-", dir=STATE)
        try:
            os.makedirs(os.path.join(d, "bin")); os.makedirs(os.path.join(d, "lib"))
            self.run(["/bin/cp", "-p", HH_CHECK, os.path.join(d, "bin", "check-household-ollama")])
            for f in os.listdir(HH_LIB):
                if f.endswith(".sh"):
                    self.run(["/bin/cp", "-p", os.path.join(HH_LIB, f), os.path.join(d, "lib", f)])
            cf = os.path.join(d, "lib", "common.sh")
            with open(cf) as f:
                src = f.read()
            n = len(re.findall(r"(?m)^HH_VERSION=[0-9.]+$", src))
            if n != 1 or not parse_tag(tag):
                raise Refused("common.sh: %d HH_VERSION lines, cannot set expected version" % n)
            with open(cf, "w") as f:
                f.write(re.sub(r"(?m)^HH_VERSION=[0-9.]+$", "HH_VERSION=" + tag[1:], src))
            p = self.run(["/bin/sh", os.path.join(d, "bin", "check-household-ollama")], check=False, timeout=180)
            self.log("check-household-ollama (expect %s) rc=%d %s" % (tag, p.returncode, p.stdout.strip().replace("\n", " | ")[-300:]))
            return p.returncode == 0
        finally:
            self.discard(d)

    def free_pct(self):
        """Lowest free share (%) over the volumes holding both runtimes (and so the downloads). Same volume as the
        models on the Studio (measured 2026-12-06: /System/Volumes/Data for HOME, runtimes and OLLAMA_MODELS)."""
        pcts = []
        for i in INSTANCES.values():
            st = os.statvfs(i["runtime"])
            pcts.append(100.0 * st.f_bavail / st.f_blocks)
        return min(pcts)

    def paused(self):
        try:
            return json.load(open(HH_PAUSED)).get("state") == "paused"
        except Exception:
            return False

    def alert(self, title, body):
        self.run([ALERT, "--info", "ollama-autoupdate", title, body], check=False, timeout=60)

    def discard(self, path):
        d = os.path.join(STATE, "discard")
        os.makedirs(d, exist_ok=True)
        os.rename(path, os.path.join(d, "%s-%d" % (os.path.basename(path), time.time())))


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_tree(host, tree):
    """Every Mach-O in the tree must carry Ollama's Developer ID signature; the main binary its identifier."""
    main = os.path.join(tree, "ollama")
    if not (os.path.isfile(main) and not os.path.islink(main)):
        raise Refused("no ollama binary at tarball root")
    n = 0
    for root, _dirs, files in os.walk(tree):
        for f in files:
            p = os.path.join(root, f)
            if os.path.islink(p):
                continue
            with open(p, "rb") as fh:
                magic = fh.read(4)
            if magic not in (b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca"):
                continue
            n += 1
            host.run(["/usr/bin/codesign", "--verify", "--strict", p])
            host.run(["/usr/bin/codesign", "-v", "-R=" + REQUIREMENT, p])
    d = host.run(["/usr/bin/codesign", "-dv", main], check=False).stderr
    if "TeamIdentifier=%s" % TEAM not in d.splitlines() or "Identifier=%s" % IDENT not in d.splitlines():
        raise Refused("codesign -dv: team/identifier mismatch")
    return n


def extract_verified(host, tgz, dest, want_sha):
    """tgz -> dest via dest.partial; refuses unless sha256, member list and every signature check out."""
    if sha256_file(tgz) != want_sha:
        raise Refused("sha256 of %s differs from the release" % tgz)
    if os.path.isdir(dest):
        verify_tree(host, dest)
        return "present"
    part = dest + ".partial"
    if os.path.exists(part):
        host.discard(part)
    with tarfile.open(tgz, "r:gz") as t:
        check_members(t.getmembers())
    os.makedirs(part)
    try:
        host.run(["/usr/bin/tar", "--no-same-owner", "--no-xattrs", "--no-acls", "--no-fflags", "-xzf", tgz, "-C", part])
        n = verify_tree(host, part)
    except Exception:
        host.discard(part)
        raise
    os.rename(part, dest)
    return "installed (%d Mach-O verified)" % n


def fetch_verified(host, tag, asset, sums_asset, dl_dir):
    """Download into a fresh dir; size + sha256 must match the API digest AND sha256sum.txt. Returns (tgz, sha)."""
    api_sha = asset["digest"].split(":", 1)[1]
    sums_sha = sums_lookup(host.http_text(sums_asset["browser_download_url"]))
    if api_sha != sums_sha:
        raise Refused("API digest and %s disagree" % SUMS)
    final = os.path.join(dl_dir, ASSET)
    if os.path.isfile(final) and sha256_file(final) == api_sha:
        return final, api_sha
    if os.path.exists(dl_dir):
        host.discard(dl_dir)
    tmp = tempfile.mkdtemp(prefix=os.path.basename(dl_dir) + ".partial-", dir=os.path.dirname(dl_dir))
    f = os.path.join(tmp, ASSET)
    host.download(asset["browser_download_url"], f)
    if os.path.getsize(f) != asset["size"] or sha256_file(f) != api_sha:
        host.discard(tmp)
        raise Refused("download size/sha256 differs from the release")
    os.rename(tmp, dl_dir)
    return final, api_sha


def canary(host, name, tag, checks):
    """Flip `name` to `tag`, run `checks` in order. ANY red result, exception or timeout -> flip back to the previous
    tag. Returns (green, prev, back) where back is None when no flip-back was needed. Never raises after the flip."""
    prev = host.plist_tag(INSTANCES[name])
    try:
        green = host.flip(name, tag)
        for c in checks:
            green = green and bool(c())
    except Exception as e:  # noqa: BLE001 - Argus C1: an exception must never leave the new version in place
        host.log("canary %s %s exception %s: %s" % (name, tag, type(e).__name__, e))
        green = False
    if green:
        return True, prev, None
    try:
        back = host.flip(name, prev)
    except Exception as e:  # noqa: BLE001
        host.log("flip-back %s %s exception %s: %s" % (name, prev, type(e).__name__, e))
        back = False
    return False, prev, back


def safe_alert(host, title, body):
    try:
        host.alert(title, body)
    except Exception as e:  # noqa: BLE001 - a hung or broken alert never changes the outcome
        host.log("alert failed %s: %s" % (type(e).__name__, e))


# ---------------------------------------------------------------- one run
def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-")
    with os.fdopen(fd, "w") as f:
        json.dump(obj, f, indent=1, sort_keys=True)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def run_once(host, dry):
    now = host.now()
    state_f, health_f = os.path.join(STATE, "state.json"), os.path.join(STATE, "health.json")
    state = load(state_f, {})
    bench, hh = INSTANCES["bench"], INSTANCES["household"]
    for n, i in INSTANCES.items():
        if not i["models"]:
            raise Refused("%s model list is empty" % n)  # Argus C2
    bench_v, hh_v = host.version(bench["port"]), host.version(hh["port"])
    if not bench_v or not hh_v:
        raise Refused("runtime not answering: bench=%s household=%s" % (bench_v, hh_v))
    latest, rel_note, asset, sums = None, "", None, None
    try:
        latest, asset, sums = pick_release(host.http_json("https://api.github.com/repos/%s/releases/latest" % REPO), now)
    except Exception as e:  # noqa: BLE001 - GitHub down or a refused release must not block the household step
        rel_note = "release: %s" % e
    action, arg = plan(state, latest, bench_v, hh_v, now, host.local_hour(),
                       host.idle(bench["port"]), host.idle(hh["port"]), host.paused())
    host.log("bench %s household %s latest %s %s -> %s %s" % (bench_v, hh_v, latest, rel_note, action, arg))
    result, ok, alert = "%s: %s" % (action, arg), True, None
    free = round(host.free_pct(), 1)
    if action in ("bench", "household") and free < MIN_FREE_PCT:
        # wq-339: stop before any download or flip; a skipped update is a not-done run (failcount + team ntfy)
        host.log("skipped: disk %.1f%% free < %.0f%% (would have done %s %s)" % (free, MIN_FREE_PCT, action, arg))
        result = "skipped: disk %.1f%% free < %.0f%% (%s %s waits)" % (free, MIN_FREE_PCT, action, arg)
        action, ok = "skipped", False
        alert = ("Studio Ollama update overgeslagen: schijf", result)
    if dry:
        print("DRY-RUN plan: %s %s (bench %s, household %s, latest %s %s, disk %.1f%% free)" % (
            action, result if action == "skipped" else arg, bench_v, hh_v, latest, rel_note, free))
        return 0
    if action == "bench":
        dl = os.path.join(bench["runtime"], "dl-" + arg)
        tgz, sha = fetch_verified(host, arg, asset, sums, dl)
        host.log("verified %s sha256 %s: %s" % (arg, sha, extract_verified(host, tgz, os.path.join(bench["runtime"], arg), sha)))
        green, prev, back = canary(host, "bench", arg, [lambda: host.smoke(bench)])
        if green:
            state.update(candidate=arg, candidate_sha256=sha, candidate_bench_ok_at=iso(host.now()))
            result = "bench %s -> %s, smoke green; household after %d h cool-down" % (prev, arg, COOLDOWN_H)
            alert = ("Studio Ollama bench %s" % arg, result)
        else:
            state.setdefault("bad", []).append(arg)
            ok, result = False, "bench %s RED, flipped back to %s (%s)" % (arg, prev, "ok" if back else "FLIP-BACK FAILED")
            alert = ("Studio Ollama bench %s rood" % arg, result)
    elif action == "household":
        sha = state["candidate_sha256"]
        tgz = os.path.join(bench["runtime"], "dl-" + arg, ASSET)
        hh_tgz = os.path.join(hh["runtime"], "ollama-darwin-%s.tgz" % arg)
        if not os.path.isfile(hh_tgz):
            tmp = hh_tgz + ".tmp"
            host.run(["/bin/cp", "-p", tgz, tmp])
            if sha256_file(tmp) != sha:
                host.discard(tmp)
                raise Refused("household tarball copy sha256 differs")
            os.rename(tmp, hh_tgz)
        host.log("household %s: %s" % (arg, extract_verified(host, hh_tgz, os.path.join(hh["runtime"], arg), sha)))
        pid0 = host.mtplx_state()
        green, prev, back = canary(host, "household", arg, [
            lambda: host.smoke(hh),
            lambda: host.hh_ollama_check(arg),
            lambda: host.mtplx_state() == pid0 and pid0 is not None,
            host.mtplx_healthy])
        if green:
            state.pop("candidate", None)
            state.pop("candidate_bench_ok_at", None)
            state["household_since"] = iso(host.now())
            result = "household %s -> %s, smoke + check-household-ollama + MTPLX green" % (prev, arg)
            alert = ("Studio Ollama household %s" % arg, result)
        else:
            state.setdefault("bad", []).append(arg)
            ok, result = False, "household %s RED, flipped back to %s (%s)" % (arg, prev, "ok" if back else "FLIP-BACK FAILED")
            alert = ("Studio Ollama household %s rood" % arg, result)
    state["last_result"] = result
    save(state_f, state)
    save(health_f, new_health(load(health_f, {}), ok, host.now(), result=result,
                              bench_version=host.version(bench["port"]), household_version=host.version(hh["port"]),
                              latest_seen=latest, candidate=state.get("candidate"), disk_free_pct=free,
                              skipped="disk" if action == "skipped" else None))
    host.log("result %s" % result)
    if alert:  # Argus C1: state (incl. "bad") is on disk before the alert can hang
        safe_alert(host, *alert)
    return 0 if ok else 1


def main(argv):
    dry = "--dry-run" in argv
    logf = os.path.join(HOME, "Library", "Logs", "pka-ollama-autoupdate.log")

    def log(msg):
        line = "%s %s" % (iso(datetime.datetime.now(datetime.timezone.utc)), msg)
        print(line)
        if not dry:
            with open(logf, "a") as f:
                f.write(line + "\n")

    host = Host(log)
    if "--check-household" in argv:  # read-only: Argus C3 check against the version :11434 serves now
        os.makedirs(STATE, exist_ok=True)
        v = host.version(INSTANCES["household"]["port"])
        return 0 if v and host.hh_ollama_check(v) else 1
    if dry:
        return run_once(host, True)
    lock = os.path.join(STATE, "lock")
    os.makedirs(STATE, exist_ok=True)
    try:
        os.mkdir(lock)
    except FileExistsError:
        log("another run holds %s; exiting" % lock)
        return 0
    try:
        return run_once(host, dry)
    except Exception as e:  # noqa: BLE001 - every unexpected error is a failed run, visible in health.json
        log("FAILED %s: %s" % (type(e).__name__, e))
        if not dry:
            hf = os.path.join(STATE, "health.json")
            save(hf, new_health(load(hf, {}), False, datetime.datetime.now(datetime.timezone.utc), result="FAILED: %s" % e))
            safe_alert(host, "Studio Ollama autoupdate gefaald", str(e)[:300])
        return 1
    finally:
        os.rmdir(lock)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
