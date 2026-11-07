"""Pieces of the workload path that need no container: cost, the first edit, flaky retries, similarity, the leak scan."""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pricing  # noqa: E402
import report  # noqa: E402
import scoring  # noqa: E402
import stream  # noqa: E402
import workload as workloads  # noqa: E402
from sandbox import SuiteResult  # noqa: E402
from test_stream import assistant, lines  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
TRACKED = {"rich/console.py", "tests/test_console.py", "README.md", "libs/core/x/y.py"}


def bash(command: str) -> dict:
    return {"type": "tool_use", "name": "Bash", "input": {"command": command}}


class Cost(unittest.TestCase):
    def test_reproduces_a_real_result_line(self):
        # docs/proof/m5-s3-real, tty-interactive: the CLI reported $0.0781119.
        usage = stream.usage_by_model({"claude-sonnet-5-5": {
            "inputTokens": 14, "outputTokens": 2540, "cacheReadInputTokens": 102319, "cacheCreationInputTokens": 10613,
            "cacheCreationEphemeral5mInputTokens": 0, "cacheCreationEphemeral1hInputTokens": 10613}})
        got, unpriced = pricing.cost(usage)
        self.assertEqual(unpriced, [])
        self.assertAlmostEqual(got, 0.0781119, places=6)

    def test_five_minute_writes_have_their_own_price(self):
        usage = stream.usage_by_model({"claude-sonnet-5-5": {"cacheCreationInputTokens": 1_000_000, "cacheCreationEphemeral5mInputTokens": 1_000_000}})
        self.assertAlmostEqual(pricing.cost(usage)[0], 2.5)

    def test_unknown_model_is_reported_not_priced(self):
        self.assertEqual(pricing.cost({"claude-fake": pricing.zero_usage()}), (0.0, ["claude-fake"]))

    def test_cross_check_and_share(self):
        usage = {"claude-sonnet-5-5": {**pricing.zero_usage(), "cache_write_1h": 1_000_000, "output": 400_000}}
        c = report.cost_measures(usage, 8.0)
        self.assertEqual(c["computed_usd"], 8.0)
        self.assertEqual(c["difference_usd"], 0.0)
        self.assertEqual(c["cache_write_cost_share"], 0.5)


class FirstEdit(unittest.TestCase):
    def edit_of(self, command: str):
        return stream.first_edit("Bash", {"command": command}, TRACKED, {"rich", "tests", "libs"})

    def test_reading_is_not_an_edit(self):
        for command in ("cat rich/console.py", "grep -n x rich/console.py > /tmp/out", "python -m pytest tests 2>&1 | tail -3",
                        "git diff > /tmp/d.patch", "sed -n 1,5p rich/console.py", "python -c 'print(open(\"rich/console.py\").read())'",
                        "git apply --check x.patch", "ls > files.txt"):
            self.assertIsNone(self.edit_of(command), command)

    def test_writing_is_an_edit(self):
        for command, target in (
            ("cat > rich/pager.py <<'EOF'\nimport os\nif a > b: pass\nEOF", "rich/pager.py"),
            ("echo x >> rich/console.py", "rich/console.py"),
            ("sed -i 's/a/b/' rich/console.py", "rich/console.py"),
            ("cd libs/core && sed -i.bak 's/a/b/' x/y.py", "x/y.py"),
            ("printf x | tee -a README.md", "README.md"),
            ("python - <<'E'\np='rich/console.py'\ns=open(p).read()\nopen(p,'w').write(s)\nE", "rich/console.py"),
            ("python3 - <<EOF\nfrom pathlib import Path\nPath('rich/console.py').write_text('x')\nEOF", "rich/console.py"),
            ("git apply my.patch", "<unknown>"),
            ("cp /tmp/x /workspace/tests/test_console.py", "/workspace/tests/test_console.py"),
        ):
            edit = self.edit_of(command)
            self.assertIsNotNone(edit, command)
            self.assertEqual(edit["target"], target, command)

    def test_exploration_counts_messages_before_the_edit(self):
        path = lines(
            assistant("m1", bash("cat rich/console.py"), input_tokens=1, cache_read_input_tokens=100, output_tokens=5),
            assistant("m2", bash("grep -n x rich/console.py"), input_tokens=2, cache_creation_input_tokens=50, output_tokens=7),
            assistant("m3", bash("sed -i 's/a/b/' rich/console.py"), input_tokens=3, cache_read_input_tokens=900, output_tokens=9),
            assistant("m4", bash("cat rich/console.py"), input_tokens=4, output_tokens=1),
        )
        out = stream.parse_stream(path, TRACKED)
        self.assertEqual(out["first_edit"]["target"], "rich/console.py")
        self.assertEqual(out["exploration_tokens"], {"input": 3, "cache_write": 50, "cache_read": 100, "output": 12})

    def test_workload_paths_in_bash(self):
        path = lines(assistant("m1", bash("cat libs/core/x/y.py rich/console.py"), input_tokens=1))
        out = stream.parse_stream(path, TRACKED)
        self.assertEqual(sorted(out["files_in_bash"]), ["libs/core/x/y.py", "rich/console.py"])


class FlakySandbox:
    """Answers from a script: label -> {node: outcome}, the way run_suite would."""

    def __init__(self, script: dict) -> None:
        self.script, self.calls = script, []

    def run_suite(self, tree, label, *nodes, extra_targets=()):
        self.calls.append((label, nodes))
        outcomes = {n: (o, "") for n, o in self.script[label].items()}
        failed = any(o in ("failed", "error") for o in self.script[label].values())
        return SuiteResult(label=label, exit=1 if failed else 0, wall_s=0, cpu_s=0, slot_wait_s=0, outcomes=outcomes, log_tail="", started_at=0, ended_at=0)


class Retry(unittest.TestCase):
    def test_pass_on_rerun_is_flaky_and_green(self):
        s = FlakySandbox({"c": {"a": "failed", "b": "passed"}, "c-retry1": {"a": "passed"}})
        flaky: list[dict] = []
        res = scoring.confirmed_suite(s, Path("."), "c", flaky)
        self.assertTrue(res.passed)
        self.assertEqual(res.outcomes["a"][0], "passed")
        self.assertEqual([f["test"] for f in flaky], ["a"])
        self.assertEqual(s.calls, [("c", ()), ("c-retry1", ("a",))])

    def test_three_failures_count(self):
        s = FlakySandbox({"c": {"a": "failed"}, "c-retry1": {"a": "failed"}, "c-retry2": {"a": "failed"}})
        flaky: list[dict] = []
        res = scoring.confirmed_suite(s, Path("."), "c", flaky)
        self.assertFalse(res.passed)
        self.assertEqual(flaky, [])
        self.assertEqual(len(s.calls), 3)

    def test_only_what_still_fails_is_rerun(self):
        s = FlakySandbox({"c": {"a": "failed", "b": "failed"}, "c-retry1": {"a": "passed", "b": "failed"}, "c-retry2": {"b": "passed"}})
        flaky: list[dict] = []
        self.assertTrue(scoring.confirmed_suite(s, Path("."), "c", flaky).passed)
        self.assertEqual([c[1] for c in s.calls], [(), ("a", "b"), ("b",)])
        self.assertEqual([f["test"] for f in flaky], ["a", "b"])

    def test_an_id_pytest_cannot_select_falls_back_to_the_full_suite(self):
        s = FlakySandbox({"c": {"a[x]": "failed"}, "c-retry1": {}, "c-retry1-full": {"a[x]": "passed"}})
        flaky: list[dict] = []
        self.assertTrue(scoring.confirmed_suite(s, Path("."), "c", flaky).passed)
        self.assertEqual(s.calls[-1], ("c-retry1-full", ()))

    def test_mass_failure_is_not_retried(self):
        many = {f"t{i}": "failed" for i in range(scoring.RETRY_MAX_NODES + 1)}
        s = FlakySandbox({"c": many})
        self.assertFalse(scoring.confirmed_suite(s, Path("."), "c", []).passed)
        self.assertEqual(len(s.calls), 1)


class Similarity(unittest.TestCase):
    def test_ratio(self):
        self.assertEqual(report.diff_similarity("+a\n+b\n", "+a\n+b\n"), 1.0)
        self.assertEqual(report.diff_similarity("+a\n+b\n", "+c\n+d\n"), 0.0)
        self.assertEqual(report.diff_similarity("+a\n+b\n", "+a\n+c\n"), 0.5)

    def test_position_and_context_do_not_count(self):
        one = "diff --git a/f b/f\nindex 111..222 100644\n@@ -1,3 +1,4 @@ def f\n old\n+new\n"
        two = "diff --git a/f b/f\nindex 333..444 100644\n@@ -90,3 +99,4 @@ def g\n other\n+new\n"
        self.assertEqual(report.diff_similarity(one, two), 1.0)

    def test_label_flags_differences(self):
        def run(load, date):
            return {"environment": {"load_start": load, "started_at": date}, "setup": "S0", "models": ["m"], "fake_agent": False}
        same = report.comparison_label("w", [run(1.0, "2026-11-06T01"), run(1.5, "2026-11-06T02")])
        self.assertIn("similar", same)
        self.assertIn("same day", same)
        differ = report.comparison_label("w", [run(1.0, "2026-11-06T01"), run(9.0, "2026-11-07T02")])
        self.assertIn("DIFFERS", differ)
        self.assertIn("DIFFER;", differ)


class Workloads(unittest.TestCase):
    def test_rich_sets_derive_what_repo_json_would_say(self):
        for d in ("tasks", "tasks-heavy"):
            w = workloads.load(ROOT / "bench" / d)
            self.assertEqual((w.kind, w.leak_target, w.image), ("rich", "rich", workloads.RICH_IMAGE))
            self.assertEqual(len(w.load_tasks()), 8)
            self.assertTrue(w.repo["pin"])
            self.assertEqual(w.hidden_target(w.load_tasks()[0]), w.load_tasks()[0]["hidden_tests"]["file"])

    def test_repo_workloads_take_their_targets_and_paths(self):
        w = workloads.load(ROOT / "bench" / "workloads" / "langchain_v1")
        self.assertEqual((w.kind, w.leak_target, w.workdir), ("repo", "langchain", "libs/langchain_v1"))
        task = w.load_tasks()[0]
        self.assertTrue(w.hidden_target(task).startswith("libs/langchain_v1/tests/"))
        self.assertEqual(w.suite_cwd(), "/workspace/libs/langchain_v1")
        self.assertEqual(w.fleet_config()["test_paths"], ["libs/langchain_v1/tests/unit_tests"])
        self.assertIn("--disable-socket", w.verifier_overlay()["pytest_args"])
        self.assertNotIn("tests/unit_tests", w.verifier_overlay()["pytest_args"])
        self.assertEqual(workloads.load(ROOT / "bench" / "workloads" / "fastmcp").suite_cwd(), "/workspace")

    def test_suite_script_deselects_quarantine_and_narrows_to_nodes(self):
        w = workloads.load(ROOT / "bench" / "workloads" / "fastmcp")
        w.quarantine = lambda: ["tests/a.py::t"]
        full = w.suite_script(100, (), ("tests/extra.py",))
        self.assertIn("--deselect tests/a.py::t", full)
        self.assertIn("-n 2", full)
        self.assertIn("tests/extra.py", full)
        rerun = w.suite_script(100, ("tests/b.py::t[x y]",), ())
        self.assertIn("'tests/b.py::t[x y]'", rerun)
        self.assertIn("-n 0", rerun)
        self.assertNotIn("--deselect", rerun)
        self.assertNotIn("pytest tests -m", rerun)


class Quarantine(unittest.TestCase):
    def test_extra_entries_reach_landing_scoring_and_the_verifier(self):
        w = workloads.load(ROOT / "bench" / "workloads" / "fastmcp")
        w.repo = {**w.repo, "quarantine_extra": [{"node": "tests/m.py::test_machine", "reason": "measures the box"}]}
        self.assertIn("tests/m.py::test_machine", w.quarantine())
        self.assertEqual(len(w.quarantine()), len(set(w.quarantine())))
        self.assertIn("--deselect tests/m.py::test_machine", w.suite_script(100, (), ()))
        args = w.verifier_overlay()["pytest_args"]
        self.assertEqual(args[args.index("tests/m.py::test_machine") - 1], "--deselect")


class EditWarnings(unittest.TestCase):
    def test_counts_by_via_and_time_since_first_seen(self):
        import fleet_metrics
        events = [
            {"type": "edit_warned", "actor": "agent-1", "created_at": "2026-11-07T00:00:10+00:00", "payload": {"agent": "agent-1", "warned": {
                "via": "submit", "paths": ["a.py"], "first_seen": {"a.py": "2026-11-07T00:00:04+00:00"}}}},
            {"type": "edit_warned", "actor": "agent-2", "created_at": "2026-11-07T00:00:12+00:00", "payload": {"agent": "agent-2", "warned": {
                "via": "commit", "paths": ["b.py"], "first_seen": {"b.py": "2026-11-07T00:00:12+00:00"}}}},
            {"type": "edit_warn_cleared", "actor": "agent-1", "created_at": "2026-11-07T00:00:20+00:00", "payload": {"agent": "agent-1", "warned": {
                "via": "call", "paths": ["a.py"], "first_seen": {"a.py": "2026-11-07T00:00:04+00:00"}}}},
        ]
        got = fleet_metrics.edit_warnings(events)
        self.assertEqual(got["by_via"], {"submit": 1, "commit": 1})
        self.assertEqual(got["cleared"], 1)
        self.assertEqual(got["warnings"][0]["seen_to_warned_s"], {"a.py": 6.0})


class LeakScan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("scan_rich", ROOT / "bench" / "agent-image" / "scan_rich.py")
        cls.scan = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.scan)

    def test_target_is_per_package(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "fastmcp").mkdir()
            (Path(d) / "fastmcp" / "__init__.py").write_text("")
            self.assertEqual(self.scan.scan(d, (), "dspy")[0], [])
            self.assertEqual(len(self.scan.scan(d, (), "fastmcp")[0]), 1)

    def test_editable_dist_info_is_not_a_copy_but_a_real_record_is(self):
        with tempfile.TemporaryDirectory() as d:
            info = Path(d) / "fastmcp-1.0.dist-info"
            info.mkdir()
            (info / "RECORD").write_text("_editable_impl_fastmcp.pth,,\nfastmcp-1.0.dist-info/METADATA,,\n")
            self.assertEqual(self.scan.scan(d, (), "fastmcp")[0], [])
            (info / "RECORD").write_text("fastmcp/server.py,,\n")
            self.assertEqual(len(self.scan.scan(d, (), "fastmcp")[0]), 1)

    def test_inside_an_archive(self):
        import zipfile
        with tempfile.TemporaryDirectory() as d:
            zipfile.ZipFile(Path(d) / "x.whl", "w").writestr("dspy/__init__.py", "")
            self.assertEqual(len(self.scan.scan(d, (), "dspy")[0]), 1)
            self.assertEqual(self.scan.scan(d, (), "fastmcp")[0], [])

    def test_rich_keeps_its_markers_and_dist_info(self):
        self.assertTrue(self.scan.is_copy_path("x/rich/prompt.py"))
        self.assertTrue(self.scan.is_copy_path("x/rich-1.0.dist-info/METADATA"))
        self.assertFalse(self.scan.is_copy_path("x/fastmcp/prompt.py", "fastmcp"))


if __name__ == "__main__":
    unittest.main()
