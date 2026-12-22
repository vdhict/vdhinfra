#!/usr/bin/env python3
"""Tests for the Renovate post-merge check (tsk-2026-11-20-933). A small real git repo as fixture, a fake cluster and
a fake clock. Run: python3 hack/ops/renovate/tests/test_postmerge_check.py   (needs git and PyYAML)"""
import contextlib
import importlib.util
import io
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "kubernetes/main/apps/renovate/postmerge-check/app/postmerge_check.py"
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("postmerge_check", SCRIPT)
pmc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pmc)

APPS = "kubernetes/main/apps"
DIGEST = {"old": "sha256:" + "a" * 64, "new": "sha256:" + "b" * 64}


def ks_yaml(name, path):
    return (f"apiVersion: kustomize.toolkit.fluxcd.io/v1\nkind: Kustomization\nmetadata:\n  name: {name}\n"
            f"  namespace: flux-system\nspec:\n  path: ./{path}\n"
            "  sourceRef:\n    kind: GitRepository\n    name: flux-system\n")


def base_files():
    files = {
        "README.md": "x\n",
        "kubernetes/main/cluster/kustomization.yaml": "resources:\n  - ./cluster-apps.yaml\n  - ./settings.yaml\n",
        "kubernetes/main/cluster/cluster-apps.yaml": ks_yaml("cluster-apps", APPS),
        "kubernetes/main/cluster/settings.yaml": "kind: ConfigMap\n",
        "kubernetes/main/components/shared/kustomization.yaml": "kind: Component\nresources:\n  - chart.yaml\n",
        "kubernetes/main/components/shared/chart.yaml": "tag: 1\n",
        f"{APPS}/home/kustomization.yaml": "resources:\n  - ./a/install.yaml\n  - ./b/install.yaml\n"
                                           "  - ./cron/install.yaml\n",
        f"{APPS}/home/b/app/files/run.sh": "echo 1\n",
        f"{APPS}/home/unused/app.yaml": "kind: ConfigMap\n",
    }
    for app, extra in (("a", "components:\n  - ../../../../components/shared\n"),
                       ("b", "components:\n  - ../../../../components/shared\n"
                             "configMapGenerator:\n  - name: s\n    files:\n      - run.sh=files/run.sh\n"),
                       ("cron", "")):
        files[f"{APPS}/home/{app}/install.yaml"] = ks_yaml(app, f"{APPS}/home/{app}/app")
        files[f"{APPS}/home/{app}/app/kustomization.yaml"] = "resources:\n  - ./app.yaml\n" + extra
        files[f"{APPS}/home/{app}/app/app.yaml"] = "version: 1\n"
    return files


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        self.git("init", "-q", "-b", "main")
        self.base = self.commit(base_files())
        self.repo = pmc.Repo(str(self.dir))

    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c",
                               "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", "-C", str(self.dir), *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files, remove=(), message="change"):
        for name, text in files.items():
            (self.dir / name).parent.mkdir(parents=True, exist_ok=True)
            (self.dir / name).write_text(text)
        for name in remove:
            (self.dir / name).unlink()
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def touch(self, sha):
        return pmc.touched(pmc.flux_graph(self.repo.tree(sha)), pmc.flux_graph(self.repo.tree(f"{sha}^1")),
                           self.repo.changed(sha))

    # ---- fake cluster
    def cluster(self, sha, **revisions):
        """Everything healthy at sha; revisions: {app: other sha}."""
        ready = [{"type": "Ready", "status": "True", "reason": "ReconciliationSucceeded"}]
        items = [{"kind": "GitRepository", "metadata": {"name": "flux-system", "namespace": "flux-system",
                                                        "generation": 1},
                  "status": {"observedGeneration": 1, "conditions": ready}},
                 {"kind": "OCIRepository", "metadata": {"name": "app-template", "namespace": "home", "generation": 1},
                  "status": {"observedGeneration": 1, "conditions": ready,
                             "artifact": {"revision": f"5.0.0@{DIGEST['new']}"}}}]
        for name in ("flux-system", "cluster-apps", "a", "b", "cron"):
            inventory = {"a": ["home_a_helm.toolkit.fluxcd.io_HelmRelease"],
                         "b": ["home_b_helm.toolkit.fluxcd.io_HelmRelease", "home_extra_apps_Deployment"],
                         "cron": ["home_cron_batch_CronJob"]}.get(name, [])
            items.append({"kind": "Kustomization",
                          "metadata": {"name": name, "namespace": "flux-system", "generation": 1}, "spec": {},
                          "status": {"observedGeneration": 1, "conditions": ready,
                                     "lastAppliedRevision":
                                         f"refs/heads/deploy@sha1:{revisions.get(name, sha)}",
                                     "inventory": {"entries": [{"id": i, "v": "v1"} for i in inventory]}}})
        for name in ("a", "b"):
            items.append({"kind": "HelmRelease", "metadata": {"name": name, "namespace": "home", "generation": 1},
                          "spec": {"chartRef": {"kind": "OCIRepository", "name": "app-template"}},
                          "status": {"observedGeneration": 1, "conditions": ready,
                                     "lastAttemptedRevisionDigest": DIGEST["new"]}})
        for name, labels in (("a", True), ("b", True), ("extra", False)):
            items.append({"kind": "Deployment",
                          "metadata": {"name": name, "namespace": "home", "generation": 2, "labels":
                                       {"helm.toolkit.fluxcd.io/name": name,
                                        "helm.toolkit.fluxcd.io/namespace": "home"} if labels else {}},
                          "spec": {"replicas": 1}, "status": {"observedGeneration": 2, "replicas": 1,
                                                              "updatedReplicas": 1, "availableReplicas": 1}})
        items.append({"kind": "CronJob", "metadata": {"name": "cron", "namespace": "home"}, "spec": {}, "status": {}})
        return items

    @staticmethod
    def pick(items, kind, name):
        return next(o for o in items if o["kind"] == kind and o["metadata"]["name"] == name)

    def run_check(self, sha, get_items, value="1", prom="http://prom", loki="http://loki", settle=180, **kw):
        now = [0.0]
        self.sleeps = 0

        def sleep(s):
            now[0] += s
            self.sleeps += 1

        def fetch(_url):
            result = [{"metric": {}, "value": [0, value]}] if value is not None else []
            return {"data": {"result": result}}

        return pmc.check(sha, self.repo, 900, settle, 30, prom, loki, get_items=get_items, fetch=fetch,
                         clock=lambda: now[0], sleep=sleep, **kw)


class Mapping(Fixture):
    def test_shared_component_hits_every_app_that_uses_it(self):
        sha = self.commit({"kubernetes/main/components/shared/chart.yaml": "tag: 2\n"})
        self.assertEqual(self.touch(sha), ({"a", "b"}, set(), []))

    def test_one_app(self):
        sha = self.commit({f"{APPS}/home/a/app/app.yaml": "version: 2\n"})
        self.assertEqual(self.touch(sha), ({"a"}, set(), []))

    def test_generator_file_with_a_key(self):
        sha = self.commit({f"{APPS}/home/b/app/files/run.sh": "echo 2\n"})
        self.assertEqual(self.touch(sha)[0], {"b"})

    def test_kustomization_object_itself(self):
        sha = self.commit({f"{APPS}/home/a/install.yaml": ks_yaml("a", f"{APPS}/home/a/app") + "  interval: 5m\n"})
        self.assertEqual(self.touch(sha)[0], {"a", "cluster-apps"})

    def test_cluster_settings_hit_everything(self):
        sha = self.commit({"kubernetes/main/cluster/settings.yaml": "kind: ConfigMap\ndata: {}\n"})
        self.assertEqual(self.touch(sha)[0], {"flux-system", "cluster-apps", "a", "b", "cron"})

    def test_deleted_app_must_be_gone(self):
        sha = self.commit({f"{APPS}/home/kustomization.yaml": "resources:\n  - ./b/install.yaml\n"
                                                              "  - ./cron/install.yaml\n"},
                          remove=[f"{APPS}/home/a/install.yaml"])
        names, gone, _ = self.touch(sha)
        self.assertEqual((names, gone), ({"cluster-apps"}, {"a"}))
        result = self.run_check(sha, lambda: self.cluster(sha))
        self.assertEqual(result["verdict"], "not_ok")

    def test_file_no_kustomization_renders_is_never_ok(self):
        sha = self.commit({f"{APPS}/home/unused/app.yaml": "kind: Secret\n"})
        self.assertEqual(self.touch(sha), (set(), set(), [f"{APPS}/home/unused/app.yaml"]))
        self.assertEqual(self.run_check(sha, lambda: self.cluster(sha))["verdict"], "not_measured")

    def test_merge_commit_is_compared_with_its_first_parent(self):
        self.git("checkout", "-q", "-b", "renovate/a")
        self.commit({f"{APPS}/home/a/app/app.yaml": "version: 2\n"})
        self.git("checkout", "-q", "main")
        self.commit({f"{APPS}/home/b/app/app.yaml": "version: 2\n"})
        self.git("merge", "-q", "--no-ff", "-m", "merge", "renovate/a")
        self.assertEqual(self.touch(self.git("rev-parse", "HEAD"))[0], {"a"})


class Verdict(Fixture):
    def setUp(self):
        super().setUp()
        self.sha = self.commit({"kubernetes/main/components/shared/chart.yaml": "tag: 2\n"})

    def test_all_good(self):
        result = self.run_check(self.sha, lambda: self.cluster(self.sha))
        self.assertEqual(result["verdict"], "ok")
        self.assertGreaterEqual(self.sleeps * 30, 180)  # it stayed good for the settle time
        for name in ("HelmRelease/home/a", "HelmRelease/home/b", "Deployment/home/a", "Deployment/home/extra",
                     "canary/home-assistant", "canary/zigbee2mqtt", "canary/flux-source"):
            self.assertEqual(result["objects"][name]["state"], "ok", name)

    def test_later_commit_that_contains_the_merge_is_fine(self):
        later = self.commit({"README.md": "y\n"})
        self.assertEqual(self.run_check(self.sha, lambda: self.cluster(later))["verdict"], "ok")

    def test_ready_on_an_old_revision(self):
        result = self.run_check(self.sha, lambda: self.cluster(self.sha, b=self.base))
        self.assertEqual(result["verdict"], "not_ok")
        self.assertIn("old revision", result["objects"]["Kustomization/b"]["why"])
        self.assertLessEqual(self.sleeps * 30, 900)

    def test_applied_commit_unknown_to_git_is_not_measured(self):
        result = self.run_check(self.sha, lambda: self.cluster(self.sha, b="f" * 40))
        self.assertEqual(result["verdict"], "not_measured")

    def test_arrives_late_but_in_time(self):
        looks = []

        def get():
            looks.append(1)
            return self.cluster(self.sha, **({"a": self.base} if len(looks) < 5 else {}))
        self.assertEqual(self.run_check(self.sha, get)["verdict"], "ok")

    def test_helmrelease_never_ready(self):
        items = self.cluster(self.sha)
        self.pick(items, "HelmRelease", "a")["status"]["conditions"] = [
            {"type": "Ready", "status": "False", "reason": "UpgradeFailed", "message": "secret text"}]
        result = self.run_check(self.sha, lambda: items)
        self.assertEqual(result["verdict"], "not_ok")
        self.assertIn("UpgradeFailed", result["objects"]["HelmRelease/home/a"]["why"])
        self.assertNotIn("secret text", str(result))

    def test_stalled_helmrelease_does_not_wait_for_the_deadline(self):
        items = self.cluster(self.sha)
        self.pick(items, "HelmRelease", "a")["status"]["conditions"] = [
            {"type": "Stalled", "status": "True", "reason": "RetriesExceeded"}]
        self.assertEqual(self.run_check(self.sha, lambda: items)["verdict"], "not_ok")
        self.assertEqual(self.sleeps, 0)

    def test_helmrelease_ready_on_the_previous_chart(self):
        items = self.cluster(self.sha)
        self.pick(items, "HelmRelease", "a")["status"]["lastAttemptedRevisionDigest"] = DIGEST["old"]
        result = self.run_check(self.sha, lambda: items)
        self.assertEqual(result["verdict"], "not_ok")
        self.assertIn("previous chart", result["objects"]["HelmRelease/home/a"]["why"])

    def test_helmrelease_without_chart_digest_is_not_measured(self):
        items = self.cluster(self.sha)
        del self.pick(items, "HelmRelease", "a")["status"]["lastAttemptedRevisionDigest"]
        self.assertEqual(self.run_check(self.sha, lambda: items)["verdict"], "not_measured")

    def test_workload_not_available(self):
        items = self.cluster(self.sha)
        self.pick(items, "Deployment", "b")["status"]["availableReplicas"] = 0
        self.assertEqual(self.run_check(self.sha, lambda: items)["verdict"], "not_ok")

    def test_flapping_workload_is_never_ok(self):
        looks = []

        def get():
            looks.append(1)
            items = self.cluster(self.sha)
            self.pick(items, "Deployment", "a")["status"]["availableReplicas"] = len(looks) % 3 and 1
            return items
        self.assertNotEqual(self.run_check(self.sha, get)["verdict"], "ok")

    def test_api_not_reachable(self):
        def get():
            raise pmc.NotMeasured("kubectl get exit 1")
        result = self.run_check(self.sha, get)
        self.assertEqual(result["verdict"], "not_measured")
        self.assertIn("not readable", result["reason"])

    def test_api_lost_at_the_end_is_not_measured_and_a_short_gap_is_survived(self):
        looks = []

        def lost():
            looks.append(1)
            if len(looks) > 3:
                raise pmc.NotMeasured("kubectl get exit 1")
            return self.cluster(self.sha)
        self.assertEqual(self.run_check(self.sha, lost)["verdict"], "not_measured")
        looks.clear()

        def gap():
            looks.append(1)
            if len(looks) in (2, 3):
                raise pmc.NotMeasured("kubectl get exit 1")
            return self.cluster(self.sha)
        self.assertEqual(self.run_check(self.sha, gap)["verdict"], "ok")

    def test_canary_down_and_canary_without_data(self):
        self.assertEqual(self.run_check(self.sha, lambda: self.cluster(self.sha), value="0")["verdict"], "not_ok")
        self.assertEqual(self.run_check(self.sha, lambda: self.cluster(self.sha), value=None)["verdict"],
                         "not_measured")
        self.assertEqual(self.run_check(self.sha, lambda: self.cluster(self.sha), value="NaN")["verdict"], "not_ok")
        self.assertEqual(self.run_check(self.sha, lambda: self.cluster(self.sha), prom="")["verdict"],
                         "not_measured")

    def test_suspended_app_is_skipped_but_all_suspended_is_not_measured(self):
        items = self.cluster(self.sha)
        self.pick(items, "Kustomization", "a")["spec"]["suspend"] = True
        result = self.run_check(self.sha, lambda: items)
        self.assertEqual((result["verdict"], result["skipped"]), ("ok", ["Kustomization/a"]))
        self.pick(items, "Kustomization", "b")["spec"]["suspend"] = True
        self.assertEqual(self.run_check(self.sha, lambda: items)["verdict"], "not_measured")

    def test_app_with_only_a_cronjob_is_not_measured(self):
        sha = self.commit({f"{APPS}/home/cron/app/app.yaml": "version: 2\n"})
        self.assertEqual(self.run_check(sha, lambda: self.cluster(sha))["verdict"], "not_measured")

    def test_range_covers_a_merge_hidden_behind_a_later_log_commit(self):
        later = self.commit({"README.md": "log\n"})
        old_app = lambda: self.cluster(later, a=self.base)  # noqa: E731  app a never got the merge
        self.assertEqual(self.run_check(later, old_app)["verdict"], "ok")  # the blind spot: head alone says ok
        result = self.run_check(later, old_app, base=self.base)
        self.assertEqual(result["verdict"], "not_ok")
        self.assertEqual(self.run_check(later, lambda: self.cluster(later), base=self.base)["verdict"], "ok")

    def test_base_that_is_not_an_ancestor_is_not_measured(self):
        self.git("checkout", "-q", "-b", "side", self.base)
        other = self.commit({"x.md": "x\n"})
        self.git("checkout", "-q", "main")
        self.assertRaises(pmc.NotMeasured, self.run_check, self.sha, lambda: self.cluster(self.sha), base=other)

    def test_settle_below_the_canary_window_is_refused(self):
        self.assertRaises(pmc.NotMeasured, self.run_check, self.sha, lambda: self.cluster(self.sha), settle=60)

    def test_inventory_with_unreadable_lines_is_unknown_never_ok(self):
        items = self.cluster(self.sha)
        self.pick(items, "Kustomization", "b")["status"]["inventory"]["entries"] = [{"id": "garbage", "v": "v1"}]
        result = self.run_check(self.sha, lambda: items)
        self.assertEqual(result["verdict"], "not_measured")
        self.assertEqual(result["objects"]["Kustomization/b"]["state"], "unknown")

    def test_nothing_flux_renders(self):
        sha = self.commit({"README.md": "z\n"})
        result = self.run_check(sha, lambda: self.cluster(self.sha))
        self.assertEqual((result["verdict"], result["kustomizations"]), ("ok", 0))


class CommandLine(Fixture):
    def main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = pmc.main([*args, "--repo", str(self.dir)])
        return code, out.getvalue()

    def test_exit_codes(self):
        for verdict, code in (("ok", 0), ("not_ok", 1), ("not_measured", 2)):
            fake = {"verdict": verdict, "reason": "r", "objects": {"x": {"state": "pending", "why": "w"}}}
            with mock.patch.object(pmc, "check", return_value=fake):
                got, text = self.main("--sha", self.base)
            self.assertEqual(got, code)
            self.assertIn(f"RENOVATE_POSTMERGE verdict={verdict} sha={self.base[:12]}", text)

    def test_crash_unknown_sha_and_unmerged_pr_are_not_measured(self):
        with mock.patch.object(pmc, "check", side_effect=KeyError("x")):
            self.assertEqual(self.main("--sha", self.base)[0], 2)
        self.assertEqual(self.main("--sha", "e" * 40)[0], 2)
        with mock.patch.object(pmc, "http_json", return_value={"merged": False}), \
                mock.patch.object(pmc.pr_sha, "__defaults__", (lambda _u: {"merged": False},)):
            code, text = self.main("--pr", "7")
        self.assertEqual(code, 2)
        self.assertIn("not merged", text)

    def test_branch_name_without_a_range_is_not_measured(self):
        with mock.patch.object(pmc, "check") as check:
            code, text = self.main("--sha", "main")
        self.assertEqual(code, 2)
        self.assertIn("--since", text)
        check.assert_not_called()

    def test_since_and_a_full_sha_reach_check(self):
        fake = {"verdict": "ok", "reason": "r", "objects": {}}
        with mock.patch.object(pmc, "check", return_value=fake) as check:
            self.assertEqual(self.main("--sha", "main", "--since", self.base)[0], 0)
            self.assertEqual(check.call_args.kwargs["base"], self.base)
            self.assertEqual(self.main("--sha", self.base)[0], 0)  # an explicit merge sha keeps the first-parent rule
            self.assertIsNone(check.call_args.kwargs["base"])

    def test_since_hours_without_an_older_commit_is_not_measured(self):
        self.assertEqual(self.main("--sha", "main", "--since-hours", "1")[0], 2)

    def test_kubectl_failure_is_not_measured(self):
        with mock.patch.object(pmc.subprocess, "run", return_value=mock.Mock(returncode=1)):
            self.assertRaises(pmc.NotMeasured, pmc.kube_items)
        with mock.patch.object(pmc.subprocess, "run", side_effect=FileNotFoundError):
            self.assertRaises(pmc.NotMeasured, pmc.kube_items)

    def test_only_reads(self):
        text = SCRIPT.read_text()
        self.assertEqual(text.count('["kubectl", "get"'), 1)
        self.assertEqual(text.count('"kubectl"'), 1)
        for verb in ("push", "commit", "revert", "merge", "reset", "checkout"):
            self.assertNotIn(f'git("{verb}"', text)


class WholeRepo(unittest.TestCase):
    """The mapping against this very repo: a new way of referencing files must not make apps invisible."""

    def test_every_kustomization_renders_something(self):
        repo = pmc.Repo(str(ROOT))
        graph = pmc.flux_graph(repo.tree("HEAD"))
        self.assertGreater(len(graph), 100)
        self.assertEqual([n for n, g in graph.items() if g["ours"] and not g["files"]], [])


class CronJobOnly(unittest.TestCase):
    CRON = {"metadata": {"name": "c", "namespace": "n"},
            "spec": {"jobTemplate": {"spec": {"template": {"spec": {"containers": [{"image": "x:2"}]}}}}}}

    @staticmethod
    def job(image, result, at="2026-01-02T00:00:00Z", owner="c"):
        return {"metadata": {"namespace": "n", "creationTimestamp": at,
                             "ownerReferences": [{"kind": "CronJob", "name": owner}]},
                "spec": {"template": {"spec": {"containers": [{"image": image}]}}},
                "status": {"conditions": [{"type": result, "status": "True"}]}}

    def state(self, *jobs):
        return pmc.cronjob_state(self.CRON, list(jobs))[0]

    def test_judged_on_the_newest_finished_job(self):
        old = self.job("x:1", "Complete", "2026-01-01T00:00:00Z")
        self.assertEqual(self.state(old, self.job("x:2", "Complete")), pmc.OK)
        self.assertEqual(self.state(old, self.job("x:2", "Failed")), pmc.FAILED)

    def test_new_version_not_run_yet(self):
        self.assertEqual(self.state(self.job("x:1", "Complete")), pmc.SKIPPED)
        self.assertEqual(self.state(self.job("x:1", "Failed")), pmc.UNKNOWN)

    def test_nothing_to_read_is_not_measured(self):
        self.assertEqual(self.state(), pmc.UNKNOWN)
        self.assertEqual(self.state(self.job("x:2", "Complete", owner="other")), pmc.UNKNOWN)


class ConfigMapFiles(Fixture):
    def test_a_script_naming_the_flux_api_is_not_parsed_as_yaml(self):
        head = self.commit({f"{APPS}/home/b/app/files/run.sh": "# kustomize.toolkit.fluxcd.io/v1\n  x: [\n"})
        self.assertIn("b", pmc.flux_graph(pmc.Repo(str(self.dir)).tree(head)))


class RenovateOnly(Fixture):
    """The CronJob judges Renovate merges only; a team commit in the same window is left alone."""

    def test_only_renovate_merges_are_in_scope(self):
        renovate = self.commit({f"{APPS}/home/a/app/app.yaml": "version: 2\n"},
                               message="chore(container): update image docker.io/x/y ( a to b ) (#1)")
        head = self.commit({f"{APPS}/home/b/app/app.yaml": "version: 2\n"}, message="ops: team change")
        _, names, gone, _, loose, need = pmc.scope(pmc.Repo(str(self.dir)), head, self.base, True)
        self.assertEqual((names, gone, loose, need), ({"a"}, set(), [], renovate))

    def test_no_renovate_merge_means_nothing_to_judge(self):
        head = self.commit({f"{APPS}/home/b/app/app.yaml": "version: 2\n"}, message="ops: team change")
        _, names, gone, _, _, need = pmc.scope(pmc.Repo(str(self.dir)), head, self.base, True)
        self.assertEqual((names, gone, need), (set(), set(), self.base))


class OwnNamespace(Fixture):
    def test_a_kustomization_outside_flux_system_is_found(self):
        head = self.commit({f"{APPS}/home/a/install.yaml": ks_yaml("a", f"{APPS}/home/a/app")
                            .replace("namespace: flux-system", "namespace: tenant")})
        graph = pmc.flux_graph(pmc.Repo(str(self.dir)).tree(head))
        self.assertEqual((graph["a"]["namespace"], graph["b"]["namespace"]), ("tenant", "flux-system"))
        live = {"kind": "Kustomization", "metadata": {"name": "a", "namespace": "tenant", "generation": 1},
                "spec": {"suspend": True}}
        states = pmc.evaluate([live], {"a"}, set(), graph, lambda _: True)
        self.assertEqual(states["Kustomization/a"][0], pmc.SKIPPED)


class InCluster(unittest.TestCase):
    def test_kubectl_call_has_no_override_that_drops_the_in_cluster_config(self):
        done = subprocess.CompletedProcess([], 0, stdout=b'{"items": []}')
        with mock.patch.object(pmc.subprocess, "run", return_value=done) as run:
            self.assertEqual(pmc.kube_items(), [])
        cmd = run.call_args.args[0]
        self.assertEqual([a for a in cmd if a.startswith(("--request-timeout", "--server", "--kubeconfig"))], [])
        self.assertTrue(run.call_args.kwargs.get("timeout"))


if __name__ == "__main__":
    unittest.main()
