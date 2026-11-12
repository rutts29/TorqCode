"""Conflicts under shared leases: markers on trunk, unresolved conflicts, resolve rounds in S2 and S3, and how the gate and the
friendliness block read them. Synthetic runs and logs only."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "analysis"))

import conflicts  # noqa: E402
import friendliness  # noqa: E402
import pilot_rules  # noqa: E402

TOK = {"input": 10, "output": 20, "cache_read": 300, "cache_write": 40}


def inv(attempt: int, tokens: dict | None = None, log: str | None = None, cost: float = 0.5, wall: float = 60.0) -> dict:
    return {"attempt": attempt, "tokens": tokens or dict(TOK), "cost_computed_usd": cost, "wall_s": wall, "failed": False, "log": log}


def stamp(s: int) -> str:
    return f"2026-11-12T10:00:{s:02d}.000Z"


def msg(mid: str, s: int, *tools) -> dict:
    return {"type": "assistant", "timestamp": stamp(s), "message": {"id": mid, "model": "claude-sonnet-5-5",
            "usage": {"input_tokens": 1, "output_tokens": 1, "cache_read_input_tokens": 100},
            "content": [{"type": "tool_use", "id": tid, "name": f"mcp__fleet__{name}", "input": {}} for tid, name in tools]}}


def result(s: int, tid: str, data: dict, error: bool = False) -> dict:
    return {"type": "user", "timestamp": stamp(s), "message": {"content": [
        {"type": "tool_result", "tool_use_id": tid, "is_error": error, "content": [{"type": "text", "text": json.dumps(data)}]}]}}


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def diff(self, task: str, text: str) -> None:
        (self.dir / "landed-diffs").mkdir(exist_ok=True)
        (self.dir / "landed-diffs" / f"{task}.diff").write_text(text)

    def log(self, agent: str, task: str, attempt: int, lines: list[dict], usage: dict | None = None) -> str:
        d = self.dir / "agents" / agent
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{task}.{attempt}.jsonl").write_text("".join(json.dumps(l) + "\n" for l in lines))
        if usage is not None:
            (d / f"{task}.{attempt}.usage.json").write_text(json.dumps(usage))
        return f"agents/{agent}/{task}.{attempt}.jsonl"


CLEAN = "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1,1 +1,2 @@\n+# fake conflict marker: a\n x\n"


class Markers(Base):
    def test_clean_and_dirty_diffs(self) -> None:
        self.diff("a", CLEAN)
        self.diff("b", "diff --git a/y.py b/y.py\n+++ b/y.py\n+<<<<<<< HEAD\n+left\n+=======\n+right\n+>>>>>>> abc (b)\n")
        self.diff("c", "diff --git a/README.rst b/README.rst\n+++ b/README.rst\n+Title\n+=======\n")  # a heading, not a marker
        run = {"setup": "S2", "tasks": [{"id": t, "landed": True} for t in "abc"] + [{"id": "d", "landed": False}]}
        m = conflicts.markers(run, self.dir)
        self.assertEqual((m["landed"], m["diffs"], m["missing"], m["marker_lines"]), (3, 3, [], 3))
        self.assertEqual(m["where"], ["b:y.py (3)"])

    def test_missing_diff_is_unknown(self) -> None:
        run = {"setup": "S3", "tasks": [{"id": "a", "landed": True}]}
        self.assertEqual(conflicts.markers(run, self.dir)["missing"], ["a"])
        lines = pilot_rules.conflict_lines(conflicts.compute(run, self.dir))
        self.assertEqual(lines[0][0], "UNKNOWN")


class S2Rounds(Base):
    def test_a_conflict_round_is_the_resumed_invocation_and_matches_rework(self) -> None:
        self.diff("a", CLEAN)
        t = {"id": "a", "landed": True, "status": "landed", "rejections": [{"reason": "conflict", "attempt": 0, "files": ["x.py"]}],
             "invocations": [inv(0), inv(1, {"input": 1, "output": 2, "cache_read": 3, "cache_write": 4}, cost=0.25, wall=90)]}
        run = {"setup": "S2", "tasks": [t], "rework_tokens_total": 10}
        c = conflicts.compute(run, self.dir)
        self.assertEqual((c["conflict_rejections"], c["rounds_total"], c["resolved_and_landed"]), (1, 1, 1))
        self.assertEqual(c["rework"]["tokens_total"], run["rework_tokens_total"])
        self.assertEqual((c["rework"]["cost_usd"], c["rework"]["wall_s"]), (0.25, 90.0))
        self.assertEqual(c["unresolved_at_end"], [])
        self.assertIsNone(c["lease_mode"])

    def test_a_task_that_ends_on_a_conflict_is_unresolved(self) -> None:
        t = {"id": "a", "landed": False, "status": "rejected_budget", "rejections": [{"reason": "conflict", "attempt": 0}],
             "invocations": [inv(0)]}
        c = conflicts.compute({"setup": "S2", "tasks": [t]}, self.dir)
        self.assertEqual([u["task"] for u in c["unresolved_at_end"]], ["a"])
        self.assertEqual(c["resolved_and_landed"], 0)
        self.assertEqual(pilot_rules.conflict_lines(c)[1][0], "FAIL")


class S3Rounds(Base):
    def run_with(self, lines: list[dict], usage: dict | None = None, landed: bool = True, rejections: list | None = None) -> dict:
        log = self.log("agent-1", "a", 0, lines, usage)
        self.diff("a", CLEAN)
        t = {"id": "a", "agent": "agent-1", "landed": landed, "status": "landed" if landed else "agent_failed",
             "rejections": rejections if rejections is not None else [{"reason": "rebase_conflict", "job": "J1", "files": ["x.py"]}],
             "invocations": [inv(0, log=log)]}
        return {"setup": "S3", "config": {"lease_mode": "shared"}, "tasks": [t]}

    def test_in_session_rejection_round(self) -> None:
        lines = [msg("m1", 1, ("u1", "land_submit")),
                 result(5, "u1", {"job": "J1", "state": "rejected", "reason": "rebase_conflict", "conflicts": [{"path": "x.py", "job": "J0"}]}, True),
                 msg("m2", 6, ("u2", "workspace_sync")), result(7, "u2", {"status": "conflict", "conflicts": ["x.py"]}),
                 msg("m3", 8, ("u3", "workspace_sync")), result(9, "u3", {"status": "rebased"}),
                 msg("m4", 12, ("u4", "land_submit")), result(20, "u4", {"job": "J2", "state": "landed"}),
                 msg("m5", 21)]
        final = {mid: ["claude-sonnet-5-5", {"input": 2, "output": 50, "cache_read": 1000, "cache_write_1h": 0, "cache_write_5m": 10}]
                 for mid in ("m1", "m2", "m3", "m4", "m5")}
        c = conflicts.compute(self.run_with(lines, final), self.dir)
        self.assertEqual((c["rounds_total"], c["rejection_rounds"], c["sync_rounds"], c["resolved_and_landed"]), (1, 1, 0, 1))
        r = c["rounds"][0]
        self.assertEqual((r["seen"], r["job"], r["wall_s"]), ("in_session", "J1", 7.0))
        self.assertEqual(r["calls_by_tool"], {"workspace_sync": 2, "land_submit": 1})
        self.assertEqual(r["tokens"], {"input": 6, "output": 150, "cache_read": 3000, "cache_write": 30})  # m2, m3, m4: final usage
        self.assertIn("final usage", r["token_basis"])
        self.assertGreater(r["cost_usd"], 0)
        self.assertEqual(c["lease_mode"], "shared")

    def test_sync_conflict_before_any_submission(self) -> None:
        lines = [msg("m1", 1, ("u1", "workspace_sync")), result(2, "u1", {"status": "conflict", "conflicts": ["x.py"]}),
                 msg("m2", 3, ("u2", "workspace_sync")), result(4, "u2", {"status": "rebased"}),
                 msg("m3", 5, ("u3", "land_submit")), result(9, "u3", {"job": "J4", "state": "landed"})]
        c = conflicts.compute(self.run_with(lines, rejections=[]), self.dir)
        self.assertEqual((c["conflict_rejections"], c["sync_rounds"], c["resolved_and_landed"]), (0, 1, 1))
        self.assertIn("lower bound", c["rounds"][0]["token_basis"])  # no usage.json kept: the stream's snapshot

    def test_a_refused_land_submit_does_not_close_the_round(self) -> None:
        lines = [msg("m1", 1, ("u1", "land_submit")),
                 result(5, "u1", {"job": "J1", "state": "rejected", "reason": "rebase_conflict"}, True),
                 msg("m2", 6, ("u2", "land_submit")), result(7, "u2", {"error": "a rebase is in progress in this workspace, so nothing was queued"}, True),
                 msg("m3", 8, ("u3", "workspace_sync")), result(9, "u3", {"status": "rebased"}),
                 msg("m4", 10, ("u4", "land_submit")), result(30, "u4", {"job": "J2", "state": "landed"})]
        c = conflicts.compute(self.run_with(lines), self.dir)
        self.assertEqual((c["rounds_total"], c["resolved_and_landed"]), (1, 1))
        r = c["rounds"][0]
        self.assertEqual(r["calls_by_tool"], {"land_submit": 2, "workspace_sync": 1})
        self.assertEqual(r["wall_s"], 5.0)  # to the resubmission's call, not its answer after verification
        lines[-1] = result(30, "u4", {"denied": "out_of_lease"}, True)  # refused again, never queued: still open, unresolved
        c = conflicts.compute(self.run_with(lines, landed=False), self.dir)
        self.assertEqual([u["task"] for u in c["unresolved_at_end"]], ["a"])

    def test_round_never_resubmitted_is_unresolved(self) -> None:
        lines = [msg("m1", 1, ("u1", "land_submit")),
                 result(5, "u1", {"job": "J1", "state": "rejected", "reason": "rebase_conflict"}, True), msg("m2", 6)]
        c = conflicts.compute(self.run_with(lines, landed=False), self.dir)
        self.assertEqual(len(c["unresolved_at_end"]), 1)
        self.assertEqual(c["resolved_and_landed"], 0)

    def test_round_across_a_resume(self) -> None:
        l0 = self.log("agent-1", "a", 0, [msg("m1", 1, ("u1", "land_submit")), result(5, "u1", {"job": "J1", "state": "submitted"})])
        l1 = self.log("agent-1", "a", 1, [msg("m2", 30, ("u2", "workspace_sync")), result(31, "u2", {"status": "rebased"}),
                                          msg("m3", 32, ("u3", "land_submit")), result(40, "u3", {"job": "J2", "state": "landed"})])
        self.diff("a", CLEAN)
        t = {"id": "a", "agent": "agent-1", "landed": True, "status": "landed",
             "rejections": [{"reason": "rebase_conflict", "attempt": 0, "job": "J1"}], "invocations": [inv(0, log=l0), inv(1, log=l1)]}
        c = conflicts.compute({"setup": "S3", "tasks": [t]}, self.dir)
        self.assertEqual((c["rounds_total"], c["rounds"][0]["seen"], c["resolved_and_landed"]), (1, "after_session", 1))
        self.assertEqual(c["rounds"][0]["calls_by_tool"], {"workspace_sync": 1, "land_submit": 1})


    def test_a_round_across_a_resume_counts_only_time_inside_sessions(self) -> None:
        # Rejected in session 0 at 5 s, which goes on to 8 s and ends; the resume runs 30 to 40 s and resubmits at 35 s. The round
        # is (8 - 5) + (35 - 30) = 8 s: the 22 s between sessions (the harness, any login wait) is left out, as in S2's round.
        l0 = self.log("agent-1", "a", 0, [msg("m1", 1, ("u1", "land_submit")),
                                          result(5, "u1", {"job": "J1", "state": "rejected", "reason": "rebase_conflict"}, True), msg("m2", 8)])
        l1 = self.log("agent-1", "a", 1, [msg("m3", 30, ("u2", "workspace_sync")), result(31, "u2", {"status": "rebased"}),
                                          msg("m4", 35, ("u3", "land_submit")), result(40, "u3", {"job": "J2", "state": "landed"})])
        self.diff("a", CLEAN)
        t = {"id": "a", "agent": "agent-1", "landed": True, "status": "landed",
             "rejections": [{"reason": "no_landing", "attempt": 0}], "invocations": [inv(0, log=l0), inv(1, log=l1)]}
        c = conflicts.compute({"setup": "S3", "tasks": [t]}, self.dir)
        self.assertEqual((c["rounds_total"], c["rounds"][0]["seen"]), (1, "in_session"))
        self.assertEqual(c["rounds"][0]["wall_s"], 8.0)
        self.assertEqual(c["version"], 2)


class Friendliness(unittest.TestCase):
    def test_a_conflict_rejection_names_its_cause(self) -> None:
        run = {"tasks": [{"rejections": [
            {"reason": "rebase_conflict", "files": ["x.py"], "conflicts": [{"path": "x.py", "sha": "abc", "job": "J0", "agent": "agent-2"}]},
            {"reason": "conflict", "files": ["x.py"]},
            {"reason": "verification_failed", "failed": ["t::x"]}, {"reason": "unknown"}]}]}
        self.assertEqual(friendliness._rejections(run), {"total": 4, "naming_a_test": 1, "naming_conflict_cause": 1,
                                                         "naming_files_only": 1, "naming_nothing": 1})

    def test_an_old_recorded_block_gains_the_count(self) -> None:
        block = {"version": friendliness.VERSION, "rejections": {"total": 0, "naming_a_test": 0, "naming_files_only": 0, "naming_nothing": 0}}
        got = friendliness.of({"agent_friendliness": block, "tasks": []})
        self.assertEqual(got["rejections"]["naming_conflict_cause"], 0)


class Gate(Base):
    def test_lease_modes_are_not_mixed_in_one_arm(self) -> None:
        def x(mode: str | None, d: str, setup: str) -> dict:
            run = {"setup": setup, "complete": True, "config": {"lease_mode": mode}, "workload": {"name": "w"}, "tasks": [{"id": "a"}]}
            return {"run": run, "tasks": {"a": {"id": "a"}}, "dir": self.dir / d}
        arms = {"S2": [x(None, "s2a", "S2"), x(None, "s2b", "S2")], "S3": [x("shared", "s3a", "S3"), x("exclusive", "s3b", "S3")]}
        with self.assertRaises(SystemExit) as e:
            pilot_rules.validate_pooled([("w", arms)], False)
        self.assertIn("lease modes", str(e.exception))
        arms["S3"][1]["run"]["config"]["lease_mode"] = "shared"
        pilot_rules.validate_pooled([("w", arms)], False)

    def test_old_runs_read_exclusive(self) -> None:
        run = {"setup": "S3", "config": {}}
        self.assertEqual(conflicts.lease_mode(run, self.dir), "exclusive")
        cfg = self.dir / "fleet-repo" / ".fleet"
        cfg.mkdir(parents=True)
        (cfg / "config.json").write_text(json.dumps({"lease_wait": "60s"}))
        self.assertEqual(conflicts.lease_mode(run, self.dir), "exclusive")
        (cfg / "config.json").write_text(json.dumps({"lease_mode": "shared"}))
        self.assertEqual(conflicts.lease_mode(run, self.dir), "shared")

    def test_only_stalled_login_time_leaves_the_times(self) -> None:
        # A held 100-300 and 900-950, B held 200-400, C works until 350. 100-400 always had someone working (C until 350, A again
        # from 300), so none of it leaves the times; the old rule took out the union, 350 s (gate review, finding 2). 900-950 had
        # nobody working (B ended at 800, C at 350): those 50 s are the whole adjustment.
        waits = [{"agent": "A", "start_s": 100, "end_s": 300}, {"agent": "B", "start_s": 200, "end_s": 400},
                 {"agent": "A", "start_s": 900, "end_s": 950}]
        tasks = [{"id": "a", "agent": "A", "assigned_s": 0, "ended_s": 1000}, {"id": "b", "agent": "B", "assigned_s": 0, "ended_s": 800},
                 {"id": "c", "agent": "C", "assigned_s": 0, "ended_s": 350}]
        run = {"wall": {"run_s": 1000, "token_wait_s": 350, "token_waits": waits}, "tasks": tasks}
        self.assertEqual(pilot_rules.stalled_before(run, 375), 0)
        self.assertEqual(pilot_rules.stalled_before(run, 920), 20)
        self.assertEqual(pilot_rules.task_end(run, {"ended_s": 800}), 800)
        self.assertEqual(pilot_rules.task_end(run, {"ended_s": 1000}), 950)
        self.assertEqual(pilot_rules.run_length(run), 950)
        self.assertEqual(pilot_rules.task_end({"wall": {"run_s": 5}}, {"ended_s": 4}), 4)  # a run from before: unchanged

if __name__ == "__main__":
    unittest.main()
