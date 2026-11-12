"""pilot_rules.py's pooled mode (protocol A8 as changed by A9) on small synthetic run directories."""
from __future__ import annotations

import contextlib
import copy
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "analysis"))

import pilot_rules as pr  # noqa: E402
import synthetic as syn  # noqa: E402


def run_main(args: list[str]) -> tuple[int | str, str]:
    """(exit code or the SystemExit message, stdout)."""
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            code = pr.main(list(args))
    except SystemExit as e:
        code = e.code
    return code, out.getvalue()


def uniform(root: Path, workload: str, s2: dict[str, float], factor_by_task: dict[str, float], runs: int = 3, **kw) -> str:
    """Identical runs: S2 costs `s2`, S3 costs s2 * factor per task (no noise), everything lands and passes. Returns the spec."""
    for i in range(1, runs + 1):
        syn.write_run(root / workload / f"S2-{i}", "S2", [syn.task(t, c, ended_s=100.0 * (n + 1)) for n, (t, c) in enumerate(s2.items())], workload, **kw)
        syn.write_run(root / workload / f"S3-{i}", "S3", [syn.task(t, round(c * factor_by_task.get(t, 1.0), 6), ended_s=100.0 * (n + 1)) for n, (t, c) in enumerate(s2.items())], workload, **kw)
    return syn.spec(root, workload, runs)


FOUR = {"a": 1.0, "b": 1.0, "c": 1.0, "d": 1.0}


class Spec(unittest.TestCase):
    def test_single_run_specs_are_not_pooled(self):
        self.assertFalse(pr.is_pooled_spec("dspy=docs/proof/pilot/dspy:S0,S2-rerun,S4,S3-rerun"))
        self.assertFalse(pr.is_pooled_spec("x=base:S0,S2,S4,S3"))

    def test_plus_label_and_dash_make_a_spec_pooled(self):
        for s in ("x=b:S0,S2a+S2b,S4,S3", "x=b:S2=a,S3=b", "x=b:-,a,-,b"):
            self.assertTrue(pr.is_pooled_spec(s), s)

    def test_positional_and_labelled_forms_give_the_same_runs(self):
        a = pr.parse_pooled_spec("x=b:-,r1+r2+r3,-,s1+s2+s3")
        b = pr.parse_pooled_spec("x=b:S2=r1+r2+r3,S3=s1+s2+s3")
        self.assertEqual(a, b)
        self.assertEqual(a[1]["S2"], [Path("b/r1"), Path("b/r2"), Path("b/r3")])

    def test_mixing_labelled_and_positional_entries_is_refused(self):
        with self.assertRaises(SystemExit) as e:
            pr.parse_pooled_spec("x=b:S2=a,s3dir")
        self.assertIn("not both", str(e.exception))

    def test_flags_of_the_single_run_analysis_are_refused_in_pooled_mode(self):
        with tempfile.TemporaryDirectory() as t:
            spec = uniform(Path(t), "wa", FOUR, {})
            code, _ = run_main([spec, "--drop=wa/a"])
        self.assertIn("pooled mode", str(code))


class Cost(unittest.TestCase):
    def test_a_task_that_never_lands_keeps_its_cost_and_adds_no_pass(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            spec = uniform(root, "wa", FOUR, {})
            syn.write_run(root / "wa" / "S3-2", "S3", [syn.task("a", 1.0), syn.task("b", 1.0), syn.task("c", 2.0, False, False), syn.task("d", 1.0)])
            code, out = run_main([spec])
            self.assertEqual(code, 0, out)
            # run 2: $5 for 3 passes; runs 1 and 3: $4 for 4 passes
            self.assertIn("$ 5.0000 for 3 hidden passes (3 landed) of 4 tasks = $1.6667 per passing change", out)
            self.assertIn("$ 4.0000 for 4 hidden passes (4 landed) of 4 tasks = $1.0000 per passing change", out)
            # the task's value in S3 is the mean over three runs: cost 4/3 = (1+2+1)/3 ... (1,2,1) mean 1.3333, pass 2/3
            runs = [pr.load_pooled(spec)[1]["S3"]][0]
            cost, passed = pr.task_pair(runs, "c")
            self.assertAlmostEqual(cost, 4 / 3)
            self.assertAlmostEqual(passed, 2 / 3)
            # ratio of means = total cost over total passes across the runs: (4 + 5 + 4) / (4 + 3 + 4)
            pairs = [pr.task_pair(runs, t) for t in FOUR]
            self.assertAlmostEqual(pr.pooled_ratio(pairs), 13 / 11)

    def test_pooled_ratio_of_means_is_the_ratio_over_all_runs(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            spec = syn.write_pooled_example(root)
            name, arms, _ = pr.load_pooled(spec[0])
            for setup in ("S2", "S3"):
                total_c = sum(pr.run_cost_passes(x)[0] for x in arms[setup])
                total_p = sum(pr.run_cost_passes(x)[1] for x in arms[setup])
                pooled = pr.pooled_ratio([pr.task_pair(arms[setup], tid) for tid in arms[setup][0]["tasks"]])
                self.assertAlmostEqual(pooled, total_c / total_p)

    def test_the_quotient_shares_the_difference_s_resampling(self):
        pairs = [((1.0 + 0.1 * i, 1.0), (1.0, 1.0)) for i in range(7)] + [((3.0, 0.0), (1.0, 1.0))]
        d = pr.ratio_difference(pairs)
        q = pr.ratio_quotient(pairs)
        for got, want in zip(q, d):  # b's pooled ratio is 1 in every resample, so the quotient is the difference plus one
            self.assertAlmostEqual(got, want + 1)

    def test_the_three_verdicts_come_out_of_constructed_inputs(self):
        cases = {
            "holds": ({}, "HOLDS"),                                  # every task 1.00x: [1, 1]
            "fails above": ({t: 1.2 for t in FOUR}, "FAILS"),          # every task 1.2x: [1.2, 1.2]
            "cheaper holds": ({t: 0.8 for t in FOUR}, "HOLDS"),        # cheaper is never a failure
            "not shown": ({"a": 1.3}, "NOT SHOWN AT THIS SIZE"),     # one dear task: the interval runs from 1.0 to above the bound
        }
        for name, (factors, want) in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as t:
                code, out = run_main([uniform(Path(t), "wa", FOUR, factors)])
                self.assertEqual(code, 0, out)
                line = next(ln for ln in out.splitlines() if ln.startswith("  verdict: cost bound"))
                self.assertIn(want, line.upper(), line)

    def test_a_wide_interval_around_an_estimate_inside_the_bound_is_not_shown(self):
        self.assertEqual(pr.bound_verdict(1.02, 0.90, 1.16)[0], "not shown at this size")

    def test_verdict_function_boundaries(self):
        self.assertEqual(pr.bound_verdict(1.0, 0.97, 1.05)[0], "holds")
        self.assertEqual(pr.bound_verdict(1.05, 1.0, 1.1)[0], "not shown at this size")
        self.assertEqual(pr.bound_verdict(1.2, 1.06, 1.3)[0], "fails")
        self.assertEqual(pr.bound_verdict(0.8, 0.7, 0.94)[0], "holds")


class Refusals(unittest.TestCase):
    def check_refused(self, args: list[str], want: str) -> None:
        code, out = run_main(args)
        self.assertIsInstance(code, str, out)
        self.assertIn(want, code)
        self.assertEqual(out, "", "nothing is printed before a refusal")

    def test_arms_with_different_numbers_of_runs(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            uniform(root, "wa", FOUR, {})
            spec = f"wa={root / 'wa'}:S2=S2-1+S2-2+S2-3,S3=S3-1+S3-2"
            self.check_refused([spec], "different numbers of runs")
            code, out = run_main([spec, "--allow-unbalanced"])
            self.assertEqual(code, 0, out)
            self.assertIn("UNBALANCED", out)

    def test_mixed_test_slots_in_an_arm_and_between_arms(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            spec = uniform(root, "wa", FOUR, {})
            syn.write_run(root / "wa" / "S3-3", "S3", [syn.task(k, v) for k, v in FOUR.items()], test_slots=2, verify_width=2)
            self.check_refused([spec], "different (test_slots, verify_width) in one arm")
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            spec = uniform(root, "wa", FOUR, {}, test_slots=2, verify_width=None)  # S3 verify_width defaults to 2, S2 at 2 slots: equal resources
            for i in range(1, 4):
                syn.write_run(root / "wa" / f"S3-{i}", "S3", [syn.task(k, v) for k, v in FOUR.items()], test_slots=1)
            self.check_refused([spec], "different test_slots")

    def test_a_missing_test_slots_key_is_one_slot(self):
        with tempfile.TemporaryDirectory() as t:
            code, out = run_main([uniform(Path(t), "wa", FOUR, {}, test_slots=None)])
            self.assertEqual(code, 0, out)
            self.assertIn("PASS      gate arms: one test slot, S3 at verify_width 1", out)

    def test_two_slots_run_the_comparison_but_not_the_gate_arm_line(self):
        with tempfile.TemporaryDirectory() as t:
            code, out = run_main([uniform(Path(t), "wa", FOUR, {}, test_slots=2, verify_width=2)])
            self.assertEqual(code, 0, out)
            self.assertIn("FAIL      gate arms: one test slot, S3 at verify_width 1", out)
            self.assertIn("0.1.0 gate over 1 workload(s), 3 S3 run(s): FAIL", out)

    def test_different_workloads_and_different_task_sets(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            spec = uniform(root, "wa", FOUR, {})
            syn.write_run(root / "wa" / "S3-3", "S3", [syn.task(k, v) for k, v in FOUR.items()], workload="other")
            self.check_refused([spec], "different workloads")
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            spec = uniform(root, "wa", FOUR, {})
            syn.write_run(root / "wa" / "S3-3", "S3", [syn.task(k, v) for k, v in {**FOUR, "e": 1.0}.items()])
            self.check_refused([spec], "do not all have the same tasks")

    def test_aborted_and_incomplete_runs(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            spec = uniform(root, "wa", FOUR, {})
            syn.write_run(root / "wa" / "S2-2", "S2", [syn.task(k, v) for k, v in FOUR.items()], complete=False, aborted="the access token has 45 min left")
            self.check_refused([spec], "not a complete run")

    def test_development_reruns_mixed_with_measured_runs(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            spec = uniform(root, "wa", FOUR, {})
            syn.write_run(root / "wa" / "S3-3", "S3", [syn.task(k, v) for k, v in FOUR.items()], label="development-rerun")
            self.check_refused([spec], "development reruns mixed with measured runs")

    def test_a_development_rerun_alone_is_labelled(self):
        with tempfile.TemporaryDirectory() as t:
            code, out = run_main([uniform(Path(t), "wa", FOUR, {}, label="development-rerun")])
            self.assertEqual(code, 0, out)
            self.assertIn("*** DEVELOPMENT RERUN", out)
            self.assertIn("=== 0.1.0 gate (DEVELOPMENT RERUN, in-sample) ===", out)

    def test_the_same_workload_name_twice(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            spec = uniform(root, "wa", FOUR, {})
            self.check_refused([spec, spec], "workload names given twice")

    def test_the_same_run_directory_twice(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            uniform(root, "wa", FOUR, {})
            self.check_refused([f"wa={root / 'wa'}:S2=S2-1+S2-1+S2-3,S3=S3-1+S3-2+S3-3"], "is given twice")

    def test_a_missing_arm(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            uniform(root, "wa", FOUR, {})
            self.check_refused([f"wa={root / 'wa'}:S2=S2-1+S2-2"], "needs S3 runs")


class Majority(unittest.TestCase):
    def test_strict_majority_and_ties(self):
        self.assertTrue(pr.majority([True, True, False]))
        self.assertFalse(pr.majority([True, False, False]))
        self.assertFalse(pr.majority([True, False]))  # a tie (even run count, --allow-unbalanced) is not a pass
        self.assertTrue(pr.majority([True]))

    def test_hidden_pass_counts_and_the_exact_test_use_the_majority(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            spec = uniform(root, "wa", FOUR, {})
            for i, drop in ((1, {"a"}), (2, {"a"}), (3, {"b"})):  # S3 fails a in two of three runs, b in one: a fails by majority, b passes
                syn.write_run(root / "wa" / f"S3-{i}", "S3", [syn.task(k, v, passed=k not in drop) for k, v in FOUR.items()])
            code, out = run_main([spec])
            self.assertEqual(code, 0, out)
            self.assertIn("by majority: S2 passed 4, S3 passed 3 of 4 tasks; S2-only passes 1, S3-only passes 0", out)
            self.assertIn("wa            S3 hidden passes per run: 3/4, 3/4, 3/4", out)
            self.assertIn("exact p, S2 better than S3, one-sided: 0.5000; two-sided: 1.0000", out)


class InstrumentFailures(unittest.TestCase):
    def test_a_task_with_an_instrument_failure_in_any_run_leaves_the_denominator_everywhere(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            spec = uniform(root, "wa", FOUR, {})
            syn.write_run(root / "wa" / "S2-1", "S2", [syn.task("a", 1.0), syn.task("b", 1.0), syn.task("c", 0.0, False, False, None, "token_refused"), syn.task("d", 1.0)])
            code, out = run_main([spec])
            self.assertEqual(code, 0, out)
            self.assertIn("NOTE wa: left out for an instrument failure in at least one run (protocol §3): ['c']", out)
            self.assertIn("of 3 tasks", out)


class WallClock(unittest.TestCase):
    def test_per_run_and_pooled_with_an_interval_and_no_verdict(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            spec = uniform(root, "wa", FOUR, {})  # task n ends at 100(n+1) s in every run: 400 s = 6.7 min
            code, out = run_main([spec])
            self.assertEqual(code, 0, out)
            self.assertIn("wa            S2 run 1:    6.7 min  run 2:    6.7 min  run 3:    6.7 min   mean    6.7 min", out)
            self.assertIn("S3/S2 = 1.000; 95% interval", out)
            self.assertIn("recorded, not judged (A9)", out)
            gate = out[out.index("=== 0.1.0 gate"):]
            for ln in gate.splitlines():
                if "settled task" in ln:
                    self.assertTrue(ln.lstrip().startswith("INFO"), ln)  # never PASS or FAIL
            self.assertNotIn("wall-clock", " ".join(ln for ln in gate.splitlines() if ln.lstrip().startswith(("PASS", "FAIL"))))

    def test_the_resampled_makespan_at_all_tasks_is_the_settled_time(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            _, arms, _ = pr.load_pooled(syn.write_pooled_example(root)[0])
            units = [{"w": "wa", "ends": {s: [x["tasks"][tid].get("ended_s") for x in arms[s]] for s in pr.POOLED_ARMS}} for tid in arms["S3"][0]["tasks"]]
            fb = {("wa", s): [x["run"]["wall"]["run_s"] for x in arms[s]] for s in pr.POOLED_ARMS}
            for s in pr.POOLED_ARMS:
                want = sum(pr.settled_s({"r": x}, "r") for x in arms[s]) / len(arms[s])
                self.assertAlmostEqual(pr.makespan(units, list(range(len(units))), s, fb), want)


class Gate(unittest.TestCase):
    def test_all_lines_pass_and_the_bound_holds_is_a_pass(self):
        with tempfile.TemporaryDirectory() as t:
            code, out = run_main([uniform(Path(t), "wa", FOUR, {})])
            self.assertEqual(code, 0, out)
            self.assertIn("3 S3 run(s): PASS (", out)
            self.assertNotIn("lines not passing", out)

    def test_not_shown_is_never_a_pass(self):
        with tempfile.TemporaryDirectory() as t:
            code, out = run_main([uniform(Path(t), "wa", FOUR, {"a": 1.3})])
            self.assertEqual(code, 0, out)
            self.assertIn("3 S3 run(s): guarantees hold; cost bound not shown at this size (", out)
            self.assertNotIn(": PASS (", out.splitlines()[-1])

    def test_a_failing_line_names_the_run_and_the_line(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            spec = uniform(root, "wa", FOUR, {})
            for i in (1, 2, 3):  # the marker line is judged for shared-mode runs (in exclusive mode the old "zero conflicts" is)
                syn.write_run(root / "wa" / f"S3-{i}", "S3", [syn.task(k, v) for k, v in FOUR.items()], markers={"b"} if i == 2 else set(), lease_mode="shared")
            code, out = run_main([spec])
            self.assertEqual(code, 0, out)
            self.assertIn("wa S3 run 2: FAIL no landed change carries conflict markers", out)
            self.assertIn("3 marker lines in 4 landed diffs (b:b.py (3))", out)
            self.assertNotIn("wa S3 run 1: FAIL", out)
            self.assertIn("3 S3 run(s): FAIL (", out.splitlines()[-1])

    def test_a_landing_outside_a_lease_fails(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            spec = uniform(root, "wa", FOUR, {})
            syn.write_run(root / "wa" / "S3-1", "S3", [syn.task(k, v) for k, v in FOUR.items()], lease={"changed_files": 12, "inside_lease": 11, "out_of_lease_rejections": 0})
            code, out = run_main([spec])
            self.assertEqual(code, 0, out)
            self.assertIn("wa S3 run 1: FAIL nothing landed outside a lease", out)

    def test_an_unrecorded_count_is_not_proven_not_passed(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            spec = uniform(root, "wa", FOUR, {})
            run = root / "wa" / "S3-3" / "run.json"
            r = json.loads(run.read_text())
            del r["lease_compliance"]
            run.write_text(json.dumps(r))
            code, out = run_main([spec])
            self.assertEqual(code, 0, out)
            self.assertIn("wa S3 run 3: UNKNOWN nothing landed outside a lease", out)
            self.assertIn("NOT PROVEN (counts not recorded)", out.splitlines()[-1])

    def test_a_failing_cost_bound_is_a_fail(self):
        with tempfile.TemporaryDirectory() as t:
            code, out = run_main([uniform(Path(t), "wa", FOUR, {k: 1.25 for k in FOUR})])
            self.assertEqual(code, 0, out)
            self.assertIn("comparison: FAIL cost bound", out)
            self.assertIn("3 S3 run(s): FAIL (", out.splitlines()[-1])


class SingleRunGateWallClock(unittest.TestCase):
    """The single-run analysis keeps working, and its gate no longer turns wall-clock into a verdict (A9)."""

    def test_the_single_run_gate_reports_wall_clock_and_counts_only_verdict_lines(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            for setup in ("S0", "S2", "S4", "S3"):
                syn.write_run(root / "wa" / setup, setup, [syn.task(k, v, ended_s=500.0 if setup == "S3" else 100.0) for k, v in FOUR.items()])
            code, out = run_main([f"wa={root / 'wa'}:S0,S2,S4,S3"])
            self.assertEqual(code, 0, out)
            line = next(ln for ln in out.splitlines() if "on wall-clock to the last landing" in ln)
            self.assertTrue(line.lstrip().startswith("INFO"), line)
            self.assertIn("recorded, not judged: A9", line)
            gate_lines = [ln for ln in out.splitlines() if ln.startswith("  PASS") or ln.startswith("  FAIL") or ln.startswith("  UNKNOWN")]
            self.assertIn(f"{sum(ln.startswith('  PASS') for ln in gate_lines)} lines pass, {sum(ln.startswith('  FAIL') for ln in gate_lines)} fail", out.splitlines()[-1])


class TokenCut(unittest.TestCase):
    """Gate review finding 1: a token_cut task is never dropped from the arms; the gate refuses the set and names it."""

    def check(self, task: dict, which: str = "S3-2") -> None:
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            spec = uniform(root, "wa", FOUR, {})
            tasks = [syn.task(k, v) for k, v in FOUR.items() if k != "c"] + [task]
            syn.write_run(root / "wa" / which, which[:2], tasks)
            code, out = run_main([spec])
            self.assertIsInstance(code, str, out)
            self.assertIn("no verdict", code)
            self.assertIn(f"wa {which[:2]} {root / 'wa' / which}: task(s) ['c']", code)
            self.assertNotIn("0.1.0 gate over", out)
            self.assertNotIn("left out for an instrument failure", out)

    def test_a_cut_task_that_did_not_land_refuses_the_set(self):
        self.check(syn.task("c", 0.7, False, False, 900.0, "token_cut"))

    def test_a_cut_task_whose_job_landed_afterwards_refuses_it_too(self):
        self.check({**syn.task("c", 1.0), "token_cut": True})  # status landed, the row's flag set (report._task_row)

    def test_an_invocation_flag_alone_is_enough(self):
        self.check({**syn.task("c", 1.0), "invocations": [{"attempt": 0, "token_cut": True}]}, which="S2-1")

    def test_the_single_run_analysis_refuses_it_as_well(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            for s in pr.SETUPS:
                syn.write_run(root / s, s, [syn.task("a", 1.0), syn.task("b", 1.0, status="token_cut", landed=False, passed=False)])
            code, _ = run_main([f"w={root}:S0,S2,S4,S3"])
            self.assertIn("no verdict", str(code))

    def test_token_cut_is_not_an_instrument_status_the_gate_drops(self):
        self.assertNotIn("token_cut", pr.INSTRUMENT)


class LoginSource(unittest.TestCase):
    """Gate review finding 4: one login source across arms and pooled runs; api-key never in a measured set."""

    def test_arms_on_different_sources_are_refused_and_named(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            spec = uniform(root, "wa", FOUR, {})
            for i in (1, 2, 3):
                syn.write_run(root / "wa" / f"S3-{i}", "S3", [syn.task(k, v) for k, v in FOUR.items()], token_source="env-file")
            code, _ = run_main([spec])
            self.assertIn("runs with different login sources", str(code))
            self.assertIn("env-file: 3 run(s)", str(code))
            self.assertIn("host: 3 run(s)", str(code))  # S2's runs record none: host, the only source before it was recorded

    def test_one_run_on_another_source_inside_an_arm_is_refused(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            spec = uniform(root, "wa", FOUR, {}, token_source="env-file")
            syn.write_run(root / "wa" / "S2-2", "S2", [syn.task(k, v) for k, v in FOUR.items()], token_source="host")
            code, _ = run_main([spec])
            self.assertIn("runs with different login sources", str(code))

    def test_one_source_is_printed(self):
        with tempfile.TemporaryDirectory() as t:
            code, out = run_main([uniform(Path(t), "wa", FOUR, {}, token_source="env-file")])
            self.assertEqual(code, 0, out)
            self.assertIn("login source ['env-file']", out)

    def test_api_key_is_refused_in_a_labelled_set_and_allowed_unlabelled(self):
        with tempfile.TemporaryDirectory() as t:  # run.py refuses this combination; a run.json edited by hand is still caught
            code, _ = run_main([uniform(Path(t), "wa", FOUR, {}, token_source="api-key", label="0.1.0 measured")])
            self.assertIn("a labelled (measured) run on login source api-key", str(code))
        with tempfile.TemporaryDirectory() as t:  # what run.py produces: a development run, unlabelled
            code, out = run_main([uniform(Path(t), "wa", FOUR, {}, token_source="api-key")])
            self.assertEqual(code, 0, out)
            self.assertIn("login source ['api-key']", out)

    def test_the_single_run_analysis_refuses_mixed_sources(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            for s in pr.SETUPS:
                syn.write_run(root / s, s, [syn.task("a", 1.0)], token_source="env-file" if s == "S3" else None)
            code, _ = run_main([f"w={root}:S0,S2,S4,S3"])
            self.assertIn("runs with different login sources", str(code))

    def test_run_py_refuses_api_key_with_a_label(self):
        import run as runpy_
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as e:
            runpy_.main(["--setup", "S3", "--out", "/nonexistent", "--token-source", "api-key", "--label", "x"])
        self.assertEqual(e.exception.code, 2)
        self.assertIn("api-key is for development runs only", err.getvalue())


class LoginStall(unittest.TestCase):
    """Gate review finding 2: only time in which no agent was working while a start was held leaves the times."""

    def test_the_reviews_example_removes_50_not_100(self):
        import login_stall
        waits = [{"agent": "A", "start_s": 100, "end_s": 200}, {"agent": "B", "start_s": 150, "end_s": 200}]
        tasks = [{"id": "a1", "agent": "A", "assigned_s": 0, "ended_s": 100}, {"id": "a2", "agent": "A", "assigned_s": 100, "ended_s": 300},
                 {"id": "b1", "agent": "B", "assigned_s": 0, "ended_s": 150}, {"id": "b2", "agent": "B", "assigned_s": 150, "ended_s": 320}]
        self.assertEqual(login_stall.stalls(waits, tasks), [(150, 200)])
        run = {"wall": {"run_s": 320, "token_wait_s": 100, "token_waits": waits}, "tasks": tasks}
        self.assertEqual(pr.run_length(run), 270)
        self.assertEqual(pr.task_end(run, {"ended_s": 300}), 250)
        self.assertEqual(pr.task_end(run, {"ended_s": 120}), 120)  # nothing stalled before it

    def test_a_held_start_while_the_other_agent_lands_in_the_harness_is_not_stalled(self):
        import login_stall  # S2's landing runs in the harness after the session, inside its task's assigned..ended span
        waits = [{"agent": "A", "start_s": 100, "end_s": 200}]
        tasks = [{"id": "a", "agent": "A", "assigned_s": 90, "ended_s": 400}, {"id": "b", "agent": "B", "assigned_s": 0, "ended_s": 250}]
        self.assertEqual(login_stall.stalls(waits, tasks), [])

    def test_an_agent_with_nothing_left_does_not_count_as_working(self):
        import login_stall
        waits = [{"agent": "A", "start_s": 100, "end_s": 200}]
        tasks = [{"id": "a", "agent": "A", "assigned_s": 90, "ended_s": 400}, {"id": "b", "agent": "B", "assigned_s": 0, "ended_s": 120}]
        self.assertEqual(login_stall.stalls(waits, tasks), [(120, 200)])

    def test_a_run_from_before_waits_is_unchanged(self):
        run = {"wall": {"run_s": 5}, "tasks": [{"id": "a", "ended_s": 4}]}
        self.assertEqual((pr.run_length(run), pr.task_end(run, {"ended_s": 4})), (5, 4))

    def test_the_wall_clock_section_prints_raw_adjusted_and_the_adjustment(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            spec = uniform(root, "wa", FOUR, {})
            tasks = [{**syn.task(k, v, ended_s=e), "agent": ag, "assigned_s": a}
                     for (k, v), (ag, a, e) in zip(FOUR.items(), [("A", 0, 100), ("A", 100, 400), ("B", 0, 150), ("B", 150, 420)])]
            waits = [{"agent": "A", "start_s": 100, "end_s": 200}, {"agent": "B", "start_s": 150, "end_s": 200}]
            syn.write_run(root / "wa" / "S3-1", "S3", tasks, token_waits=waits)
            code, out = run_main([spec])
            self.assertEqual(code, 0, out)
            self.assertIn("wa            S3 run 1: last settled raw 7.0 min, adjusted 6.2 min: 0.8 min taken out", out)
            self.assertIn("a start was held 1.7 min in all", out)


class LeaseModeLines(unittest.TestCase):
    """Gate review finding 3: "zero conflicts" is replaced by the two conflict lines only for shared-mode runs."""

    @staticmethod
    def run_with_a_conflict(mode: str | None) -> dict:
        run = {"setup": "S3", "config": {"lease_mode": mode} if mode else {}, "merge_conflicts": 1,  # report.py: conflict + rebase_conflict rejections
               "tasks": [{"id": "a", "landed": True, "status": "landed", "tool_counts": {}, "invocations": [],
                          "rejections": [{"reason": "rebase_conflict", "attempt": 0, "job": "J1", "conflicts": [{"path": "x.py", "job": "J0"}]}]}]}
        return run

    def lines(self, mode: str | None) -> dict[str, str]:
        import conflicts
        import friendliness
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "landed-diffs").mkdir()
            (d / "landed-diffs" / "a.diff").write_text("diff --git a/x.py b/x.py\n+++ b/x.py\n+x = 1\n")
            run = self.run_with_a_conflict(mode)
            b = friendliness.compute(run, None)
            self.assertEqual(b["conflicts"], 1)
            return {what: status for status, what, _ in pr.gate_lines({**syn.GOOD_FRIENDLINESS, "conflicts": b["conflicts"]}, None, conflicts.compute(run, d))}

    def test_exclusive_mode_fails_the_old_line(self):
        got = self.lines("exclusive")
        self.assertEqual(got["zero conflicts"], "FAIL")
        self.assertNotIn("no landed change carries conflict markers", got)
        self.assertEqual(got["conflict rounds (reported, not judged)"], "INFO")

    def test_an_unknown_mode_is_judged_as_exclusive(self):
        self.assertEqual(self.lines(None)["zero conflicts"], "FAIL")

    def test_shared_mode_judges_the_two_lines(self):
        got = self.lines("shared")
        self.assertNotIn("zero conflicts", got)
        self.assertEqual(got["no landed change carries conflict markers"], "PASS")
        self.assertEqual(got["no task ends on an unresolved conflict"], "PASS")


class ConflictRoundsLine(unittest.TestCase):
    def test_the_comparison_says_it_is_not_like_for_like_and_prints_each_definition(self):
        import conflicts
        with tempfile.TemporaryDirectory() as t:
            code, out = run_main([uniform(Path(t), "wa", FOUR, {})])
            self.assertEqual(code, 0, out)
            self.assertIn("conflict rounds per run, S3 beside S2 (NOT like for like", out)
            for s in ("S2", "S3"):
                self.assertIn(f"note, {s}'s round: {conflicts.ROUND_DEFINITIONS[s]}", out)
                self.assertIn("Cannot see", conflicts.ROUND_DEFINITIONS[s])


if __name__ == "__main__":
    unittest.main()
