#!/usr/bin/env python3
"""The protocol's decision rules (docs/benchmark/protocol.md §1, §4) over the measured pilot runs.

  uv run bench/harness/analysis/pilot_rules.py <workload>=<dir with S0,S2,S4,S3 run dirs> ...   e.g. dspy=.work/bench/pilot/dspy:S0,S2-rerun,S4,S3-rerun
  ... --s3=<workload>=<run dir>   replaces that workload's S3 with a rerun (a post-pilot amendment); the output is labelled so,
                                  and the three dirs S0,S2,S4 may be given without the fourth. A bare --s3=<run dir> is allowed with one workload.
  ... --score-as-pass=<workload>/<task>   a labelled counterfactual: S3's result for that task is scored as a hidden pass, its cost kept
                                  (dspy/stream-cancel: the verifier hung on a candidate that passes all 16 hidden tests)
  ... --wait-s=N                  the configured lease wait the 0.1.0 gate checks calls against, when the run's own config is not on disk

Unit: the task, paired across setups. Interval: paired bootstrap, 10,000 resamples of the pooled tasks with
replacement, percentile 95% interval. Per-task differences are printed beside every aggregate. A task that never
landed in a setup keeps its tokens (they were spent) and counts as hidden FAIL.

Protocol amendment A7 (docs/benchmark/protocol.md §7), after review D:
  R1 is the §3 measure, cost per landed passing change: the pooled ratio (all cost of a setup over all its hidden passes)
     of S3 minus that of S2, with the tasks resampled as units (the computation of reviews/adversarial-v0.0.1/D-evidence/
     alt_stats.py). Plain cost per task is printed as a descriptive line.
  R2 is evaluated by the bootstrap and by the exact paired test (McNemar, two-sided and one-sided p); the exact test decides.
  R3 is the time to the last settled task (landed, rejected for good, or abandoned), beside the time to the last landing.
"""
from __future__ import annotations

import json
import math
import random
import statistics as st
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import friendliness  # noqa: E402

RERUN_LABEL = "post-pilot S3 rerun against pilot S0/S2/S4 (amendment)"
SETUPS = ["S0", "S2", "S4", "S3"]

# The 0.1.0 gate (CLAUDE.md, Status): the agent-friendliness counts of an S3 run against these.
WAIT_TOLERANCE_S = 5.0  # a stream duration includes hook and MCP overhead around the call: 0.8 s on lease_acquire, 2.4 s on lease_wait in the first 0.0.2 run
MAX_SUITES_PER_ATTEMPT = 1.1  # baseline reuse: a rejected attempt is the agent's cost and the rejection lines count it
MAX_TURNS_PER_TASK = 4        # mean MCP calls per task: lease_acquire, workspace_sync, land_submit

RULES = [  # descriptive per-task lines, bootstrapped on the mean paired difference (the decisions are in main(), A7)
    ("R1 descriptive: list-price cost per task, S3 - S2 (not the decision measure; see the ratio above)", "cost", "S3", "S2"),
    ("R2 bootstrap: hidden pass, S3 - S0 (the exact test above decides)", "pass", "S3", "S0"),
    ("R4 descriptive: list-price cost per task, S3 - S4", "cost", "S3", "S4"),
    ("R1 descriptive: tokens per task, S3 - S2", "tokens", "S3", "S2"),
]
ALPHA = 0.05
INSTRUMENT = ("harness_error", "token_refused", "rate_limited", "not_started")  # report.INSTRUMENT_STATUSES: not the agent's result


def load(spec: str, s3_override: str | None = None) -> tuple[str, dict[str, dict]]:
    name, rest = spec.split("=", 1)
    base, dirs = rest.split(":", 1)
    paths = {setup: Path(base) / d for setup, d in zip(SETUPS, dirs.split(","))}
    if s3_override:
        paths["S3"] = Path(s3_override)
    out = {}
    for setup in SETUPS:
        if setup not in paths:
            raise SystemExit(f"{name}: no run dir for {setup}")
        r = json.loads((paths[setup] / "run.json").read_text())
        ts = r["tasks"]
        ts = list(ts.values()) if isinstance(ts, dict) else ts
        out[setup] = {"run": r, "tasks": {t["id"]: t for t in ts}, "dir": paths[setup]}
    if s3_override:
        missing = sorted(set(out["S0"]["tasks"]) ^ set(out["S3"]["tasks"]))
        if missing:
            raise SystemExit(f"{name}: the S3 rerun and the pilot's S0 do not have the same tasks: {missing}")
    return name, out


def value(t: dict, what: str) -> float:
    if what == "cost":
        return t["cost_computed_usd"]
    if what == "tokens":
        return t["tokens_total"]
    return 1.0 if t["hidden_pass"] else 0.0


def wall_s(S: dict, setup: str) -> float:
    """Wall-clock to the last landing (the protocol's R3 measure); the whole run when nothing landed."""
    ts = list(S[setup]["tasks"].values())
    ends = [t["ended_s"] for t in ts if t.get("landed") and t.get("ended_s") is not None]
    return max(ends) if ends else S[setup]["run"]["wall"]["run_s"]


def cost_per_landed(S: dict, setup: str) -> float:
    """List-price cost of the run per hidden-passing landed change: every token of the run over the changes that count."""
    r = S[setup]["run"]
    return r["cost_computed_usd"] / max(1, r["tasks_hidden_pass"])


def bootstrap(diffs: list[float], n: int = 10_000, seed: int = 20261108) -> tuple[float, float]:
    rng = random.Random(seed)
    k = len(diffs)
    means = sorted(st.fmean(rng.choices(diffs, k=k)) for _ in range(n))
    return means[int(0.025 * n)], means[int(0.975 * n) - 1]


def settled_s(S: dict, setup: str) -> float:
    """Wall-clock to the last settled task (A7 item 3): the last moment any task reached an end, landed or not (rejected
    for good, or abandoned: a timeout, a spent fix budget). Instrument failures and tasks never started are not results."""
    ends = [t["ended_s"] for t in S[setup]["tasks"].values()
            if t.get("ended_s") is not None and t.get("status") not in INSTRUMENT]
    return max(ends) if ends else S[setup]["run"]["wall"]["run_s"]


def pooled_ratio(rows: list[tuple[float, float]]) -> float:
    """Cost per landed passing change over a set of tasks: every cent spent over every hidden pass (>= 1, as the run-level figure)."""
    return sum(c for c, _ in rows) / max(1.0, sum(p for _, p in rows))


def ratio_difference(pairs: list[tuple[tuple[float, float], tuple[float, float]]], n: int = 10_000, seed: int = 20261108) -> tuple[float, float, float]:
    """(point, lo, hi) of pooled_ratio(a) - pooled_ratio(b) over tasks, each pair (a's (cost, pass), b's (cost, pass)).
    The tasks are the resampling unit; percentile 95% interval, the seed and indexing of D's alt_stats.py."""
    def diff(idx: list[int]) -> float:
        return pooled_ratio([pairs[i][0] for i in idx]) - pooled_ratio([pairs[i][1] for i in idx])
    rng = random.Random(seed)
    k = len(pairs)
    v = sorted(diff([rng.randrange(k) for _ in range(k)]) for _ in range(n))
    return diff(list(range(k))), v[int(0.025 * n)], v[int(0.975 * n) - 1]


def mcnemar_exact(n_a_only: int, n_b_only: int) -> tuple[float, float]:
    """Exact paired test on the discordant tasks (A passed and B failed, B passed and A failed): the binomial with p = 1/2.
    Returns (one-sided p that A passes more often than B, two-sided p)."""
    n = n_a_only + n_b_only
    if n == 0:
        return 1.0, 1.0
    tail = lambda k: sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n  # noqa: E731  P(X <= k)
    one = 1 - tail(n_a_only - 1) if n_a_only else 1.0
    return one, min(1.0, 2 * tail(min(n_a_only, n_b_only)))


def ratio_rule(works: list[tuple[str, dict]], title: str, a: str, b: str, falsify: bool) -> None:
    """R1/R4 on the §3 measure."""
    print(title)
    pairs = [((S[a]["tasks"][t]["cost_computed_usd"], float(bool(S[a]["tasks"][t]["hidden_pass"]))),
              (S[b]["tasks"][t]["cost_computed_usd"], float(bool(S[b]["tasks"][t]["hidden_pass"])))) for _, S in works for t in S["S0"]["tasks"]]
    ra, rb = pooled_ratio([p[0] for p in pairs]), pooled_ratio([p[1] for p in pairs])
    point, lo, hi = ratio_difference(pairs)
    side = "entirely below 0" if hi < 0 else "entirely above 0" if lo > 0 else "straddles 0"
    print(f"  {a}: ${ra:.4f} per landed passing change ({int(sum(p[0][1] for p in pairs))} passes); {b}: ${rb:.4f} ({int(sum(p[1][1] for p in pairs))} passes)")
    print(f"  pooled difference {point:+.4f} ({point / rb:+.0%} of {b}); 95% interval [{lo:+.4f}, {hi:+.4f}]: {side}")
    verdict = (f"{a} is dearer than {b}: FALSIFIED (interval entirely above 0)" if lo > 0 and falsify else
               f"{a} is dearer than {b} (interval entirely above 0); reported either way" if lo > 0 else
               f"{a} is cheaper than {b} (interval entirely below 0): supports the thesis" if hi < 0 else "not shown (interval straddles 0)")
    print(f"  verdict: {verdict}\n")


def r2(works: list[tuple[str, dict]]) -> None:
    """The correctness guard: hidden pass, S3 against S0, by the exact test (decides, A7) and the bootstrap (above)."""
    tasks = [(S["S0"]["tasks"][t], S["S3"]["tasks"][t]) for _, S in works for t in S["S0"]["tasks"]]
    s0_only = sum(bool(a["hidden_pass"]) and not b["hidden_pass"] for a, b in tasks)
    s3_only = sum(bool(b["hidden_pass"]) and not a["hidden_pass"] for a, b in tasks)
    passes = (sum(bool(a["hidden_pass"]) for a, _ in tasks), sum(bool(b["hidden_pass"]) for _, b in tasks))
    one, two = mcnemar_exact(s0_only, s3_only)
    fewer = passes[0] - passes[1]
    print("R2 guard: hidden pass, S3 against S0, exact paired test (McNemar) on the discordant tasks; this test decides (A7)")
    print(f"  S0 passed {passes[0]}, S3 passed {passes[1]} of {len(tasks)}; S0-only passes {s0_only}, S3-only passes {s3_only}")
    print(f"  exact p, S0 better than S3, one-sided: {one:.4f}; two-sided: {two:.4f}")
    falsified = fewer >= 2 and two < ALPHA
    why = (f"S3 passes {fewer} fewer than S0 and the two-sided exact p {two:.4f} {'<' if two < ALPHA else '>='} {ALPHA}")
    print(f"  verdict (falsified if S3 passes 2 or more fewer and the two-sided exact p < {ALPHA}; the one-sided p is shown, not used): "
          f"{'FALSIFIED' if falsified else 'NOT FALSIFIED'}: {why}" + ("" if falsified or one >= ALPHA or fewer < 2 else f" (the one-sided p {one:.4f} would have said falsified)"))
    print()


def counterfactuals(works: list[tuple[str, dict]], names: list[str]) -> None:
    """--score-as-pass: S3's result for a task becomes a hidden pass; its cost stays. Labelled in the output."""
    for n in names:
        w, tid = n.split("/", 1)
        S = dict(works).get(w)
        if S is None or tid not in S["S3"]["tasks"]:
            raise SystemExit(f"--score-as-pass={n}: no such workload/task in the S3 run")
        S["S3"]["tasks"][tid] = {**S["S3"]["tasks"][tid], "hidden_pass": True}
    if names:
        print(f"COUNTERFACTUAL: S3's {sorted(names)} scored as hidden passes, cost kept (the verdicts below are not the measured result; "
              "the 0.1.0 gate section at the end uses the as-measured runs)\n")


def gate_lines(b: dict, wait_s: float | None = None) -> list[tuple[str, str, str]]:
    """(PASS | FAIL | UNKNOWN, what is checked, the numbers) for one S3 run's agent-friendliness block. UNKNOWN is a count
    the run did not record: it is neither a pass nor a fail, and it keeps the gate from reading as proven."""
    bl, to, rj, vf, pt = b["blocked_lease_calls"], b["lease_wait_timeouts"], b["rejections"], b["verifications"], b["protocol_turns"]
    cfg = bl["configured_wait_s"] if wait_s is None else wait_s
    lines = []

    def add(ok: bool | None, what: str, detail: str) -> None:
        lines.append(("UNKNOWN" if ok is None else "PASS" if ok else "FAIL", what, detail))

    add(None if cfg is None else bl["longest_s"] <= cfg + WAIT_TOLERANCE_S, "no blocked lease call longer than the configured wait",
        f"longest {bl['longest_s']} s against {cfg if cfg is not None else 'unknown'} s (+{WAIT_TOLERANCE_S:g} s clock tolerance); {bl['total_s']} s blocked in all, {bl['calls']} calls")
    add(None if to["after_lease_wait"] is None else to["after_lease_wait"] == 0, "zero sessions timed out after a lease wait",
        f"{to['after_lease_wait']} ({to['blocked_at_timeout']} of them blocked on a lease call at the kill; {to['sessions_timed_out']} sessions timed out in all; tasks {to['tasks'] or '-'})")
    add(rj["naming_nothing"] == 0, "zero rejections naming nothing",
        f"{rj['naming_nothing']} of {rj['total']} (a test named {rj['naming_a_test']}, files only {rj['naming_files_only']})")
    spa = vf["full_suite_runs_per_attempt"]
    # The first landing after `fleet init` needs one computed baseline whatever the reuse does, so the
    # attainable minimum is (attempts + 1) / attempts; the line allows that plus the 0.1 slack.
    first = (1.0 / vf["attempts"]) if vf.get("attempts") else 0.0
    add(None if spa is None else spa <= MAX_SUITES_PER_ATTEMPT + first, f"full-suite runs per verification attempt <= {MAX_SUITES_PER_ATTEMPT}",
        f"{spa if spa is not None else 'not recorded'} (limit {MAX_SUITES_PER_ATTEMPT + first:.3f} with the one first baseline; {vf['full_suite_runs'] if vf['full_suite_runs'] is not None else '-'} runs over {vf['attempts']} attempts; "
        f"{vf['baseline_runs'] if vf['baseline_runs'] is not None else '-'} baselines; {vf['landings']} landings, {vf['attempts_per_landing']} attempts per landing)")
    mean = pt["per_task_mean"]
    add(None if mean is None else mean <= MAX_TURNS_PER_TASK, f"protocol turns per task <= {MAX_TURNS_PER_TASK}",
        f"mean {mean} MCP calls over {pt['tasks_started']} tasks (max {pt['per_task_max']}); by tool {pt['by_tool']}")
    add(None if b["conflicts"] is None else b["conflicts"] == 0, "zero conflicts", f"{b['conflicts']}")
    add(None if b["broken_trunk_events"] is None else b["broken_trunk_events"] == 0, "zero broken-trunk events", f"{b['broken_trunk_events']}")
    add(None if b["regressions"] is None else b["regressions"] == 0, "zero regressions on final trunk (the guarantees hold)", f"{b['regressions']}")
    return lines


def gate_section(works: list[tuple[str, dict]], wait_s: float | None, rerun: bool) -> None:
    """The 0.1.0 gate: S3's agent-friendliness counts against the thresholds, and S3 against S2 on cost per landed passing
    change and wall-clock to the last landing. With --s3 the S3 is the rerun, and everything above and below says so."""
    print(f"\n=== 0.1.0 gate{' (' + RERUN_LABEL + ')' if rerun else ' (S3 as measured in the pilot)'} ===")
    tally = {"PASS": 0, "FAIL": 0, "UNKNOWN": 0}
    for w, S in works:
        run, d = S["S3"]["run"], S["S3"]["dir"]
        print(f"\n{w}: S3 run {d}{'' if run.get('complete', True) else '  [INCOMPLETE RUN: aborted=' + str(run.get('aborted')) + ']'}")
        lines = gate_lines(friendliness.of(run, d), wait_s)
        c3, c2, w3, w2 = cost_per_landed(S, "S3"), cost_per_landed(S, "S2"), wall_s(S, "S3"), wall_s(S, "S2")
        lines.append(("PASS" if run.get("complete", True) else "FAIL", "S3 run is complete (no instrument abort)", f"complete={run.get('complete')} aborted={run.get('aborted')}"))
        lines.append(("PASS" if c3 <= c2 else "FAIL", "S3 no worse than S2 on cost per landed passing change",
                      f"S3 ${c3:.3f} against S2 ${c2:.3f} ({100 * (c3 - c2) / c2:+.0f}%; hidden-passing {S['S3']['run']['tasks_hidden_pass']} against {S['S2']['run']['tasks_hidden_pass']})"))
        lines.append(("PASS" if w3 <= w2 else "FAIL", "S3 no worse than S2 on wall-clock to the last landing",
                      f"S3 {w3 / 60:.1f} min against S2 {w2 / 60:.1f} min ({(w3 - w2) / 60:+.1f} min)"))
        for status, what, detail in lines:
            tally[status] += 1
            print(f"  {status:7s} {what}: {detail}")
    verdict = "FAIL" if tally["FAIL"] else "NOT PROVEN (counts not recorded)" if tally["UNKNOWN"] else "PASS"
    print(f"\n0.1.0 gate over {len(works)} workload(s): {verdict} ({tally['PASS']} lines pass, {tally['FAIL']} fail, {tally['UNKNOWN']} not recorded)")


def main(argv: list[str]) -> int:
    drop = set()
    for a in list(argv):
        if a.startswith("--drop="):  # --drop=workload/task-id : a sensitivity check that leaves one pair out (reported as such)
            drop.add(a.removeprefix("--drop=")); argv.remove(a)
    score_as_pass: list[str] = []
    for a in list(argv):
        if a.startswith("--score-as-pass="):
            score_as_pass.append(a.removeprefix("--score-as-pass=")); argv.remove(a)
    overrides: dict[str | None, str] = {}
    wait_s: float | None = None
    for a in list(argv):
        if a.startswith("--s3="):  # --s3=workload=dir, or --s3=dir with one workload
            v = a.removeprefix("--s3=")
            overrides[v.split("=", 1)[0] if "=" in v else None] = v.split("=", 1)[1] if "=" in v else v
            argv.remove(a)
        elif a.startswith("--wait-s="):
            wait_s = float(a.removeprefix("--wait-s=")); argv.remove(a)
    names = [s.split("=", 1)[0] for s in argv]
    if None in overrides:
        if len(names) != 1:
            raise SystemExit("a bare --s3=<dir> needs exactly one workload; use --s3=<workload>=<dir>")
        overrides[names[0]] = overrides.pop(None)
    if set(overrides) - set(names):
        raise SystemExit(f"--s3 names workloads that are not given: {sorted(set(overrides) - set(names))}")
    s3_override = bool(overrides)
    works = [load(s, overrides.get(s.split("=", 1)[0])) for s in argv]
    if s3_override:
        print(f"*** {RERUN_LABEL.upper()} ***\nS3 replaced for {sorted(overrides)}: " + "; ".join(f"{w}={d}" for w, d in overrides.items()) + "\nS0, S2 and S4 are the pilot's, measured earlier on the same tasks; this is not a pre-registered comparison.\n")
    for w, S in works:
        for setup in S.values():
            for tid in [t for t in setup["tasks"] if f"{w}/{t}" in drop]:
                del setup["tasks"][tid]
    if drop:
        print(f"SENSITIVITY: dropped {sorted(drop)}")
    counterfactuals(works, score_as_pass)
    tasks = [(w, tid) for w, S in works for tid in S["S0"]["tasks"]]
    print(f"pooled tasks: {len(tasks)} over {[w for w, _ in works]}; 10,000 paired bootstrap resamples (tasks as the unit), 95% percentile interval\n")
    ratio_rule(works, "R1 primary (A7: the §3 measure): cost per landed passing change, pooled, S3 - S2 (supports if < 0; falsified if the interval is entirely above 0)", "S3", "S2", True)
    r2(works)
    ratio_rule(works, "R4 secondary: cost per landed passing change, pooled, S3 - S4 (reported either way)", "S3", "S4", False)
    for title, what, a, b in RULES:
        print(title)
        diffs = []
        for w, S in works:
            for tid in S["S0"]["tasks"]:
                da, db = value(S[a]["tasks"][tid], what), value(S[b]["tasks"][tid], what)
                diffs.append(da - db)
                print(f"  {w:13s} {tid:24s} {a}={da:8.3f} {b}={db:8.3f} diff={da - db:+8.3f}")
        lo, hi = bootstrap(diffs)
        mean = st.fmean(diffs)
        side = "entirely below 0" if hi < 0 else "entirely above 0" if lo > 0 else "straddles 0"
        print(f"  mean paired difference {mean:+.4f}; 95% interval [{lo:+.4f}, {hi:+.4f}]: {side}\n")
    print("R3 (A7): wall-clock to the last settled task (landed, rejected for good, or abandoned) beside the time to the last landing, per workload (run-level, no interval at one run per setup)")
    for w, S in works:
        for label, fn in (("last settled", settled_s), ("last landing", wall_s)):
            print(f"  {w:13s} {label:13s} " + "  ".join(f"{s}={fn(S, s) / 60:6.1f} min" for s in ["S0", "S2", "S4", "S3"]) + f"   S3-S0={(fn(S, 'S3') - fn(S, 'S0')) / 60:+.1f} min")
    print("\ncost per landed, hidden-passing change (run-level, the protocol's primary measure as a ratio)")
    for w, S in works:
        print(f"  {w:13s} " + "  ".join(f"{s}=${cost_per_landed(S, s):.3f}" for s in ["S0", "S2", "S4", "S3"]))
    gate_section(works, wait_s, bool(s3_override))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
