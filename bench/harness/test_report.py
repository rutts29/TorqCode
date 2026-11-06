"""The paired comparison, task ordering, and fleet metrics that do not need a run."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fleet_metrics  # noqa: E402
import report  # noqa: E402
from common import order_tasks  # noqa: E402


def task(tid: str, tokens: int, passed: bool = True, status: str = "landed") -> dict:
    return {"id": tid, "status": status, "hidden_pass": passed, "tokens_total": tokens, "cost_usd": tokens / 1000, "rejections": []}


def run(setup: str, tasks: list[dict], instrument: dict | None = None) -> dict:
    return {"setup": setup, "run_id": f"{setup}-x", "tasks": tasks, "config": {"order": "fixed"},
            "instrument_failures": {"tasks": instrument or {}, "usage_endpoint_errors": []}}


class Paired(unittest.TestCase):
    def test_one_run_each_prints_differences_and_no_interval(self):
        out = report.paired([run("S2", [task("a", 1000), task("b", 3000)]), run("S3", [task("a", 500), task("b", 2500)])])
        self.assertIn("S3 - S2: 1 vs 1 run(s), 2 common task(s)", out)
        self.assertIn("tokens: mean paired difference -500.000; one run per setup, so no interval", out)

    def test_repeats_get_an_interval_that_names_its_resampling_unit(self):
        a = [run("S2", [task("a", 1000), task("b", 3000)]), run("S2", [task("a", 1200), task("b", 3200)])]
        b = [run("S3", [task("a", 600), task("b", 2600)]), run("S3", [task("a", 800), task("b", 2800)])]
        out = report.paired(a + b)
        self.assertIn("95% paired bootstrap", out)
        self.assertIn("resampling tasks, then runs within each setup", out)

    def test_bootstrap_of_a_constant_difference_is_that_difference(self):
        lo, hi = report._bootstrap_ci({"a": [1.0, 1.0], "b": [5.0, 5.0]}, {"a": [3.0, 3.0], "b": [7.0, 7.0]}, draws=200)
        self.assertEqual((lo, hi), (2.0, 2.0))

    def test_instrument_failures_are_left_out_and_named(self):
        out = report.paired([run("S2", [task("a", 1000), task("b", 3000, False, "harness_error")], {"b": "harness_error"}),
                             run("S3", [task("a", 500), task("b", 2500)])])
        self.assertIn("1 common task(s); left out for instrument failures: ['b']", out)
        self.assertIn("Instrument failures, not counted as task failures", out)
        self.assertIn("hidden tests pass (1/0): mean paired difference +0.000", out)

    def test_a_single_setup_has_nothing_to_pair(self):
        self.assertEqual(report.paired([run("S3", [task("a", 1)])]), "")

    def test_the_denominator_leaves_instrument_failures_out(self):
        rows = [task("a", 1), task("b", 1, False, "token_refused"), task("c", 1, False, "agent_failed")]
        got = report.instrument_failures(rows, [], None, {}, {"error": "claude-usage.sh exit 22"})
        self.assertEqual(got["tasks"], {"b": "token_refused"})  # an agent's own failure stays a task failure
        self.assertEqual(got["usage_endpoint_errors"], ["claude-usage.sh exit 22"])


class Order(unittest.TestCase):
    tasks = [{"id": "a"}, {"id": "b"}, {"id": "c"}, {"id": "d"}]

    def ids(self, order: str) -> list[str]:
        return [t["id"] for t in order_tasks(self.tasks, order)]

    def test_orders(self):
        self.assertEqual(self.ids("fixed"), ["a", "b", "c", "d"])
        self.assertEqual(self.ids("reverse"), ["d", "c", "b", "a"])
        self.assertEqual(self.ids("c,a,d,b"), ["c", "a", "d", "b"])
        self.assertEqual(self.ids("random:7"), self.ids("random:7"))
        self.assertEqual(sorted(self.ids("random:7")), ["a", "b", "c", "d"])

    def test_an_explicit_order_must_name_exactly_the_tasks(self):
        with self.assertRaises(SystemExit):
            self.ids("a,b")


class FleetMetrics(unittest.TestCase):
    def test_coverage_matches_fleets_rule(self):
        self.assertTrue(fleet_metrics.covers("rich/console.py", "rich/console.py"))
        self.assertTrue(fleet_metrics.covers("rich", "rich/console.py"))
        self.assertFalse(fleet_metrics.covers("rich/con", "rich/console.py"))
        self.assertTrue(fleet_metrics.covers("rich/*.py", "rich/console.py"))

    def test_waits_pair_up_per_agent(self):
        ev = [{"type": "wait_started", "actor": "a", "payload": {"agent": "a"}, "created_at": "2026-11-06T10:00:00Z"},
              {"type": "wait_ended", "actor": "a", "payload": {"agent": "a", "reason": "granted"}, "created_at": "2026-11-06T10:00:30Z"}]
        self.assertEqual(fleet_metrics._waits(ev), {"a": {"waits": 1, "total_s": 30.0, "longest_s": 30.0, "by_reason": {"granted": 1}}})

    def test_tool_usage_counts_calls_results_and_hooks_from_the_stream(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "agents" / "agent-1" / "t.0.jsonl"
            log.parent.mkdir(parents=True)
            lines = [{"type": "system", "subtype": "hook_started", "hook_event": "PreToolUse"},
                     {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "x", "name": "mcp__fleet__board_intents", "input": {}}]}},
                     {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "x", "content": [{"type": "text", "text": "hello"}]}]}},
                     {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "y", "name": "Read", "input": {}}]}}]
            log.write_text("\n".join(json.dumps(l) for l in lines) + "\nnot json\n")
            got = fleet_metrics.tool_usage(Path(d))
        self.assertEqual(got["agent-1"], {"tools": {"board_intents": 1}, "result_bytes": {"board_intents": 5}, "hook_calls": 1})


if __name__ == "__main__":
    unittest.main()
