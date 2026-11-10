"""The fake agent waits on a queued lease like a patient agent, and a slow scoring suite cuts the run instead of crashing it.
No model, no docker, no fleetd: the fleet tools and the sandbox are stand-ins."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "analysis"))

import fake_agent  # noqa: E402
import friendliness  # noqa: E402
import pilot_rules  # noqa: E402
import report  # noqa: E402
import sandbox as sandbox_mod  # noqa: E402
import scoring  # noqa: E402
from sandbox import SuiteResult  # noqa: E402


class FakeStreamTimes(unittest.TestCase):
    def test_a_fake_fleet_call_is_timed_from_its_stream_as_a_real_one(self):
        import contextlib, io, time
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            use = fake_agent.tool("s", "mcp__fleet__lease_wait", ticket=7)
            time.sleep(1.2)
            fake_agent.emit(type="user", session_id="s", message={"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": use, "is_error": True, "content": [{"type": "text", "text": "queued"}]}]})
        log = Path(tempfile.mkdtemp()) / "t.0.jsonl"
        log.write_text(out.getvalue())
        (call,) = friendliness.session_calls(log)
        self.assertEqual(call["name"], "lease_wait")
        self.assertGreaterEqual(call["t1"] - call["t0"], 1.1)


class Tools:
    """Answers each call with the next scripted (structured content, is_error) and records the calls."""

    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def call(self, name, **args):
        self.calls.append((name, args))
        want, reply = self.replies.pop(0)
        assert want == name, f"expected a {want} call, got {name}"
        return reply


QUEUED = {"denied": "queued", "paths": ["libs/agno/agno/agent/agent.py"], "ticket": 7, "position": 1}
GRANT = {"lease_id": "L12", "paths": ["libs/agno/agno/agent/agent.py"], "behind_trunk": True}


def acquire(replies):
    tools = Tools(replies)
    return fake_agent.acquire_lease(tools, "t: fake work", ["libs/agno/agno/agent/agent.py"], []), tools


class FakeLeaseWait(unittest.TestCase):
    def test_a_free_path_is_one_call(self):
        got, tools = acquire([("lease_acquire", (GRANT, False))])
        self.assertEqual(got["lease_id"], "L12")
        self.assertEqual([c[0] for c in tools.calls], ["lease_acquire"])

    def test_queued_waits_on_the_ticket_until_granted_and_every_call_is_made(self):
        got, tools = acquire([("lease_acquire", (QUEUED, True)), ("lease_wait", (QUEUED, True)),
                              ("lease_wait", (QUEUED, True)), ("lease_wait", (GRANT, False))])
        self.assertEqual(got, GRANT)  # behind_trunk comes back, so the caller syncs
        self.assertEqual([c[0] for c in tools.calls], ["lease_acquire", "lease_wait", "lease_wait", "lease_wait"])
        self.assertTrue(all(args == {"ticket": 7} for name, args in tools.calls if name == "lease_wait"))

    def test_a_ticket_that_ended_without_a_grant_is_asked_for_again(self):
        got, tools = acquire([("lease_acquire", (QUEUED, True)), ("lease_wait", ({"denied": "expired", "paths": []}, True)),
                              ("lease_acquire", (GRANT, False))])
        self.assertEqual(got["lease_id"], "L12")
        self.assertEqual([c[0] for c in tools.calls], ["lease_acquire", "lease_wait", "lease_acquire"])

    def test_a_denial_that_is_not_a_queue_fails_with_what_fleet_said(self):
        for reply in ({"denied": "too_many_patterns", "paths": []}, {"denied": "not_active", "paths": []},
                      {"denied": "conflict", "paths": ["a.py"]}, {"denied": "deadlock", "paths": []}):
            with self.subTest(reply=reply["denied"]), self.assertRaisesRegex(RuntimeError, reply["denied"]):
                acquire([("lease_acquire", (reply, True))])

    def test_an_unknown_ticket_fails(self):
        with self.assertRaisesRegex(RuntimeError, "ticket 7"):
            acquire([("lease_acquire", (QUEUED, True)), ("lease_wait", ({"text": "ticket 7 is not one of yours"}, True))])

    def test_queued_with_no_ticket_fails(self):
        with self.assertRaisesRegex(RuntimeError, "no ticket"):
            acquire([("lease_acquire", ({"denied": "queued", "paths": []}, True))])


def result(label, exit, outcomes=None, timeout_s=100):
    return SuiteResult(label=label, exit=exit, wall_s=1, cpu_s=1, slot_wait_s=0, outcomes=outcomes or {}, log_tail="",
                       started_at=0, ended_at=1, timeout_s=timeout_s)


class FakeSandbox:
    """run_suite answers from `exits` by label prefix; each call is recorded with its timeout."""

    suite_timeout_s = 100

    def __init__(self, plan):
        self.plan, self.calls = plan, []
        self.workload = SimpleNamespace(hidden_target=lambda t: "x", task_dir=lambda i: Path("/nonexistent"), extra_targets=lambda ts: [])

    def run_suite(self, tree, label, *nodes, extra_targets=(), timeout_s=None):
        timeout_s = timeout_s or self.suite_timeout_s
        self.calls.append((label, timeout_s))
        exits = self.plan.get(label, [0])
        code = exits.pop(0) if len(exits) > 1 else exits[0]
        return result(label, code, {"tests/test_a.py::test_a": ("passed", "")} if code == 0 else {}, timeout_s)


class ScoringTimeouts(unittest.TestCase):
    def test_a_suite_that_times_out_once_is_run_again_at_twice_the_timeout(self):
        sb = FakeSandbox({"score-base": [124], "score-base-slow": [0]})
        res = scoring.confirmed_suite(sb, Path("."), "score-base", [])
        self.assertTrue(res.passed)
        self.assertEqual(sb.calls, [("score-base", 100), ("score-base-slow", 200)])

    def test_a_suite_that_times_out_twice_cuts_scoring(self):
        sb = FakeSandbox({"score-base": [124], "score-base-slow": [137]})
        with self.assertRaises(scoring.ScoringIncomplete) as cm:
            scoring.confirmed_suite(sb, Path("."), "score-base", [])
        self.assertEqual(cm.exception.record()["timeouts_s"], [100, 200])
        self.assertEqual(cm.exception.record()["suite"], "score-base")

    def test_a_red_suite_is_not_a_timeout(self):
        sb = FakeSandbox({"score-base": [2]})
        self.assertEqual(scoring.confirmed_suite(sb, Path("."), "score-base", []).exit, 2)
        self.assertEqual(len(sb.calls), 1)

    def score(self, plan, commits):
        sb = FakeSandbox(plan)
        setup = SimpleNamespace(trunk=Path("."), base_sha="b" * 40, trunk_commits=commits)
        stub = SimpleNamespace(stdout="", returncode=0, stderr="")
        saved = scoring.git, scoring._reset
        scoring.git, scoring._reset = (lambda *a, **k: stub), (lambda *a: None)
        try:
            return scoring.score(Path(tempfile.mkdtemp()), setup, sb, [{"id": "t1"}, {"id": "t2"}], {}, "f" * 40)
        finally:
            scoring.git, scoring._reset = saved

    def test_scoring_returns_what_it_has_and_says_which_suite_was_cut(self):
        commits = [{"sha": "1" * 40, "task": "t1", "order": 1}, {"sha": "2" * 40, "task": "t2", "order": 2}]
        out = self.score({"score-commit-02": [124], "score-commit-02-slow": [124]}, commits)
        self.assertEqual(out["scoring_incomplete"]["suite"], "score-commit-02")
        self.assertEqual(len(out["trunk_commits"]), 1)  # the first commit was scored
        self.assertEqual(out["trunk_commits_unscored"], 1)
        self.assertEqual({t: v["hidden_pass"] for t, v in out["per_task"].items()}, {"t1": False, "t2": False})
        self.assertIsNone(out["regressions_count"])

    def test_a_base_suite_cut_is_partial_not_a_crash(self):
        out = self.score({"score-base": [124], "score-base-slow": [124]}, [])
        self.assertEqual(out["scoring_incomplete"]["suite"], "score-base")
        self.assertIsNone(out["base_suite"])


class SuiteContainerTimeout(unittest.TestCase):
    def test_a_container_that_outlives_its_timeout_is_removed_and_reads_124(self):
        calls = []

        def docker(*args, **kw):
            calls.append((args[0], kw.get("timeout")))
            if args[0] == "run":
                raise subprocess.TimeoutExpired(["docker", *args], kw["timeout"])
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        tmp = Path(tempfile.mkdtemp())
        sb = object.__new__(sandbox_mod.Sandbox)
        sb.run_dir, sb.run_id, sb.fake = tmp, "t", True
        sb.workload = SimpleNamespace(prepare_suite_tree=lambda tree, scratch: tree, suite_script=lambda t, n, e: f"timeout {t} pytest",
                                      suite_env=lambda label: {}, suite_mounts=lambda tree: [], suite_cwd=lambda: "/w", image="img")
        saved = sandbox_mod.docker
        sandbox_mod.docker = docker
        try:
            code = sb._suite_container(tmp, tmp, 3, "score-base", (), (), 50)
        finally:
            sandbox_mod.docker = saved
        self.assertEqual(code, 124)
        self.assertEqual(calls[0], ("run", 110))
        self.assertEqual(calls[1][0], "rm")
        self.assertTrue(result("x", 124).timed_out and result("x", 137).timed_out and not result("x", 1).timed_out)


class CutRunsAreNotUsed(unittest.TestCase):
    CUT = {"suite": "score-base", "reason": "timeout", "timeouts_s": [475, 950], "exits": [124, 124], "detail": "timed out"}

    def test_pilot_rules_refuses_to_pool_it(self):
        run = {"setup": "S3", "complete": False, "aborted": None, "scoring_incomplete": self.CUT}
        works = [("agno", {"S3": [{"run": run, "dir": Path("/x/s3"), "tasks": {}}]})]
        with self.assertRaisesRegex(SystemExit, "incomplete scoring"):
            pilot_rules.validate_pooled(works, allow_unbalanced=True)

    def test_report_refuses_to_compare_it(self):
        d = Path(tempfile.mkdtemp())
        (d / "run.json").write_text(json.dumps({"scoring_incomplete": self.CUT}))
        with self.assertRaisesRegex(SystemExit, "scoring incomplete"):
            report.compare([d])


if __name__ == "__main__":
    unittest.main()
