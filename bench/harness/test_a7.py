"""Protocol amendment A7 in the harness: the exact test and ratio rule (1), the dirty-tree refusal and binary hashes (2),
killed-session tokens from the transcript (5) and the development-rerun label (6). Synthetic data only."""
from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "analysis"))

import driver  # noqa: E402
import pilot_rules  # noqa: E402
import report  # noqa: E402
import stream  # noqa: E402


# ---- 1. pilot_rules -------------------------------------------------------------------------------------------------

def trow(tid: str, cost: float, passed: bool, ended: float | None = 600.0, landed: bool = True, status: str = "landed") -> dict:
    return {"id": tid, "cost_computed_usd": cost, "hidden_pass": passed, "landed": landed, "ended_s": ended, "status": status, "tokens_total": int(cost * 1000), "rejections": [], "invocations": [{"exit": 0}]}


def write_run(root: Path, name: str, setup: str, rows: list[dict], wall: float = 9000.0) -> None:
    d = root / name
    d.mkdir(parents=True)
    run = {"setup": setup, "complete": True, "aborted": None, "tasks": rows, "tasks_landed": sum(r["landed"] for r in rows),
           "tasks_hidden_pass": sum(bool(r["hidden_pass"]) for r in rows), "cost_computed_usd": sum(r["cost_computed_usd"] for r in rows),
           "wall": {"run_s": wall}, "merge_conflicts": 0, "broken_trunk_events": 0, "regressions_count": 0, "extras": {}, "cpu": {"landing_suite_runs": 1}}
    (d / "run.json").write_text(json.dumps(run))


def rules(*argv: str) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        pilot_rules.main(list(argv))
    return out.getvalue()


class Rules(unittest.TestCase):
    def test_mcnemar_exact_matches_the_review_ds_numbers(self):
        one, two = pilot_rules.mcnemar_exact(5, 0)
        self.assertAlmostEqual(one, 0.03125)
        self.assertAlmostEqual(two, 0.0625)
        one, two = pilot_rules.mcnemar_exact(4, 0)
        self.assertAlmostEqual((one, two), (0.0625, 0.125), places=6)
        one, two = pilot_rules.mcnemar_exact(3, 1)  # S2 against S3 in D's table: two-sided 0.625
        self.assertAlmostEqual(two, 0.625)
        self.assertAlmostEqual(one, 0.3125)

    def test_the_one_sided_p_has_a_direction(self):
        one, two = pilot_rules.mcnemar_exact(0, 5)  # S3 better than S0: the one-sided p that S0 is better is large
        self.assertEqual(one, 1.0)
        self.assertAlmostEqual(two, 0.0625)
        self.assertEqual(pilot_rules.mcnemar_exact(0, 0), (1.0, 1.0))

    def test_ratio_difference_of_a_constant_gap_is_that_gap(self):
        pairs = [((0.30, 1.0), (0.20, 1.0))] * 6
        point, lo, hi = pilot_rules.ratio_difference(pairs, n=300)
        for got in (point, lo, hi):
            self.assertAlmostEqual(got, 0.10, places=9)

    def test_the_ratio_charges_a_task_that_never_passed_to_the_tasks_that_did(self):
        # S3 spends $1.00 on a task that fails: cost per passing change is $2.00 / 1 pass, not the mean of per-task costs
        self.assertEqual(pilot_rules.pooled_ratio([(1.0, 0.0), (1.0, 1.0)]), 2.0)
        self.assertEqual(pilot_rules.pooled_ratio([(1.0, 0.0)]), 1.0)  # no passes: the run-level convention (max 1)

    def test_settled_is_the_last_end_of_any_task_landed_or_not(self):
        S = {"S3": {"run": {"wall": {"run_s": 99}}, "tasks": {
            "a": trow("a", 1, True, ended=600), "b": trow("b", 1, False, ended=3000, landed=False, status="rejected_budget"),
            "c": trow("c", 1, False, ended=None, landed=False, status="not_started"),
            "d": trow("d", 1, False, ended=9000, landed=False, status="token_refused")}}}
        self.assertEqual(pilot_rules.settled_s(S, "S3"), 3000)  # an instrument failure is not a result; neither is a task that never ran
        self.assertEqual(pilot_rules.wall_s(S, "S3"), 600)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        r = Path(self.tmp.name)
        names = ["t1", "t2", "t3", "t4", "t5", "t6"]
        write_run(r, "S0", "S0", [trow(n, 0.20, True, ended=100 * (i + 1)) for i, n in enumerate(names)])
        write_run(r, "S2", "S2", [trow(n, 0.20, True, ended=80 * (i + 1)) for i, n in enumerate(names)])
        write_run(r, "S4", "S4", [trow(n, 0.20, True, ended=90 * (i + 1)) for i, n in enumerate(names)])
        # S3: dearer, loses t1 and t2 (never landed, a timeout at 5000 s), lands the rest
        write_run(r, "S3", "S3", [trow("t1", 0.40, False, ended=5000, landed=False, status="agent_failed"),
                                  trow("t2", 0.40, False, ended=4000, landed=False, status="agent_failed"),
                                  *[trow(n, 0.30, True, ended=300 * (i + 3)) for i, n in enumerate(names[2:])]])
        self.spec = f"w={r}:S0,S2,S4,S3"
        self.r = r

    def tearDown(self):
        self.tmp.cleanup()

    def test_r1_is_the_ratio_with_its_verdict_and_per_task_cost_is_descriptive(self):
        out = rules(self.spec)
        self.assertIn("R1 primary (A7: the §3 measure): cost per landed passing change", out)
        self.assertIn("S3: $0.5000 per landed passing change (4 passes); S2: $0.2000 (6 passes)", out)
        self.assertIn("R1 descriptive: list-price cost per task, S3 - S2 (not the decision measure", out)

    def test_r2_names_the_exact_test_as_the_decider_and_says_which_p_it_used(self):
        out = rules(self.spec)
        self.assertIn("this test decides (A7)", out)
        self.assertIn("S0-only passes 2, S3-only passes 0", out)
        self.assertIn("one-sided: 0.2500; two-sided: 0.5000", out)
        self.assertIn("NOT FALSIFIED: S3 passes 2 fewer than S0 and the two-sided exact p 0.5000 >= 0.05", out)

    def test_r2_falsifies_when_the_exact_test_says_so(self):
        names = [f"u{i}" for i in range(8)]
        r = Path(self.tmp.name) / "big"
        r.mkdir()
        write_run(r, "S0", "S0", [trow(n, 0.2, True) for n in names])
        write_run(r, "S2", "S2", [trow(n, 0.2, True) for n in names])
        write_run(r, "S4", "S4", [trow(n, 0.2, True) for n in names])
        write_run(r, "S3", "S3", [trow(n, 0.2, i >= 6) for i, n in enumerate(names)])  # six one-way discordant tasks: two-sided p = 0.03125
        out = rules(f"w={r}:S0,S2,S4,S3")
        self.assertIn("two-sided: 0.0312", out)
        self.assertIn("FALSIFIED: S3 passes 6 fewer than S0 and the two-sided exact p 0.0312 < 0.05", out)

    def test_r3_reports_the_last_settled_task_beside_the_last_landing(self):
        out = rules(self.spec)
        self.assertIn("R3 (A7): wall-clock to the last settled task", out)
        self.assertRegex(out, r"w +last settled +S0= +10\.0 min +S2= +8\.0 min +S4= +9\.0 min +S3= +83\.3 min")
        self.assertRegex(out, r"w +last landing +S0= +10\.0 min +S2= +8\.0 min +S4= +9\.0 min +S3= +30\.0 min")

    def test_score_as_pass_is_a_labelled_counterfactual_on_s3_only(self):
        base = rules(self.spec)
        out = rules(self.spec, "--score-as-pass=w/t1")
        self.assertIn("COUNTERFACTUAL: S3's ['w/t1'] scored as hidden passes, cost kept", out)
        self.assertNotIn("COUNTERFACTUAL", base)
        self.assertIn("S3: $0.4000 per landed passing change (5 passes)", out)
        self.assertIn("S0 passed 6, S3 passed 5 of 6", out)
        self.assertIn("S3: $0.5000 per landed passing change (4 passes)", base)  # the counterfactual is not in the plain run

    def test_score_as_pass_for_a_task_that_is_not_there_is_refused(self):
        with self.assertRaises(SystemExit):
            rules(self.spec, "--score-as-pass=w/nope")


# ---- 2. dirty tree and hashes ---------------------------------------------------------------------------------------

class Provenance(unittest.TestCase):
    def test_a_dirty_tree_refuses_a_measured_run_unless_allowed(self):
        with self.assertRaises(SystemExit) as cm:
            driver.refuse_dirty([" M bench/harness/x.py"], fake=False, allow_dirty=False)
        self.assertIn("--allow-dirty", str(cm.exception))
        driver.refuse_dirty([" M bench/harness/x.py"], fake=False, allow_dirty=True)  # recorded, not refused
        driver.refuse_dirty([" M bench/harness/x.py"], fake=True, allow_dirty=False)   # a fake run measures nothing
        driver.refuse_dirty([], fake=False, allow_dirty=False)

    def test_tree_status_reads_git_porcelain_untracked_included(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            git = lambda *a: subprocess.run(["git", "-C", d, "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True)  # noqa: E731
            git("init", "-q")
            (root / "a.txt").write_text("a")
            git("add", "a.txt")
            git("commit", "-q", "-m", "x")
            self.assertEqual(driver.tree_status(root), [])
            (root / "a.txt").write_text("b")
            (root / "new.txt").write_text("n")
            self.assertEqual(sorted(l[3:] for l in driver.tree_status(root)), ["a.txt", "new.txt"])

    def test_the_hash_is_the_files_sha256_and_a_missing_binary_is_none(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "fleetd"
            p.write_bytes(b"abc")
            self.assertEqual(driver._sha256(p), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
            self.assertIsNone(driver._sha256(Path(d) / "nope"))


# ---- 5. killed sessions' tokens -------------------------------------------------------------------------------------

def usage(inp, out, read, write):
    return {"input_tokens": inp, "output_tokens": out, "cache_read_input_tokens": read, "cache_creation_input_tokens": write,
            "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": write}}


def assistant(mid, u, *blocks):
    return {"type": "assistant", "message": {"id": mid, "model": "claude-sonnet-5-5", "usage": u, "content": list(blocks) or [{"type": "text", "text": "x"}]}}


def log_file(*events) -> Path:
    f = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False)
    f.write("\n".join(json.dumps(e) for e in events) + "\n")
    f.close()
    return Path(f.name)


class KilledSession(unittest.TestCase):
    def killed(self):
        # the stream has each message's opening snapshot (output 3 and 5 tokens); the third message was cut mid-turn
        return stream.parse_stream(log_file(
            assistant("m1", usage(2, 3, 1000, 100)), assistant("m2", usage(2, 5, 1100, 50)), assistant("m3", usage(2, 4, 1200, 20))))

    def test_without_a_transcript_the_lower_bound_stands_and_is_marked_truncated(self):
        inv = self.killed()
        self.assertFalse(inv["has_result"])
        stream.apply_transcript(inv, {})
        self.assertTrue(inv["tokens_truncated"])
        self.assertEqual(inv["usage_source"], "messages_lower_bound")
        self.assertEqual(inv["tokens"]["output"], 12)

    def test_the_transcripts_last_usage_record_replaces_the_streams_snapshot(self):
        inv = self.killed()
        transcript = "\n".join(json.dumps(e) for e in [
            assistant("m1", usage(2, 40, 1000, 100)), assistant("m1", usage(2, 400, 1000, 100)),  # one record per content block; the last is final
            assistant("m2", usage(2, 250, 1100, 50)), {"type": "user", "message": {"content": []}}])
        stream.apply_transcript(inv, stream.transcript_messages(transcript))
        self.assertEqual(inv["usage_source"], "transcript_last_usage")
        self.assertEqual(inv["tokens"]["output"], 400 + 250 + 4)  # m3 is not in the transcript: the stream's snapshot stays
        self.assertEqual(inv["tokens"]["cache_read"], 1000 + 1100 + 1200)
        self.assertTrue(inv["tokens_truncated"])  # killed mid-turn: the last message has no transcript record
        self.assertEqual(sum(inv["usage_by_model"]["claude-sonnet-5-5"].values()), inv["tokens"]["input"] + inv["tokens"]["output"] + inv["tokens"]["cache_read"] + inv["tokens"]["cache_write"])
        self.assertGreater(inv["cost_computed_usd"], 0)

    def test_a_kill_between_turns_is_not_truncated_when_every_message_is_in_the_transcript(self):
        inv = self.killed()
        transcript = "\n".join(json.dumps(assistant(m, usage(2, 100, 10, 10))) for m in ("m1", "m2", "m3"))
        stream.apply_transcript(inv, stream.transcript_messages(transcript))
        self.assertFalse(inv["tokens_truncated"])
        self.assertEqual(inv["tokens"]["output"], 300)

    def test_a_session_with_a_result_is_left_as_the_cli_reported_it(self):
        inv = stream.parse_stream(log_file(assistant("m1", usage(2, 3, 1, 1)), {"type": "result", "subtype": "success", "is_error": False,
                                                                               "modelUsage": {"m": {"inputTokens": 2, "outputTokens": 900}}}))
        before = dict(inv["tokens"])
        stream.apply_transcript(inv, {"m1": ("m", {"input": 0, "output": 5, "cache_read": 0, "cache_write_1h": 0, "cache_write_5m": 0})})
        self.assertEqual(inv["tokens"], before)
        self.assertFalse(inv["tokens_truncated"])


class KilledByTheBudget(unittest.TestCase):
    """Protocol A7 item 8 through the code that runs it, Runner.invoke: an invocation the active-time budget kills writes no
    result line, so its tokens must come from the transcript Claude Code keeps in the container (looked up by the session
    id), with the stream's opening snapshot only for the message the kill cut off. The pilot counted the stream alone,
    about tenfold too few output tokens. Only docker is replaced: the budget, the kill decision, the stream parse and the
    transcript lookup are the harness's own."""

    SESSION = "6f1c2a9e-0000-4000-8000-00000000a7a7"

    def invoke(self, transcript: str) -> tuple[dict, list[str], list[str]]:
        stream_lines = [assistant("m1", usage(2, 3, 1000, 100)), assistant("m2", usage(2, 5, 1100, 50)),
                        assistant("m3", usage(2, 4, 1200, 20), {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "sleep 999"}})]
        signals, scripts = [], []

        class Session:  # stands in for `docker exec ... claude -p`: writes its stream, then runs until signalled
            def __init__(self, cmd, stdin, stdout, stderr, env):
                self.returncode, self.stdin = None, io.BytesIO()
                stdout.write(("\n".join(json.dumps(e) for e in stream_lines) + "\n").encode())
                stdout.flush()

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                if self.returncode is None:
                    time.sleep(min(timeout or 0, 0.01))
                    raise subprocess.TimeoutExpired("claude", timeout)
                return self.returncode

        procs = []

        def popen(*a, **kw):
            procs.append(Session(*a, **kw))
            return procs[-1]

        def stop_session(agent, session, sig):
            signals.append((session, sig))
            procs[-1].returncode = -15

        def sh(script, **kw):
            scripts.append(script)
            return subprocess.CompletedProcess(script, 0, stdout=transcript, stderr="")

        tmp = Path(tempfile.mkdtemp())
        runner = driver.Runner.__new__(driver.Runner)
        runner.cfg = types.SimpleNamespace(fake=True, fake_plan={}, seed=1, fake_own_suite=[], model="claude-sonnet-5-5", effort="medium", max_turns=5)
        runner.workload = types.SimpleNamespace(agent_env=lambda: {}, fake_kinds=lambda: {}, own_suite_command=lambda: "true", fake_test_dir=lambda: "tests")
        runner.run_dir, runner.t0, runner.tracked = tmp, time.monotonic(), None
        runner.stop_session = stop_session
        setup = types.SimpleNamespace(name="S2", invocation_timeout=lambda: 0.5, agent_env=lambda a, t: {}, claude_flags=lambda a: [])
        agent = types.SimpleNamespace(name="agent-1", container="c", cpu_s=lambda: 0.0, sh=sh)
        with mock.patch.object(driver.subprocess, "Popen", popen), mock.patch.object(driver.budget, "POLL_S", 0.01):
            inv = runner.invoke(agent, setup, {"id": "t"}, "do it", self.SESSION, 0, resume=False)
        return inv, signals, scripts

    def transcript(self) -> str:
        return "\n".join(json.dumps(e) for e in [assistant("m1", usage(2, 40, 1000, 100)), assistant("m1", usage(2, 400, 1000, 100)),
                                                  assistant("m2", usage(2, 250, 1100, 50))])

    def test_a_budget_kill_counts_the_transcripts_final_usage(self):
        inv, signals, scripts = self.invoke(self.transcript())
        self.assertEqual(signals[0], (self.SESSION, "TERM"))
        self.assertEqual((inv["killed_by"], inv["exit"], inv["has_result"], inv["failed"]), ("active_budget", 124, False, True))
        self.assertTrue(any(f'-name "{self.SESSION}.jsonl"' in s for s in scripts), scripts)  # looked up by this session's id
        self.assertEqual(inv["message_tokens"]["output"], 3 + 5 + 4)  # what the stream alone says
        self.assertEqual(inv["usage_source"], "transcript_last_usage")
        self.assertEqual(inv["tokens"]["output"], 400 + 250 + 4)  # m3 was cut off: its snapshot is all there is
        self.assertTrue(inv["tokens_truncated"])

    def test_with_no_transcript_in_the_container_the_lower_bound_stands_and_says_so(self):
        inv, _, _ = self.invoke("")
        self.assertEqual((inv["usage_source"], inv["tokens"]["output"], inv["tokens_truncated"]), ("messages_lower_bound", 12, True))


# ---- 6. label -------------------------------------------------------------------------------------------------------

class Label(unittest.TestCase):
    def test_a_development_rerun_says_what_it_is_and_what_it_must_not_be_used_for(self):
        self.assertEqual(report.label_lines("development-rerun"), ["**development rerun (in-sample, A7): never pooled with the pilot**", ""])
        self.assertEqual(report.label_lines("smoke"), ["**label: smoke**", ""])
        self.assertEqual(report.label_lines(None), [])


if __name__ == "__main__":
    unittest.main()
