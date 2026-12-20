import io, json, os, subprocess, sys, tarfile, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
SAN = os.path.join(HERE, "sanitize.py")


def make_tar(path, files):
    with tarfile.open(path, "w") as t:
        for n, d in files.items():
            b = d.encode()
            ti = tarfile.TarInfo(n); ti.size = len(b); ti.mode = 0o644
            t.addfile(ti, io.BytesIO(b))


def run(files):
    d = tempfile.mkdtemp()
    make_tar(d + "/in.tar", files)
    p = subprocess.run([sys.executable, SAN, d + "/in.tar", d + "/out.tar"],
                       capture_output=True, text=True)
    out = {}
    if p.returncode == 0:
        with tarfile.open(d + "/out.tar") as t:
            out = {m.name: t.extractfile(m).read().decode() for m in t.getmembers()}
    return p, out


BASE = {
    "configuration.yaml": "recorder:\n  db_url: !secret psql_string\n",
    "secrets.yaml": "psql_string: postgresql://u:SUPERSECRETPW@h/db\nkiosk_pw: hunter2hunter2\n",
    ".storage/core.config": json.dumps({"data": {"latitude": 52.37, "longitude": 4.9, "elevation": 3, "location_name": "Thuis", "radius": 100, "time_zone": "Europe/Amsterdam"}}),
    ".storage/core.config_entries": json.dumps({"data": {"entries": [
        {"domain": "hue", "source": "user", "data": {"api_key": "CANARYHUEKEY123"}},
        {"domain": "template", "source": "user", "data": {}},
        {"domain": "mqtt", "source": "user", "data": {"broker": "10.0.0.5", "password": "mqttpw123"}},
        {"domain": "cast", "source": "ignore", "data": {}}]}}),
    ".storage/core.restore_state": json.dumps({"data": [
        {"state": {"entity_id": "person.a", "state": "Amsterdam", "attributes": {"latitude": 1.0, "entity_picture": "/x", "friendly_name": "A"}}},
        {"state": {"entity_id": "camera.c", "state": "idle", "attributes": {"access_token": "CAMTOKEN9999"}}}]}),
    ".storage/auth": json.dumps({"data": {"refresh_tokens": []}}),
}


class T(unittest.TestCase):
    def test_happy_path(self):
        p, out = run(BASE)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn(".storage/auth", out)
        self.assertIn("auth", p.stdout)
        self.assertNotIn("SUPERSECRETPW", out["secrets.yaml"])
        self.assertIn("sqlite:////config/home-assistant_v2.db", out["secrets.yaml"])
        cfg = json.loads(out[".storage/core.config"])["data"]
        self.assertEqual(cfg["location_name"], "TWIN"); self.assertEqual(cfg["latitude"], 52.0); self.assertEqual(cfg["radius"], 100)
        ents = json.loads(out[".storage/core.config_entries"])["data"]["entries"]
        self.assertEqual([e["domain"] for e in ents], ["hue", "template", "mqtt"])
        self.assertEqual(ents[0]["disabled_by"], "user"); self.assertEqual(ents[0]["data"], {})
        self.assertIsNone(ents[1]["disabled_by"])
        self.assertEqual(ents[2]["data"]["broker"], "mosquitto.ha-twin.svc.cluster.local")
        rs = json.dumps(json.loads(out[".storage/core.restore_state"]))
        self.assertNotIn("CAMTOKEN9999", rs); self.assertNotIn("latitude", rs)
        self.assertIn("not_home", rs)

    def test_inline_secret_in_allowlisted_storage_fails_closed(self):
        f = dict(BASE); f[".storage/lovelace_resources"] = json.dumps({"data": {"items": [{"api_key": "LEAKYVALUE1"}]}})
        p, _ = run(f)
        self.assertEqual(p.returncode, 3); self.assertNotIn("LEAKYVALUE1", p.stderr + p.stdout)

    def test_inline_yaml_secret_fails_closed(self):
        f = dict(BASE); f["packages/x.yaml"] = "rest:\n  - headers:\n      api_key: abcdef123456\n"
        p, _ = run(f); self.assertEqual(p.returncode, 3)

    def test_live_secret_verbatim_fails_closed(self):
        f = dict(BASE); f["automations.yaml"] = "- alias: x\n  description: hunter2hunter2\n"
        p, _ = run(f); self.assertEqual(p.returncode, 3)

    def test_secret_ref_and_passive_do_not_trip(self):
        f = dict(BASE); f["packages/y.yaml"] = "x:\n  password: !secret kiosk_pw\n  passive: true\n  mapping: a\n"
        p, _ = run(f); self.assertEqual(p.returncode, 0, p.stderr)

    def test_unlisted_storage_file_is_dropped_and_named(self):
        f = dict(BASE); f[".storage/zone"] = "{}"
        p, out = run(f); self.assertEqual(p.returncode, 0)
        self.assertNotIn(".storage/zone", out); self.assertIn("zone", p.stdout)


if __name__ == "__main__":
    unittest.main()
