#!/usr/bin/python3 -I
# Tests for hh-bigmodel-watch (wq-441). Fakes only: a fake curl and a fake pka-alert record their calls; no network,
# no real Ollama, no real alert. Runs the installed entry point (hh-bigmodel-watch.sh) as launchd would.
# Usage: /usr/bin/python3 -I hack/ops/studio/test_hh_bigmodel_watch.py
import json
import os
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SH = os.path.join(HERE, "hh-bigmodel-watch.sh")

FAKE_CURL = r'''#!/usr/bin/python3 -I
import json, os, sys
a = sys.argv[1:]
url = [x for x in a if x.startswith("http")][0]
body = a[a.index("-d") + 1] if "-d" in a else None
with open(os.environ["FAKE_CALLS"], "a") as f:
    f.write(json.dumps({"url": url, "body": json.loads(body) if body else None}) + "\n")
fx = os.environ["FAKE_FIX"]
if url.endswith("/api/ps"):
    print(open(os.path.join(fx, "ps.json")).read())
elif url.endswith("/api/show"):
    sizes = json.load(open(os.path.join(fx, "sizes.json")))
    print(json.dumps({"details": {"parameter_size": sizes.get(json.loads(body)["model"], "")}}))
elif url.endswith("/api/generate"):
    print(json.dumps({"done": True, "done_reason": "unload"}))
'''
FAKE_ALERT = r'''#!/bin/sh
printf '%s\n' "$*" >> "$FAKE_ALERTS"
'''

LOAD = ('time=2026-12-16T19:23:26.037+01:00 level=INFO source=images.go:431 msg="template selection" '
        'model=registry.ollama.ai/library/%s selected=renderer_parser renderer=qwen4\n')
RESTART = ('time=2026-12-16T03:30:23.797+01:00 level=INFO source=routes.go:2517 msg="server config" env="map[]"\n')
SMOKE_LOAD = ('time=2026-12-16T03:30:42.134+01:00 level=INFO source=images.go:431 msg="template selection" '
              'model=registry.ollama.ai/library/qwen3:30b-a3b selected=renderer_parser\n')
GIN = '[GIN] 2026/12/16 - 19:25:49 | 200 | 701.88ms | 127.0.0.1 | POST "/v1/chat/completions"\n'
SIZES = {"household-chat:latest": "56.8B", "qwen4:35b-a3b": "35.0B", "qwen3-vl:8b": "8.8B", "qwen3:30b-a3b": "30.5B"}


class Watch(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="hhw-test-")
        self.fix = os.path.join(self.d, "fix")
        os.makedirs(self.fix)
        os.makedirs(os.path.join(self.d, "household-ai"))
        os.makedirs(os.path.join(self.d, "local-bench"))
        self.olog = os.path.join(self.d, "household-ai", "ollama.log")
        self.blog = os.path.join(self.d, "local-bench", "ollama.log")
        self.state = os.path.join(self.d, "state")
        self.calls = os.path.join(self.d, "calls.jsonl")
        self.alerts = os.path.join(self.d, "alerts.txt")
        curl = os.path.join(self.d, "curl")
        alert = os.path.join(self.d, "pka-alert")
        for p, src in ((curl, FAKE_CURL), (alert, FAKE_ALERT)):
            with open(p, "w") as f:
                f.write(src)
            os.chmod(p, 0o755)
        with open(os.path.join(self.fix, "sizes.json"), "w") as f:
            json.dump(SIZES, f)
        self.ps([])
        open(self.olog, "w").close()
        open(self.blog, "w").close()
        self.env = dict(os.environ, HOME=self.d, HHWATCH_CURL=curl, HHWATCH_ALERT=alert, HHWATCH_OLLAMA_LOG=self.olog,
                        HHWATCH_LOG=os.path.join(self.d, "watch.log"), PKA_HHWATCH_STATE=self.state,
                        FAKE_CALLS=self.calls, FAKE_FIX=self.fix, FAKE_ALERTS=self.alerts)
        self.env.pop("DRY", None)
        self.env.pop("PS_JSON_FILE", None)
        self.run_watch()  # first run: sets the offset at the end of the (empty) log
        self.reset_calls()

    def ps(self, names):
        with open(os.path.join(self.fix, "ps.json"), "w") as f:
            json.dump({"models": [{"name": n, "details": {"parameter_size": SIZES.get(n, "")}} for n in names]}, f)

    def append(self, path, text):
        with open(path, "a") as f:
            f.write(text)

    def run_watch(self, **extra):
        env = dict(self.env, **extra)
        return subprocess.run(["/bin/sh", SH], env=env, capture_output=True, text=True, timeout=60)

    def reset_calls(self):
        for p in (self.calls, self.alerts):
            open(p, "w").close()

    def calls_(self):
        with open(self.calls) as f:
            return [json.loads(x) for x in f if x.strip()]

    def alerts_(self):
        with open(self.alerts) as f:
            return [x for x in f if x.strip()]

    def generates(self):
        return [c for c in self.calls_() if c["url"].endswith("/api/generate")]

    def read(self, path):
        with open(path) as f:
            return f.read()

    def health(self):
        with open(os.path.join(self.state, "health.json")) as f:
            return json.load(f)

    def test_load_still_loaded_unloads_and_alerts_once(self):
        self.append(self.olog, GIN + LOAD % "household-chat:latest" + GIN)
        self.ps(["household-chat:latest"])
        self.run_watch()
        self.assertEqual(self.generates(), [{"url": "http://127.0.0.1:11434/api/generate",
                                             "body": {"model": "household-chat:latest", "keep_alive": 0}}])
        self.assertEqual(len(self.alerts_()), 1)
        self.assertIn("--info hh-bigmodel-watch", self.alerts_()[0])
        h = self.health()
        self.assertEqual((h["loads_seen_total"], h["unloads_total"]), (1, 1))
        self.assertEqual(h["last_load_models"], ["household-chat:latest"])

    def test_load_already_gone_alerts_without_unload(self):
        self.append(self.olog, LOAD % "household-chat:latest" + LOAD % "household-chat:latest")
        self.run_watch()
        self.assertEqual(self.generates(), [])  # never call generate for a model ps does not list: it would load it
        self.assertEqual(len(self.alerts_()), 1)
        self.assertIn("household-chat:latest x2", self.alerts_()[0])
        self.assertEqual(self.health()["loads_seen_total"], 2)

    def test_no_line_nothing(self):
        self.append(self.olog, GIN)
        self.run_watch()
        self.assertEqual(self.generates(), [])
        self.assertEqual(self.alerts_(), [])
        self.assertEqual(self.health().get("loads_seen_total", 0), 0)

    def test_bench_line_nothing_and_only_11434(self):
        self.append(self.blog, LOAD % "household-chat:latest")
        self.run_watch()
        self.assertEqual(self.generates(), [])
        self.assertEqual(self.alerts_(), [])
        self.assertTrue(all(":11434/" in c["url"] for c in self.calls_()))

    def test_bench_log_path_refused(self):
        self.append(self.blog, LOAD % "household-chat:latest")
        self.ps(["household-chat:latest"])
        self.run_watch(HHWATCH_OLLAMA_LOG=self.blog)
        self.assertEqual(self.calls_(), [])
        self.assertEqual(self.alerts_(), [])

    def test_small_model_nothing(self):
        self.append(self.olog, LOAD % "qwen3-vl:8b")
        self.ps(["qwen3-vl:8b"])
        self.run_watch()
        self.assertEqual(self.generates(), [])
        self.assertEqual(self.alerts_(), [])

    def test_autoupdate_smoke_counted_not_alerted(self):
        self.append(self.olog, RESTART + SMOKE_LOAD)
        self.run_watch()
        self.assertEqual(self.alerts_(), [])
        self.assertEqual(self.health()["smoke_loads_total"], 1)

    def test_c1_ps_inside_grace_no_unload_no_alert(self):
        self.append(self.olog, RESTART + SMOKE_LOAD)
        self.ps(["qwen3:30b-a3b"])
        self.run_watch(HHWATCH_NOW="2026-12-16T03:35:00+01:00")
        self.assertEqual(self.generates(), [])
        self.assertEqual(self.alerts_(), [])
        self.assertEqual(self.health()["smoke_loads_total"], 2)

    def test_c1_ps_after_grace_unloads(self):
        self.append(self.olog, RESTART + SMOKE_LOAD)
        self.run_watch(HHWATCH_NOW="2026-12-16T03:35:00+01:00")
        self.ps(["qwen3:30b-a3b"])
        self.run_watch(HHWATCH_NOW="2026-12-16T04:10:00+01:00")
        self.assertEqual(len(self.generates()), 1)
        self.assertEqual(len(self.alerts_()), 1)

    def test_c2_unsafe_name_masked(self):
        bad = "household-chat;$(x)`y`"
        self.append(self.olog, LOAD % "qwen4:35b-a3b")
        self.ps([bad])
        with open(os.path.join(self.fix, "sizes.json"), "w") as f:
            json.dump(dict(SIZES, **{bad: "56.8B"}), f)
        self.run_watch()
        a = self.alerts_()[0]
        self.assertNotIn("$(x)", a)
        self.assertNotIn("`", a)
        self.assertIn("Nog geladen: ?", a)

    def test_big_load_long_after_restart_alerts(self):
        self.append(self.olog, RESTART + LOAD % "qwen4:35b-a3b")  # 19:23, hours after the 03:30 restart
        self.run_watch()
        self.assertEqual(len(self.alerts_()), 1)

    def test_offset_no_realert(self):
        self.append(self.olog, LOAD % "household-chat:latest")
        self.run_watch()
        self.run_watch()
        self.assertEqual(len(self.alerts_()), 1)

    def test_first_run_ignores_history(self):
        d = os.path.join(self.d, "state2")
        self.append(self.olog, LOAD % "household-chat:latest")
        self.run_watch(PKA_HHWATCH_STATE=d)
        self.assertEqual(self.alerts_(), [])

    def test_dry_run_no_action_no_state(self):
        self.append(self.olog, LOAD % "household-chat:latest")
        self.ps(["household-chat:latest"])
        before = self.read(os.path.join(self.state, "log-offset.json"))
        r = self.run_watch(DRY="1")
        self.assertIn("DRY would unload household-chat:latest", r.stdout)
        self.assertIn("DRY would alert", r.stdout)
        self.assertEqual(self.generates(), [])
        self.assertEqual(self.alerts_(), [])
        self.assertEqual(self.read(os.path.join(self.state, "log-offset.json")), before)

    def test_ps_unreachable_counts_failure(self):
        with open(os.path.join(self.fix, "ps.json"), "w") as f:
            f.write("")
        self.run_watch()
        self.assertEqual(self.health()["consecutive_failures"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
