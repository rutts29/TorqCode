"""The agent-friendliness block and the 0.1.0 gate over a small synthetic run: no run, no model, no network."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "analysis"))

import friendliness  # noqa: E402
import pilot_rules  # noqa: E402
import report  # noqa: E402


def stamp(seconds: float) -> str:
    return f"2026-11-09T10:{int(seconds) // 60:02d}:{int(seconds) % 60:02d}.000Z"


def log_line(kind: str, t: float, **block) -> str:
    return json.dumps({"type": kind, "timestamp": stamp(t), "message": {"content": [block]}})


def use(i: str, name: str, t: float) -> str:
    return log_line("assistant", t, type="tool_use", id=i, name=f"mcp__fleet__{name}", input={})


def result(i: str, t: float, error: bool = False, text: str = "{}") -> str:
    return log_line("user", t, type="tool_result", tool_use_id=i, content=text, is_error=error)


def inv(exit_code: int = 0, attempt: int = 0) -> dict:
    return {"attempt": attempt, "exit": exit_code}


def task(tid: str, mcp: dict | None = None, invocations: list | None = None, rejections: list | None = None, landed: bool = True) -> dict:
    return {"id": tid, "landed": landed, "hidden_pass": landed, "invocations": [inv()] if invocations is None else invocations,
            "tool_counts": {"Bash": 7, **{f"mcp__fleet__{k}": v for k, v in (mcp or {}).items()}}, "rejections": rejections or [],
            "cost_computed_usd": 0.1, "tokens_total": 1000, "ended_s": 600.0}


def s3_run(extra_tasks: list | None = None) -> dict:
    tasks = [
        task("ok", {"board_intents": 1, "lease_acquire": 1, "land_submit": 1, "land_wait": 1}),
        task("waited-out", {"board_intents": 1, "lease_acquire": 3}, [inv(124)], landed=False),
        task("slow-but-not-waiting", {"lease_acquire": 1, "land_submit": 1}, [inv(124)], landed=False),
        task("rejected", {"lease_acquire": 1, "land_submit": 3, "land_wait": 3},
             rejections=[{"reason": "verification_failed", "failed": ["tests/t.py::test_x"], "files": []},
                         {"reason": "rebase_conflict", "failed": [], "files": ["a.py"]},
                         {"reason": "verifier_error", "failed": [], "files": []}]),
        task("never-started", invocations=[], landed=False),
        *(extra_tasks or []),
    ]
    return {
        "setup": "S3", "complete": True, "aborted": None, "tasks": tasks, "tasks_landed": 2, "tasks_hidden_pass": 2,
        "merge_conflicts": 1, "broken_trunk_events": 0, "regressions_count": 0, "cpu": {"landing_suite_runs": 4},
        "extras": {"fleet": {
            "lease_waits": {"agent-1": {"waits": 2, "total_s": 700.5, "longest_s": 600.0, "by_reason": {"timeout": 1}},
                            "agent-2": {"waits": 1, "total_s": 50.0, "longest_s": 50.0, "by_reason": {"granted": 1}}},
            "lease_wait_total_s": 750.5, "events_by_type": {"wait_started": 4, "wait_ended": 3},
            "verification_attempts": 3,
            "landings": [{"state": "landed"}, {"state": "landed"}, {"state": "rejected"}],
        }},
    }


def write_run_dir(d: Path) -> None:
    (d / "agents" / "agent-1").mkdir(parents=True)
    # killed while blocked in a lease call that had been waiting 400 s: the session's last call never returned a good result
    (d / "agents/agent-1/waited-out.0.jsonl").write_text("\n".join([
        use("a", "board_intents", 1), result("a", 2),
        use("b", "lease_acquire", 3), result("b", 403, text='{"denied":"timeout"}'),
        use("c", "lease_acquire", 404), result("c", 800, error=True, text="Connection closed")]) + "\nnot json\n")
    # a timed-out session whose lease calls answered at once: it did not wait for a lease
    (d / "agents/agent-1/slow-but-not-waiting.0.jsonl").write_text("\n".join([
        use("a", "lease_acquire", 1), result("a", 1), use("b", "land_submit", 90), result("b", 91)]) + "\n")
    # a session that finished: two lease calls (one a lease_wait) and two landing calls, one of them 150 s of verification
    (d / "agents/agent-1/ok.0.jsonl").write_text("\n".join([
        use("a", "lease_acquire", 10), result("a", 12), use("b", "lease_wait", 20), result("b", 23),
        use("c", "land_submit", 30), result("c", 180), use("d", "land_wait", 181), result("d", 185)]) + "\n")
    (d / "fleet-repo/.fleet/verify").mkdir(parents=True)
    (d / "fleet-repo/.fleet/config.json").write_text(json.dumps({"lease_wait": "10m0s"}))
    slots = [{"job": "J1", "attempt": 1, "containers": 2}, {"job": "J2", "attempt": 1, "containers": 1}, {"job": "J3", "attempt": 1, "containers": 2}]
    (d / "fleet-repo/.fleet/verify/slots.jsonl").write_text("\n".join(json.dumps(s) for s in slots) + "\n")
    (d / "fleet-repo/.fleet/verify/J1-1.json").write_text(json.dumps({"timings": {"tree_a_seconds": 50, "total_seconds": 80}}))


class Block(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        write_run_dir(self.dir)
        self.b = friendliness.compute(s3_run(), self.dir)

    def tearDown(self):
        self.tmp.cleanup()

    def test_blocked_lease_calls_are_the_durations_the_agents_calls_took_in_the_session_logs(self):
        b = self.b["blocked_lease_calls"]
        # waited-out: 400 s and 396 s (the last cut off by the kill, which left an error result); ok: 2 s and a 3 s lease_wait;
        # a call answered at once (slow-but-not-waiting) is not blocked
        self.assertEqual((b["longest_s"], b["total_s"], b["calls"]), (400.0, 801.0, 4))
        self.assertTrue(b["from_stream"])
        self.assertEqual(b["configured_wait_s"], 600.0)

    def test_landing_calls_are_reported_apart_from_lease_calls(self):
        d = self.b["blocked_landing_calls"]
        self.assertEqual((d["longest_s"], d["total_s"], d["calls"]), (150.0, 155.0, 3))  # 150 + 4 + the 1 s land_submit of the timed-out session

    def test_the_ticket_queue_is_fleets_own_wait_record_and_is_not_the_lease_call(self):
        q = self.b["ticket_queue"]
        self.assertEqual((q["longest_s"], q["total_s"], q["tickets"], q["unfinished"]), (600.0, 750.5, 3, 1))
        self.assertIn("informational", q["source"])

    def test_a_ticket_queued_for_minutes_behind_capped_calls_does_not_read_as_a_long_lease_call(self):
        # the first 0.0.2 run: agent-2's ticket lived 355 s while each of its lease calls was capped at 60 s
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "agents/agent-2").mkdir(parents=True)
            (d / "agents/agent-2/t.0.jsonl").write_text("\n".join(
                [x for i in range(6) for x in (use(f"w{i}", "lease_wait", 60 * i), result(f"w{i}", 60 * i + 59))]) + "\n")
            run = s3_run()
            run["extras"]["fleet"]["lease_waits"] = {"agent-2": {"waits": 1, "total_s": 355.56, "longest_s": 355.56, "by_reason": {"granted": 1}}}
            run["extras"]["fleet"]["lease_wait_total_s"] = 355.56
            b = friendliness.compute(run, d)
        self.assertEqual(b["blocked_lease_calls"]["longest_s"], 59.0)
        self.assertEqual(b["ticket_queue"]["longest_s"], 355.56)
        self.assertEqual({what: s for s, what, _ in pilot_rules.gate_lines(b, 60.0)}["no blocked lease_wait call longer than the configured ticket_wait"], "PASS")  # no ticket_wait in that run: lease_wait's 60 s

    def test_a_run_without_session_logs_falls_back_to_the_ticket_queue_and_says_so(self):
        b = friendliness.compute(s3_run(), None)
        self.assertFalse(b["blocked_lease_calls"]["from_stream"])
        self.assertEqual(b["blocked_lease_calls"]["longest_s"], 600.0)
        self.assertIsNone(b["blocked_landing_calls"]["total_s"])
        self.assertIn("no session logs", b["blocked_lease_calls"]["source"])

    def test_a_session_killed_while_waiting_is_counted_and_one_that_never_waited_is_not(self):
        t = self.b["lease_wait_timeouts"]
        self.assertEqual((t["sessions_timed_out"], t["after_lease_wait"], t["blocked_at_timeout"]), (2, 1, 1))
        self.assertEqual(t["tasks"], ["waited-out"])

    def test_rejections_split_into_a_test_named_files_only_and_nothing(self):
        r = self.b["rejections"]
        self.assertEqual((r["total"], r["naming_a_test"], r["naming_files_only"], r["naming_nothing"]), (3, 1, 1, 1))

    def test_full_suite_runs_per_landing_count_the_containers_the_verifier_started(self):
        v = self.b["verifications"]
        self.assertEqual((v["attempts"], v["landings"], v["full_suite_runs"], v["baseline_runs"]), (3, 2, 5, 2))
        self.assertEqual((v["attempts_per_landing"], v["full_suite_runs_per_landing"], v["full_suite_runs_per_attempt"]), (1.5, 2.5, 1.667))

    def test_an_inline_baseline_in_the_timings_is_one_more_full_suite(self):
        (self.dir / "fleet-repo/.fleet/verify/slots.jsonl").write_text(json.dumps({"job": "J1", "attempt": 1, "containers": 1}) + "\n")
        (self.dir / "fleet-repo/.fleet/verify/J1-1.json").write_text(json.dumps({"timings": {"baseline_seconds": 40, "tree_a_seconds": 50}}))
        v = friendliness.compute(s3_run(), self.dir)["verifications"]
        self.assertEqual((v["full_suite_runs"], v["baseline_runs"]), (2, 1))

    def test_without_the_verifier_records_suite_runs_read_none_not_zero(self):
        for p in (self.dir / "fleet-repo/.fleet/verify").iterdir():
            p.unlink()
        v = friendliness.compute(s3_run(), self.dir)["verifications"]
        self.assertIsNone(v["full_suite_runs"])
        self.assertIsNone(v["full_suite_runs_per_landing"])
        self.assertEqual(v["attempts_per_landing"], 1.5)

    def test_protocol_turns_are_mcp_calls_per_task_over_tasks_that_started(self):
        p = self.b["protocol_turns"]
        self.assertEqual(p["tasks_started"], 4)  # the task that never started a session is not in the denominator
        self.assertEqual(p["calls_total"], 4 + 4 + 2 + 7)
        self.assertEqual(p["per_task_max"], 7)
        self.assertEqual(p["by_tool"]["land_submit"], 5)
        self.assertEqual(p["per_task_mean"], 4.25)

    def test_conflicts_and_the_guarantee_counts_are_the_runs_own(self):
        self.assertEqual((self.b["conflicts"], self.b["broken_trunk_events"], self.b["regressions"]), (1, 0, 0))

    def test_without_a_run_directory_what_needs_a_file_reads_none(self):
        b = friendliness.compute(s3_run(), None)
        self.assertIsNone(b["lease_wait_timeouts"]["after_lease_wait"])
        self.assertIsNone(b["blocked_lease_calls"]["configured_wait_s"])
        self.assertIsNone(b["verifications"]["full_suite_runs"])
        self.assertEqual(b["rejections"]["naming_nothing"], 1)  # from the run's own rows

    def test_a_setup_without_fleet_reads_zero_and_not_applicable_not_an_error(self):
        run = {"setup": "S2", "tasks": [task("a", rejections=[{"reason": "conflict", "failed": [], "files": ["x.py"]}]), task("b")],
               "tasks_landed": 2, "merge_conflicts": 1, "broken_trunk_events": 0, "regressions_count": 0, "cpu": {"landing_suite_runs": 3}, "extras": {}}
        b = friendliness.compute(run, self.dir)
        self.assertFalse(b["fleet"])
        self.assertEqual((b["blocked_lease_calls"]["longest_s"], b["blocked_lease_calls"]["total_s"]), (0.0, 0.0))
        self.assertEqual(b["lease_wait_timeouts"]["after_lease_wait"], 0)
        self.assertEqual(b["protocol_turns"]["per_task_mean"], 0.0)
        self.assertEqual((b["verifications"]["attempts"], b["verifications"]["full_suite_runs_per_landing"]), (3, 1.5))
        self.assertEqual(b["rejections"]["naming_files_only"], 1)

    def test_the_block_is_json_and_the_summary_and_table_render_it(self):
        json.dumps(self.b)
        self.assertIn("naming nothing 1", "\n".join(friendliness.summary_lines(self.b)))
        self.assertIn("longest lease call s", friendliness.table([("x/S3", self.b)]))
        self.assertIn("blocked in landing calls", "\n".join(friendliness.summary_lines(self.b)))
        self.assertIn("ticket queue, informational", "\n".join(friendliness.summary_lines(self.b)))

    def test_a_run_that_recorded_this_version_of_the_block_is_not_recomputed(self):
        run = s3_run()
        run["agent_friendliness"] = {"version": friendliness.VERSION, "k": 1}
        self.assertEqual(friendliness.of(run, self.dir), {"version": friendliness.VERSION, "k": 1})

    def test_a_block_recorded_by_the_first_version_is_recomputed_from_the_directory(self):
        run = s3_run()
        run["agent_friendliness"] = {"blocked_lease_calls": {"longest_s": 355.56}}  # version 1: the ticket's life taken for the call
        b = friendliness.of(run, self.dir)
        self.assertEqual(b["version"], friendliness.VERSION)
        self.assertEqual(b["blocked_lease_calls"]["longest_s"], 400.0)
        self.assertEqual(run["agent_friendliness"], {"blocked_lease_calls": {"longest_s": 355.56}})  # the run itself is untouched

    def test_duration_strings_are_goes(self):
        self.assertEqual(friendliness.parse_duration("10m0s"), 600.0)
        self.assertEqual(friendliness.parse_duration("1h2m3.5s"), 3723.5)
        self.assertEqual(friendliness.parse_duration("750ms"), 0.75)
        self.assertIsNone(friendliness.parse_duration(None))


class CallStart(unittest.TestCase):
    def test_a_fleet_call_issued_beside_a_slow_shell_command_is_timed_from_when_it_starts(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "t.0.jsonl"
            # one step issues a shell command and lease_wait; the shell command runs first for 120 s, the wait then takes 497 s
            log.write_text("\n".join([
                log_line("assistant", 0, type="tool_use", id="sh", name="Bash", input={}), use("w", "lease_wait", 0),
                log_line("user", 120, type="tool_result", tool_use_id="sh", content="", is_error=False), result("w", 617),
                use("x", "lease_acquire", 700), result("x", 760)]) + "\n")  # a call alone is timed as before
            got = [(c["name"], c["t1"] - c["t0"]) for c in friendliness.session_calls(log)]
            self.assertEqual(got, [("lease_wait", 497.0), ("lease_acquire", 60.0)])


class Gate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        write_run_dir(self.dir)

    def tearDown(self):
        self.tmp.cleanup()

    def status(self, b: dict, wait_s: float | None = None) -> dict:
        return {what: s for s, what, _ in pilot_rules.gate_lines(b, wait_s)}

    def test_the_synthetic_run_fails_what_it_should_and_passes_what_it_should(self):
        got = self.status(friendliness.compute(s3_run(), self.dir))
        self.assertEqual(got["no blocked lease_acquire or lease_extend call longer than the configured lease_wait"], "PASS")  # 400.0 against a 600 s wait
        self.assertEqual(got["no blocked lease_wait call longer than the configured ticket_wait"], "PASS")  # 3.0 against 600 s: no ticket_wait in the config, so lease_wait's
        self.assertEqual(got["zero sessions timed out after a lease wait"], "FAIL")
        self.assertEqual(got["zero rejections naming nothing"], "FAIL")
        self.assertEqual(got["full-suite runs per verification attempt <= 1.1"], "FAIL")
        self.assertEqual(got["protocol turns per task <= 4"], "FAIL")  # 4.25 MCP calls per task
        self.assertEqual(got["zero conflicts"], "FAIL")
        self.assertEqual(got["zero broken-trunk events"], "PASS")

    def test_a_call_past_the_configured_wait_fails_and_the_wait_can_be_given(self):
        b = friendliness.compute(s3_run(), self.dir)
        b["blocked_lease_calls"]["acquire_extend"]["longest_s"] = 900.0
        self.assertEqual(self.status(b)["no blocked lease_acquire or lease_extend call longer than the configured lease_wait"], "FAIL")
        self.assertEqual(self.status(b, 900.0)["no blocked lease_acquire or lease_extend call longer than the configured lease_wait"], "PASS")
        b = friendliness.compute(s3_run(), self.dir)
        b["blocked_lease_calls"] = {k: v for k, v in b["blocked_lease_calls"].items() if k not in ("acquire_extend", "ticket_wait")}
        b["blocked_lease_calls"]["longest_s"] = 900.0  # a block recorded before the split: one line, one cap
        self.assertEqual(self.status(b)["no blocked lease call longer than the configured wait"], "FAIL")
        self.assertEqual(self.status(b, 900.0)["no blocked lease call longer than the configured wait"], "PASS")

    def test_lease_wait_calls_are_held_to_ticket_wait_and_acquire_calls_to_lease_wait(self):
        # a run with the long ticket wait: lease_acquire capped at 60 s, one lease_wait call blocks up to 600 s
        (self.dir / "fleet-repo/.fleet/config.json").write_text(json.dumps({"lease_wait": "1m0s", "ticket_wait": "10m0s"}))
        (self.dir / "agents/agent-1/ticket.0.jsonl").write_text("\n".join([
            use("a", "lease_acquire", 1), result("a", 61), use("b", "lease_wait", 62), result("b", 650)]) + "\n")
        for f in ("waited-out", "slow-but-not-waiting", "ok"):
            (self.dir / f"agents/agent-1/{f}.0.jsonl").unlink()
        b = friendliness.compute(s3_run(), self.dir)
        bl = b["blocked_lease_calls"]
        self.assertEqual((bl["acquire_extend"]["longest_s"], bl["acquire_extend"]["configured_wait_s"]), (60.0, 60.0))
        self.assertEqual((bl["ticket_wait"]["longest_s"], bl["ticket_wait"]["configured_wait_s"], bl["ticket_wait"]["calls"]), (588.0, 600.0, 1))
        got = self.status(b)
        self.assertEqual((got["no blocked lease_acquire or lease_extend call longer than the configured lease_wait"], got["no blocked lease_wait call longer than the configured ticket_wait"]), ("PASS", "PASS"))
        self.assertNotIn("no blocked lease call longer than the configured wait", got)
        bl["ticket_wait"]["longest_s"], bl["acquire_extend"]["longest_s"] = 700.0, 75.0
        got = self.status(b)
        self.assertEqual((got["no blocked lease_acquire or lease_extend call longer than the configured lease_wait"], got["no blocked lease_wait call longer than the configured ticket_wait"]), ("FAIL", "FAIL"))

    def test_a_count_that_was_not_recorded_is_unknown_not_a_pass(self):
        b = friendliness.compute(s3_run(), None)
        got = self.status(b)
        self.assertEqual(got["zero sessions timed out after a lease wait"], "UNKNOWN")
        self.assertEqual(got["full-suite runs per verification attempt <= 1.1"], "UNKNOWN")
        self.assertEqual(got["no blocked lease call longer than the configured wait"], "UNKNOWN")  # no logs: no split

    def test_a_clean_run_passes_every_friendliness_line(self):
        run = s3_run()
        run["tasks"] = [task("a", {"lease_acquire": 1, "workspace_sync": 1, "land_submit": 1}), task("b", {"lease_acquire": 1})]
        run["extras"]["fleet"].update(lease_waits={}, lease_wait_total_s=0.0, events_by_type={}, verification_attempts=2,
                                      landings=[{"state": "landed"}, {"state": "landed"}])
        run["merge_conflicts"] = 0
        (self.dir / "fleet-repo/.fleet/verify/slots.jsonl").write_text("\n".join(
            json.dumps({"job": f"J{i}", "attempt": 1, "containers": 1}) for i in (1, 2)) + "\n")
        got = self.status(friendliness.compute(run, self.dir))
        self.assertEqual(set(got.values()), {"PASS"})


def pilot_dir(root: Path, name: str, setup: str, cost: float, passed: int, wall: float, complete: bool = True) -> Path:
    d = root / name
    d.mkdir(parents=True)
    run = s3_run() if setup == "S3" else {"setup": setup, "tasks": [], "tasks_landed": 2, "extras": {}, "cpu": {"landing_suite_runs": 2}}
    tasks = [{**task("t1"), "ended_s": wall, "cost_computed_usd": cost / 2}, {**task("t2"), "ended_s": wall / 2, "cost_computed_usd": cost / 2}]
    run.update(tasks=tasks, complete=complete, aborted=None if complete else "x", cost_computed_usd=cost, tasks_hidden_pass=passed,
               wall={"run_s": wall + 100}, merge_conflicts=0, broken_trunk_events=0, regressions_count=0)
    for t in tasks:
        t["hidden_pass"], t["landed"] = True, True
        t["tokens_total"] = int(t["cost_computed_usd"] * 1000)
    (d / "run.json").write_text(json.dumps(run))
    return d


class Rerun(unittest.TestCase):
    def run_rules(self, *argv: str) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            pilot_rules.main(list(argv))
        return out.getvalue()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for s, cost, passed, wall in (("S0", 1.0, 2, 600), ("S2", 1.0, 2, 900), ("S4", 1.0, 2, 900), ("S3", 3.0, 1, 3000)):
            pilot_dir(self.root, s, s, cost, passed, wall)
        pilot_dir(self.root, "S3-rerun", "S3", 0.8, 2, 700)
        self.spec = f"w={self.root}:S0,S2,S4,S3"

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_pilots_own_s3_is_labelled_as_such_and_the_gate_is_printed(self):
        out = self.run_rules(self.spec)
        self.assertIn("0.1.0 gate (S3 as measured in the pilot)", out)
        self.assertNotIn("POST-PILOT", out)
        self.assertIn("FAIL    S3 no worse than S2 on cost per landed passing change", out)

    def test_the_s3_override_replaces_the_pilots_s3_and_says_so(self):
        out = self.run_rules(self.spec, f"--s3=w={self.root / 'S3-rerun'}")
        self.assertIn("POST-PILOT S3 RERUN AGAINST PILOT S0/S2/S4 (AMENDMENT)", out)
        self.assertIn("0.1.0 gate (post-pilot S3 rerun against pilot S0/S2/S4 (amendment))", out)
        self.assertIn(f"S3 run {self.root / 'S3-rerun'}", out)
        self.assertIn("PASS    S3 no worse than S2 on cost per landed passing change: S3 $0.400 against S2 $0.500", out)
        self.assertIn("INFO    S3 against S2 on wall-clock to the last landing (recorded, not judged: A9): S3 11.7 min against S2 15.0 min", out)

    def test_the_override_may_replace_the_fourth_dir_and_a_bare_dir_means_the_one_workload(self):
        out = self.run_rules(f"w={self.root}:S0,S2,S4", f"--s3={self.root / 'S3-rerun'}")
        self.assertIn("S3 replaced for ['w']", out)

    def test_an_override_for_a_workload_not_given_is_refused(self):
        with self.assertRaises(SystemExit):
            self.run_rules(self.spec, f"--s3=other={self.root / 'S3-rerun'}")

    def test_an_incomplete_rerun_is_flagged_and_fails(self):
        pilot_dir(self.root, "S3-aborted", "S3", 0.8, 2, 700, complete=False)
        out = self.run_rules(self.spec, f"--s3=w={self.root / 'S3-aborted'}")
        self.assertIn("INCOMPLETE RUN", out)
        self.assertIn("FAIL    S3 run is complete", out)

    def test_a_rerun_with_other_tasks_than_the_pilots_cannot_be_paired(self):
        d = self.root / "S3-rerun"
        run = json.loads((d / "run.json").read_text())
        run["tasks"][0]["id"] = "different"
        (d / "run.json").write_text(json.dumps(run))
        with self.assertRaises(SystemExit):
            self.run_rules(self.spec, f"--s3=w={d}")


class Wired(unittest.TestCase):
    def test_the_comparison_table_shows_the_block_for_a_run_that_predates_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            d = pilot_dir(root, "S3", "S3", 1.0, 2, 600)
            run = json.loads((d / "run.json").read_text())
            self.assertNotIn("agent_friendliness", run)
            self.assertIn("longest lease call s", report.friendliness.table([("w/S3", report.friendliness.of(run, d))]))
            self.assertNotIn("agent_friendliness", json.loads((d / "run.json").read_text()))  # reading it never rewrites the run


if __name__ == "__main__":
    unittest.main()
