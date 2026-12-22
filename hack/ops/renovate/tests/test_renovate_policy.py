#!/usr/bin/env python3
"""Argus C1/C2/C3 (tsk-2026-11-20-933): Renovate automerge policy and key isolation, text-level (no json5/yaml
in stdlib), same approach as hack/ops/pin-guard/tests/test_pin_guard.py RenovateF4."""
from __future__ import annotations

import pathlib
import re
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
RC = REPO_ROOT / ".renovaterc.json5"
CRONJOB = REPO_ROOT / "kubernetes/main/apps/renovate/renovate/app/cronjob.yaml"
TOKEN = REPO_ROOT / "kubernetes/main/apps/renovate/renovate/app/scripts/gh-app-token.mjs"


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

    def test_caps_stay_low(self):
        c = code(RC.read_text())
        for line in ("prHourlyLimit: 2,", "prConcurrentLimit: 10,", "branchConcurrentLimit: 10,"):
            self.assertIn(line, c)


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


if __name__ == "__main__":
    unittest.main(verbosity=2)
