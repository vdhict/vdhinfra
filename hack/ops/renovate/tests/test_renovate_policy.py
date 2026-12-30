#!/usr/bin/env python3
"""Argus C1/C2/C3 (tsk-2026-11-20-933): Renovate automerge policy and key isolation, text-level (no json5/yaml
in stdlib), same approach as hack/ops/pin-guard/tests/test_pin_guard.py RenovateF4."""
from __future__ import annotations

import fnmatch
import importlib.util
import pathlib
import re
import time
import unittest
from datetime import datetime, timedelta, timezone

REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
RC = REPO_ROOT / ".renovaterc.json5"
CRONJOB = REPO_ROOT / "kubernetes/main/apps/renovate/renovate/app/cronjob.yaml"
TOKEN = REPO_ROOT / "kubernetes/main/apps/renovate/renovate/app/scripts/gh-app-token.mjs"
EXPORTER = REPO_ROOT / "kubernetes/main/apps/observability/aiops/app/scripts/aiops_exporter.py"


def code(txt: str) -> str:
    """Strip // comments (whole-line and trailing) so commented-out text never satisfies a test."""
    return "\n".join("" if l.strip().startswith("//") else l.split(" //", 1)[0] for l in txt.splitlines())


def rules(c: str) -> list[str]:
    start = c.index("packageRules: [")
    end = c.index("customManagers: [")
    body, out, depth, cur = c[start:end], [], 0, ""
    for ch in body[body.index("[") + 1:]:
        if ch == "{":
            depth += 1
        if depth:
            cur += ch
        if ch == "}":
            depth -= 1
            if depth == 0:
                out.append(cur)
                cur = ""
    return out


class FluxRegistryAliases(unittest.TestCase):
    def setUp(self):
        c = code(RC.read_text())
        flux = re.search(r"^  flux: \{(.*?)^  \},", c, re.M | re.S)
        self.assertIsNotNone(flux)
        self.assertNotIn("registryAliases", c[:flux.start()] + c[flux.end():])
        self.assertEqual(flux[1].count("registryAliases"), 1)
        blocks = re.findall(r"^    registryAliases: \{([^}]*)\}", flux[1], re.M)
        self.assertEqual(len(blocks), 1)
        self.aliases = []
        for line in blocks[0].splitlines():
            if line.strip():
                pair = re.fullmatch(r'\s*"([^"]+)":\s*"([^"]+)",?\s*', line)
                self.assertIsNotNone(pair, line)
                self.aliases.append(pair.groups())
        self.paths = [p for p in (REPO_ROOT / "kubernetes").rglob("*.y*ml") if p.suffix in (".yaml", ".yml")]

    def test_aliases_match_only_referenced_helm_repositories(self):
        urls, refs = {}, set()
        for path in self.paths:
            for doc in re.split(r"^---.*$", path.read_text(), flags=re.M):
                if re.search(r"^kind: HelmRepository$", doc, re.M):
                    name = re.search(r"^  name: (\S+)", doc, re.M)[1].strip("\"'")
                    url = re.search(r"^  url: (\S+)", doc, re.M)[1].strip("\"'")
                    urls.setdefault(name, set()).add(url)
                elif re.search(r"^kind: HelmRelease$", doc, re.M):
                    ref = re.search(r"^  chart:\n    spec:\n(?:      .*\n|\n)*?"
                                    r"      sourceRef:\n((?:        .*(?:\n|$)|\n)+)", doc, re.M)
                    if ref and re.search(r"^        kind: HelmRepository$", ref[1], re.M):
                        refs.add(re.search(r"^        name: (\S+)", ref[1], re.M)[1])
        self.assertTrue(refs)
        self.assertEqual(refs - urls.keys(), set())
        self.assertCountEqual([name for name, _ in self.aliases], refs)
        for name, url in self.aliases:
            self.assertEqual(urls[name], {url}, name)

    def test_image_references_do_not_start_with_registry_aliases(self):
        prefixes = tuple(name + "/" for name, _ in self.aliases)
        for path in self.paths:
            text = path.read_text()
            if not any(prefix in text for prefix in prefixes):
                continue
            # Keep each mapping's fields together so registry can follow repository.
            stack, repositories = [(-1, "", {})], []
            for line in text.splitlines():
                line = line.partition("#")[0].rstrip()
                if not line:
                    continue
                if line == "---":
                    stack = [(-1, "", {})]
                    continue
                indent = len(line) - len(line.lstrip())
                item = re.match(r" *-(?: +|$)", line)
                while stack[-1][0] >= indent:
                    if item and stack[-1][0] == indent and stack[-1][1] != "-":  # unindented list
                        break
                    stack.pop()
                if item:
                    stack.append((indent, "-", {}))
                    indent = item.end()
                key, sep, value = line[indent:].partition(":")
                if not sep:
                    continue
                key, value = key.strip(" \"'"), value.strip().strip("\"'")
                fields = stack[-1][2]
                fields[key] = value
                if not value:
                    stack.append((indent, key, {}))
                elif value.startswith(prefixes):
                    if key == "repository":
                        repositories.append((value, fields))
                    elif key in ("image", "imageName", "newName"):
                        self.fail(f"{path}: {value}")
                    elif key == "name" and [k for _, k, _ in stack[-2:]] == ["images", "-"]:
                        self.fail(f"{path}: {value}")
            for value, fields in repositories:
                self.assertIn("registry", fields, f"{path}: {value}")


class C1GatePathsNeverAutomerge(unittest.TestCase):
    def setUp(self):
        self.r = rules(code(RC.read_text()))
        self.last_auto = max(i for i, b in enumerate(self.r) if "automerge: true" in b)

    def _find(self, marker):
        hits = [i for i, b in enumerate(self.r) if marker in b and "automerge: false" in b]
        self.assertTrue(hits, marker)
        return max(hits)

    def test_gate_paths_rule_is_after_every_automerge_rule(self):
        i = self._find('matchFileNames: [".github/**", "hack/**", ".renovaterc.json5"]')
        self.assertGreater(i, self.last_auto)
        self.assertNotIn("match", self.r[i].split("matchFileNames", 1)[1].split("]", 1)[1])  # no AND-narrowing

    def test_github_actions_manager_rule_is_after_every_automerge_rule(self):
        i = self._find('matchManagers: ["github-actions"]')
        self.assertGreater(i, self.last_auto)

    def test_no_rule_enables_automerge_for_github_actions(self):
        for b in self.r:
            if 'matchManagers: ["github-actions"]' in b:
                self.assertNotIn("automerge: true", b)


class AutomergeBoundary(unittest.TestCase):
    """One allow rule: Docker Hub images, patch and digest, a release date required, at least 2 days old."""

    def setUp(self):
        self.r = rules(code(RC.read_text()))
        self.allow = [b for b in self.r if "automerge: true" in b]

    def test_there_is_exactly_one_allow_rule_and_it_is_narrow(self):
        self.assertEqual(len(self.allow), 1)
        b = self.allow[0]
        self.assertIn('matchDatasources: ["docker"]', b)
        self.assertIn('matchUpdateTypes: ["patch", "digest"]', b)
        self.assertIn('minimumReleaseAgeBehaviour: "timestamp-required"', b)
        self.assertGreaterEqual(int(re.search(r'minimumReleaseAge: "(\d+) days"', b).group(1)), 2)

    def test_allow_rule_matches_docker_hub_only(self):
        line = re.search(r"matchPackageNames: \[(.*)\],\n", self.allow[0]).group(1)
        pats = [x.replace("\\\\", "\\")[1:-1] for x in re.findall(r'"([^"]+)"', line)]
        hit = lambda name: any(re.search(x, name) for x in pats)
        for name in ("docker.io/library/node", "index.docker.io/library/node", "nginx", "vikunja/vikunja"):
            self.assertTrue(hit(name), name)
        for name in ("ghcr.io/a/b", "quay.io/a/b", "registry.k8s.io/pause", "mirror.gcr.io/a", "public.ecr.aws/a/b"):
            self.assertFalse(hit(name), name)

    def test_named_components_are_excluded_by_the_two_last_rules(self):
        paths, names = self.r[-2], self.r[-1]
        for b in (paths, names):
            self.assertIn("automerge: false", b)
            self.assertEqual(b.count("match"), 1)  # no AND-narrowing
        for p in ("talos", "bootstrap", "kube-system", "rook-ceph", "database", "home-assistant", "ha-twin"):
            self.assertIn(p, paths)
        for p in ("talos", "kube", "kubernetes", "cilium", "rook", "cloudnative-pg", "home-?assistant"):
            self.assertIn(f'"/{p}/"', names)

    def test_components_without_a_revert_are_excluded(self):
        hits = [b for b in self.r if "Never automerge without a revert" in b]
        self.assertEqual(len(hits), 1)
        self.assertIn("automerge: false", hits[0])
        self.assertEqual(hits[0].count("match"), 1)
        line = hits[0].split("matchPackageNames: [", 1)[1].split("],", 1)[0]
        pats = [x.replace("\\\\", "\\")[1:-1] for x in re.findall(r'"([^"]+)"', line)]
        for name in ("docker.io/headscale/headscale", "docker.io/tailscale/tailscale", "docker.io/cloudflare/cloudflared",
                     "rclone/rclone", "docker.io/binwiederhier/ntfy", "docker.io/instantlinux/nut-upsd",
                     "docker.io/tesla/vehicle-command"):
            self.assertTrue(any(re.search(x, name) for x in pats), name)

    def _manual_only(self, key, expected):
        last_auto = max(i for i, b in enumerate(self.r) if "automerge: true" in b)
        for b in self.r[last_auto + 1:]:
            if key + ": [" in b and expected[0] in b:
                values = b.split(key + ": [", 1)[1].split("]", 1)[0]
                self.assertCountEqual(re.findall(r'"([^"]+)"', values), expected)
                self.assertEqual(b.count("match"), 1)  # no AND-narrowing
                self.assertIn("automerge: false", b)
                self.assertNotIn("enabled: false", b)
                return
        self.fail(f"Missing manual review rule for {expected}")

    def test_thread_and_matter_require_review_for_every_dependency(self):
        self._manual_only("matchFileNames", [
            f"kubernetes/main/apps/home-automation/{app}/**" for app in ("matter-server", "otbr")
        ])

    def test_pgsty_storage_images_require_review_everywhere(self):
        pattern = r"/^(docker\\.io\\/)?pgsty\\/.+$/"
        self._manual_only("matchPackageNames", [pattern])
        regex = pattern[1:-1].replace("\\\\", "\\")
        for prefix in ("", "docker.io/"):
            for image in ("silo", "mc", "new-image"):
                self.assertRegex(f"{prefix}pgsty/{image}", regex)
            self.assertNotRegex(f"{prefix}notpgsty/mc", regex)

    def test_other_docker_hub_images_still_automerge(self):
        def matches(rule, key, value):
            if key + ": [" not in rule:
                return True
            values = rule.split(key + ": [", 1)[1].split("],", 1)[0]
            for pattern in re.findall(r'"([^"]+)"', values):
                if pattern.startswith("/"):
                    regex, flags = pattern[1:].rsplit("/", 1)
                    if re.search(regex.replace("\\\\", "\\"), value, re.I if "i" in flags else 0):
                        return True
                elif fnmatch.fnmatchcase(value, pattern):
                    return True
            return False

        for app, image in (("photos/immich", "docker.io/valkey/valkey"),
                           ("home-automation/evcc", "docker.io/evcc/evcc")):
            path = f"kubernetes/main/apps/{app}/app/helmrelease.yaml"
            hits = [b for b in self.r if "automerge:" in b and 'matchManagers: ["github-actions"]' not in b
                    and matches(b, "matchFileNames", path) and matches(b, "matchPackageNames", image)]
            self.assertEqual(hits[-1:], self.allow, image)

    def test_caps_stay_low(self):
        c = code(RC.read_text()).split("packageRules: [")[0]
        for line in ("prHourlyLimit: 2,", "prConcurrentLimit: 10,", "branchConcurrentLimit: 10,"):
            self.assertIn(line, c)

    def test_only_automerge_gets_higher_concurrency(self):
        allow = self.r.index(self.allow[0])
        for i, rule in enumerate(self.r):
            for key in ("prConcurrentLimit", "branchConcurrentLimit"):
                with self.subTest(rule=i, key=key):
                    values = re.findall(rf"\b{key}\s*:\s*([^,\s}}]+)", rule)
                    if i < allow:
                        self.assertEqual(values, [])
                    elif i == allow:
                        self.assertEqual(len(values), 1)
                        self.assertTrue(10 < int(values[0]) <= 20)
                    elif "automerge: false" in rule:
                        self.assertEqual(values, ["10"])
                    else:
                        for value in values:
                            self.assertLessEqual(int(value), 10)


class HomeAutomationReleaseAge(unittest.TestCase):
    def test_home_automation_rules_wait_at_least_two_days(self):
        """AGR-126: 2 days after release."""
        hits = [b for b in rules(code(RC.read_text())) if "home-automation/**" in b and "waiting time" in b]
        self.assertEqual(len(hits), 2)
        for b in hits:
            self.assertGreaterEqual(int(re.search(r'minimumReleaseAge: "(\d+) days"', b).group(1)), 2, b)


class C3Gate(unittest.TestCase):
    def test_tests_required(self):
        c = code(RC.read_text())
        self.assertNotIn("ignoreTests: true", c)
        self.assertIn("ignoreTests: false", c)
        self.assertIn("platformAutomerge: false", c)
        self.assertNotIn('automergeType: "branch"', c)
        self.assertNotIn(":automergeBranch", c)


class HaTwinPromotion(unittest.TestCase):
    """tsk-2026-12-19-109 step 7: the HA image is tracked on the twin only; live is promoted by hack/ha-twin/promote.sh."""

    LIVE = "kubernetes/main/apps/home-automation/home-assistant/**"
    TWIN = "kubernetes/main/apps/ha-twin/ha-twin/**"
    IMG = '"ghcr.io/home-operations/home-assistant"'

    def setUp(self):
        self.c = code(RC.read_text())
        self.r = rules(self.c)

    def _rule(self, path):
        hits = [i for i, b in enumerate(self.r) if path in b and self.IMG in b]
        self.assertEqual(len(hits), 1, path)
        return hits[0]

    def test_twin_path_is_not_ignored(self):
        ign = re.search(r"ignorePaths: \[([^\]]*)\]", self.c).group(1)
        self.assertNotIn("ha-twin", ign)

    def test_live_occurrence_disabled_and_twin_not(self):
        self.assertIn("enabled: false", self.r[self._rule(self.LIVE)])
        self.assertNotIn("enabled: false", self.r[self._rule(self.TWIN)])

    def test_twin_rule_waits_two_days_and_never_automerges(self):
        b = self.r[self._rule(self.TWIN)]
        self.assertIn('minimumReleaseAge: "2 days"', b)
        self.assertIn("automerge: false", b)
        self.assertNotIn("automerge: true", self.r[self._rule(self.LIVE)])

    def test_both_rules_after_the_home_automation_automerge_rules(self):
        last_auto = max(i for i, b in enumerate(self.r) if "automerge: true" in b)
        self.assertGreater(self._rule(self.LIVE), last_auto)
        self.assertGreater(self._rule(self.TWIN), last_auto)

    def test_live_helmrelease_image_is_pinned_with_digest(self):
        hr = (REPO_ROOT / "kubernetes/main/apps/home-automation/home-assistant/app/helmrelease.yaml").read_text()
        self.assertRegex(hr, r"tag: 20\d\d\.\d+\.\d+@sha256:[0-9a-f]{64}")


class PassKeyPointPaths(unittest.TestCase):
    """chg-2026-12-15-015: third-party images under the Passkey Point paths never automerge."""

    GLOBS = ('"kubernetes/main/apps/lab-passkey*/**"', '"kubernetes/main/apps/devtenant/**"',
             '"kubernetes/main/apps/pp-ci/**"',
             '"kubernetes/main/apps/pp-advisory/**"')

    def test_pp_rule_after_every_automerge_rule_without_and_narrowing(self):
        r = rules(code(RC.read_text()))
        last_auto = max(i for i, b in enumerate(r) if "automerge: true" in b)
        hits = [i for i, b in enumerate(r) if all(g in b for g in self.GLOBS) and "automerge: false" in b]
        self.assertTrue(hits)
        i = max(hits)
        self.assertGreater(i, last_auto)
        rest = r[i].split("matchFileNames", 1)
        self.assertNotIn("match", rest[0] + rest[1].split("]", 1)[1])  # only matchFileNames: no AND-narrowing
        self.assertNotIn("enabled: false", r[i])  # PRs still appear; only the merge is manual

    def test_globs_cover_every_pp_directory(self):
        apps = REPO_ROOT / "kubernetes/main/apps"
        pp = [d.name for d in apps.iterdir() if d.is_dir() and re.match(r"^(lab-passkey.*|devtenant|pp-ci|pp-advisory)$", d.name)]
        self.assertTrue({"lab-passkey", "lab-passkey-dotnet", "devtenant", "pp-ci", "pp-advisory"} <= set(pp), pp)
        for name in pp:
            self.assertTrue(name.startswith("lab-passkey") or name in ("devtenant", "pp-ci", "pp-advisory"), name)


class FamilyAiTestGate(unittest.TestCase):
    """wq-377: family-ai image PRs never automerge, carry the gate label + checklist, open-webui moves as one group."""

    def test_gate_rule_after_every_automerge_rule(self):
        r = rules(code(RC.read_text()))
        last_auto = max(i for i, b in enumerate(r) if "automerge: true" in b)
        hits = [i for i, b in enumerate(r) if "family-ai/test-gate-required" in b]
        self.assertEqual(len(hits), 1)
        i = hits[0]
        self.assertGreater(i, last_auto)
        self.assertIn("automerge: false", r[i])
        self.assertIn("T1 toolset", r[i])
        self.assertNotIn("enabled: false", r[i])
        rest = r[i].split("matchFileNames", 1)
        self.assertNotIn("match", rest[0] + rest[1].split("]", 1)[1])

    def test_open_webui_is_one_group(self):
        r = rules(code(RC.read_text()))
        hits = [b for b in r if 'groupName: "family-ai open-webui"' in b]
        self.assertEqual(len(hits), 1)
        self.assertIn('matchPackageNames: ["ghcr.io/open-webui/open-webui"]', hits[0])
        self.assertIn("automerge: false", hits[0])


class RegistriesWithoutReleaseDate(unittest.TestCase):
    """tsk-2026-11-20-933 (AGR-126): ghcr.io and other non-Docker-Hub registries give Renovate no releaseTimestamp
    (docker datasource, 45.30.2: only Docker Hub tag_last_pushed). In home-automation and the twin the age is required."""

    def setUp(self):
        self.c = code(RC.read_text())
        self.r = rules(self.c)
        hits = [i for i, b in enumerate(self.r)
                if 'minimumReleaseAgeBehaviour: "timestamp-required"' in b and "kubernetes/main/apps/ha-twin/**" in b]
        self.assertEqual(len(hits), 1)
        self.i, self.b = hits[0], self.r[hits[0]]

    def test_global_default_stays_optional_so_other_paths_keep_flowing(self):
        self.assertIn('minimumReleaseAgeBehaviour: "timestamp-optional"', self.c.split("packageRules: [")[0])

    def test_scoped_to_home_automation_and_twin_docker_datasource(self):
        self.assertIn('matchDatasources: ["docker"]', self.b)
        self.assertIn("kubernetes/main/apps/home-automation/**", self.b)
        self.assertIn("kubernetes/main/apps/ha-twin/**", self.b)
        self.assertNotIn("automerge", self.b)

    def test_regex_matches_every_registry_except_docker_hub(self):
        pat = re.search(r'matchPackageNames: \["/(.+)/"\]', self.b).group(1).replace("\\\\", "\\")
        for name in ("ghcr.io/home-operations/home-assistant", "quay.io/x/y", "registry.k8s.io/pause", "localhost:5000/a/b"):
            if "." in name.split("/")[0]:
                self.assertRegex(name, pat, name)
        for name in ("library/redis", "eclipse-mosquitto", "koenkk/zigbee2mqtt", "zwavejs/zwave-js-ui"):
            self.assertNotRegex(name, pat, name)

    def test_rule_does_not_automerge(self):
        self.assertNotIn("automerge: true", self.b)


class C2KeyOnlyInInit(unittest.TestCase):
    def test_key_mounted_only_by_init_container(self):
        y = CRONJOB.read_text()
        init, main = y.split("          containers:\n", 1)
        main_spec = main.split("          volumes:\n", 1)[0]
        self.assertIn("mountPath: /secrets", init)
        self.assertNotIn("github-app-key", main_spec)
        self.assertNotIn("GITHUB_APP_KEY_PATH", main_spec)
        self.assertRegex(y, r"name: gh-token\n\s+emptyDir:\n\s+medium: Memory")

    def test_token_script_requests_and_checks_exact_set(self):
        js = TOKEN.read_text()
        self.assertIn('const WANT = { contents: "write", issues: "write", metadata: "read", pull_requests: "write" };', js)
        self.assertNotIn("workflows", js.split("const WANT", 1)[1].split("process.exit(1);\n}\nif (process.env.TOKEN_OUT)")[0].replace("No workflows", ""))
        self.assertIn("FAIL CLOSED", js)


class ExporterIdentity(unittest.TestCase):
    def test_only_self_hosted_renovate_is_monitored(self):
        manifest = (EXPORTER.parents[1] / "exporter.yaml").read_text()
        env = re.findall(r"^ *- name: (RENOVATE_BOT_LOGINS|RENOVATE_AUTHOR_EMAILS)\s+value: (.+)$", manifest, re.M)
        bot = "sheijden-mac-mini-agent[bot]"
        self.assertCountEqual([(name, value.strip().strip("\"'")) for name, value in env], [
            ("RENOVATE_BOT_LOGINS", bot),
            ("RENOVATE_AUTHOR_EMAILS", f"274214848+{bot}@users.noreply.github.com"),
        ])


class ExporterLastContainerCommit(unittest.TestCase):
    """tsk-2026-12-16-907: the App writes far more than 100 commits a day, so one page per author misses the landings."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location("aiops_exporter", EXPORTER)
        self.x = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.x)
        self.x.BOTS, self.x.BOT_EMAILS = ["app[bot]"], ["app@example.invalid"]
        self.x.log = lambda msg: None
        self.commits, self.calls = [], []
        self.x.gh_get = self.fake_get

    def fake_get(self, path, params):
        if not path.endswith("/commits"):
            return []
        self.calls.append(params)
        since = params.get("since", "")
        rows = [c for c in self.commits if c["commit"]["committer"]["date"] >= since]
        start = (params.get("page", 1) - 1) * params["per_page"]
        return rows[start:start + params["per_page"]]

    def history(self, *titles_and_ages):
        """(title, count, age in days of the newest of them), newest first."""
        for title, count, age in titles_and_ages:
            for i in range(count):
                when = datetime.now(timezone.utc) - timedelta(days=age, seconds=i)
                self.commits.append({"commit": {"message": title,
                                                "committer": {"date": when.strftime("%Y-%m-%dT%H:%M:%SZ")}}})

    def value(self):
        self.x.poll_github()
        return self.x._gh["last_container_commit"]

    def age_days(self):
        return (time.time() - self.value()) / 86400

    def test_landing_behind_the_first_page_is_found_and_paging_stops_there(self):
        self.history(("ops-log drain", 250, 0), ("chore(container): update image x", 1, 1), ("ops-log drain", 500, 2))
        self.assertAlmostEqual(self.age_days(), 1, delta=0.1)
        self.assertEqual(len(self.calls), 3)

    def test_nothing_in_the_whole_window_is_zero(self):
        self.history(("ops-log drain", 250, 0), ("chore(container): old", 1, 45))
        self.assertEqual(self.value(), 0.0)
        self.assertEqual(self.x._gh["up"], 1)

    def test_page_limit_without_a_hit_is_unknown_not_zero(self):
        self.x.MAX_COMMIT_PAGES = 3
        self.history(("ops-log drain", 400, 0), ("chore(container): unread", 1, 1))
        with self.assertRaisesRegex(RuntimeError, "not fully read"):
            self.x.poll_github()
        self.assertIsNone(self.x._gh["last_container_commit"])
        self.assertEqual(self.x._gh["up"], 0)
        self.assertEqual(self.x._gh["last_success"], 0.0)  # RenovateMonitorBlind sees this
        self.assertEqual(len(self.calls), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
