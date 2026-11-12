#!/usr/bin/env python3
"""The protocol's decision rules (docs/benchmark/protocol.md §1, §4) over the measured pilot runs.

  uv run bench/harness/analysis/pilot_rules.py <workload>=<dir with S0,S2,S4,S3 run dirs> ...   e.g. dspy=.work/bench/pilot/dspy:S0,S2-rerun,S4,S3-rerun
  ... --s3=<workload>=<run dir>   replaces that workload's S3 with a rerun (a post-pilot amendment); the output is labelled so,
                                  and the three dirs S0,S2,S4 may be given without the fourth. A bare --s3=<run dir> is allowed with one workload.
  ... --score-as-pass=<workload>/<task>   a labelled counterfactual: S3's result for that task is scored as a hidden pass, its cost kept
                                  (dspy/stream-cancel: the verifier hung on a candidate that passes all 16 hidden tests)
  ... --wait-s=N                  the configured lease wait the 0.1.0 gate checks calls against, when the run's own config is not on disk

Pooled mode (protocol A8 as changed by A9: S2 and S3, three runs each, one test slot, the task as the paired unit):
  uv run bench/harness/analysis/pilot_rules.py <workload>=<base>:S2=<dir>+<dir>+<dir>,S3=<dir>+<dir>+<dir> [<workload>=...] [--allow-unbalanced]
  A run directory entry may be several runs joined by "+", labelled by setup ("S2=a+b+c"), or positional as above (S0,S2,S4,S3 order;
  "-" for a setup not run, so a positional spec can also be "<base>:-,a+b+c,-,d+e+f"). Pooled mode starts when any entry has a "+", a
  label or a "-", or with --pooled (which also accepts one run per arm). It prints the cost bound (S3/S2, A8 item 4 with A9), the
  wall-clock (recorded, not judged), the hidden-pass test and the 0.1.0 gate. It refuses (non-zero exit) arms with different run
  counts (unless --allow-unbalanced), runs of different workloads or task sets in one spec, different test_slots/verify_width inside an arm
  or test_slots between the arms, aborted or incomplete runs, and development reruns mixed with measured runs. --s3, --drop and
  --score-as-pass belong to the single-run analysis and are refused in pooled mode. Specs with one run per setup are unchanged.

Shared leases (2026-11-12, design note docs/design/0.1.0-no-idle-agents.md): the promise on conflicts is that no unresolved
conflict ever reaches trunk and a conflict costs its author a resolve round, so the S3 line "zero conflicts" (which counted
rebase_conflict rejections, the design working under shared leases) is replaced by two checkable lines from conflicts.py: no
landed change carries conflict markers, and no task ends on an unresolved conflict; the conflict rounds themselves (count,
resolved, rework tokens, cost and time) are reported for both arms, not judged. Each S3 run's lease mode is printed, and one
pooled S3 arm of mixed modes is refused.

After the review of 2026-11-12 (reviews/2026-11-12/gate-review.md; the rules are written out for the protocol in
docs/proof/harness-review-fixes/amendment.md):
  - The two conflict lines replace "zero conflicts" only for S3 runs in shared mode. In exclusive mode (and a run whose mode is
    not known) a rebase conflict means two agents changed one leased file, and the old line is judged as before.
  - A task whose session the harness cut for the login (token_cut, status or flag, landed or not) makes the gate refuse to print
    a verdict, naming the run and the task; it is never dropped from the arms. Since 2026-11-12 a start waits until the login
    outlives its whole safety stop, so a cut cannot happen with the host login and there is nothing to wait for with env-file.
  - Only time in which the whole run stalled on the login (a start held and no agent working, login_stall.py) is taken out of
    the times printed; each run's raw time and the size of the adjustment are printed beside.
  - Every pooled run must have one login source (run.json config.token_source; absent is host, the only source before it was
    recorded), printed; a measured (not development-rerun) set on api-key is refused.
  - The conflict-rounds lines compare unlike things between the arms; each arm's definition and what it cannot see is printed
    with them. Reported, never judged.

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

import conflicts  # noqa: E402
import friendliness  # noqa: E402
import login_stall  # noqa: E402

RERUN_LABEL = "post-pilot S3 rerun against pilot S0/S2/S4 (amendment)"
SETUPS = ["S0", "S2", "S4", "S3"]

# The 0.1.0 gate (CLAUDE.md, Status): the agent-friendliness counts of an S3 run against these.
WAIT_TOLERANCE_S = 10.0  # what a blocked call may take past its configured wait. Two parts: fleetd looks at the caller's workspace before it
#   answers a lease call (the out-of-lease advice; internal/api/wscheck.go bounds one look at 5 s), and the session's own hook and MCP overhead
#   around the call (0.8 s on lease_acquire, 2.4 s on lease_wait in the first 0.0.2 run). It was 5.0 until the fake-agent runs of 2026-11-11:
#   one 600 s ticket wait took 605.6 s because that look ran into its 5 s limit while a suite had the box (docs/proof/freeze-checks/, protocol A13)
MAX_SUITES_PER_ATTEMPT = 1.1  # baseline reuse: a rejected attempt is the agent's cost and the rejection lines count it
MAX_TURNS_PER_TASK = 4        # mean MCP calls per task: lease_acquire, workspace_sync, land_submit

RULES = [  # descriptive per-task lines, bootstrapped on the mean paired difference (the decisions are in main(), A7)
    ("R1 descriptive: list-price cost per task, S3 - S2 (not the decision measure; see the ratio above)", "cost", "S3", "S2"),
    ("R2 bootstrap: hidden pass, S3 - S0 (the exact test above decides)", "pass", "S3", "S0"),
    ("R4 descriptive: list-price cost per task, S3 - S4", "cost", "S3", "S4"),
    ("R1 descriptive: tokens per task, S3 - S2", "tokens", "S3", "S2"),
]
ALPHA = 0.05
# report.INSTRUMENT_STATUSES less token_cut: not the agent's result. token_cut is never dropped: the gate refuses the run (refuse_token_cut).
INSTRUMENT = ("harness_error", "token_refused", "rate_limited", "not_started")
TOKEN_SOURCES_MEASURED = ("host", "env-file")  # api-key is for development runs only (run.py refuses it with --label)


def stalled_before(run: dict, t: float) -> float:
    """Seconds before t (from the run's start) in which the whole run stalled on the login: a start held and no agent working
    (login_stall.py). Zero for every run from before 2026-11-12, which waited before starting instead."""
    return login_stall.before(login_stall.of_run(run), t)


def task_end(run: dict, t: dict) -> float | None:
    """A task's ended_s with the stalled login time before it taken out (see stalled_before)."""
    e = t.get("ended_s")
    return None if e is None else e - stalled_before(run, e)


def run_length(run: dict) -> float:
    return run["wall"]["run_s"] - login_stall.total(login_stall.of_run(run))


def token_cuts(run: dict) -> list[str]:
    """The tasks of a run with a session the harness cut for the login: status token_cut, the row's flag (a cut task whose job
    landed afterwards keeps status landed), or an invocation's flag."""
    ts = run.get("tasks") or []
    ts = list(ts.values()) if isinstance(ts, dict) else ts
    return [t["id"] for t in ts if t.get("status") == "token_cut" or t.get("token_cut")
            or any((i or {}).get("token_cut") for i in t.get("invocations") or [])]


def token_source(run: dict) -> str:
    """The run's login source; a run from before the field was recorded used the host's login, the only source then."""
    return (run.get("config") or {}).get("token_source") or "host"


def source_refusals(runs: list[tuple[str, dict]]) -> list[str]:
    """One login source over every compared run (one has expiries and waits, another none: the arms would not be run alike;
    gate review, finding 4), and api-key never in a labelled (measured) run, as run.py refuses it there."""
    bad, sources = [], {}
    for who, run in runs:
        sources.setdefault(token_source(run), []).append(who)
    if len(sources) > 1:
        bad.append("runs with different login sources (run.json config.token_source; absent is host): "
                   + "; ".join(f"{k}: {len(v)} run(s), e.g. {v[0]}" for k, v in sorted(sources.items())))
    labelled = [who for who, run in runs if token_source(run) not in TOKEN_SOURCES_MEASURED and run.get("label")]
    if labelled:
        bad.append(f"a labelled (measured) run on login source api-key, which is for development runs only: {labelled}")
    return bad


def stall_lines(name: str, run: dict, ended: list[float]) -> list[str]:
    """For a run that held any start for the login: its raw last settled time, the adjusted one and the adjustment."""
    waits = (run.get("wall") or {}).get("token_waits") or []
    if not waits:
        return []
    held = sum(b - a for a, b in login_stall._merge([(v["start_s"], v["end_s"]) for v in waits]))
    spans = login_stall.of_run(run)
    raw = max(ended) if ended else run["wall"]["run_s"]
    return [f"{name}: last settled raw {raw / 60:.1f} min, adjusted {(raw - login_stall.before(spans, raw)) / 60:.1f} min: "
            f"{login_stall.total(spans) / 60:.1f} min taken out (no agent working while a start was held for the login); a start was held "
            f"{held / 60:.1f} min in all, the rest overlapped other agents' work and stays in"]


def refuse_token_cut(runs: list[tuple[str, dict]]) -> None:
    """No verdict over a set that holds a token_cut task (who, run.json) pairs. Dropping the task from both arms, as instrument
    failures are, selected on the outcome: only a session long blocked in fleet's lane could be cut (gate review, finding 1)."""
    cut = [f"{who}: task(s) {ids}" for who, run in runs if (ids := token_cuts(run))]
    if cut:
        raise SystemExit("no verdict: a session was cut because the login would have ended under it (token_cut); the gate does not "
                         "drop such a task from the arms, it refuses the set. Rerun the run with a login that outlives every start "
                         "(--token-source env-file):\n  " + "\n  ".join(cut))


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
        if r.get("scoring_incomplete"):
            raise SystemExit(f"{name} {setup}: {paths[setup]} has incomplete scoring ({r['scoring_incomplete'].get('detail')}); "
                             "a cut run is discarded whole and repeated once (protocol A12 item 5)")
        refuse_token_cut([(f"{name} {setup} {paths[setup]}", r)])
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
    ts, run = list(S[setup]["tasks"].values()), S[setup]["run"]
    ends = [task_end(run, t) for t in ts if t.get("landed") and t.get("ended_s") is not None]
    return max(ends) if ends else run_length(run)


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
    run = S[setup]["run"]
    ends = [task_end(run, t) for t in S[setup]["tasks"].values()
            if t.get("ended_s") is not None and t.get("status") not in INSTRUMENT]
    return max(ends) if ends else run_length(run)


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


def gate_lines(b: dict, wait_s: float | None = None, c: dict | None = None) -> list[tuple[str, str, str]]:
    """(PASS | FAIL | UNKNOWN | INFO, what is checked, the numbers) for one S3 run's agent-friendliness block `b` and its conflicts
    block `c` (conflicts.of). UNKNOWN is a count the run did not record: it is neither a pass nor a fail, and it keeps the gate
    from reading as proven. INFO is reported and not judged. The conflict line is the old "zero conflicts" unless `c` says the
    run was in shared mode: in exclusive mode (or an unknown one) a rebase conflict means two agents changed one leased file,
    which the lease exists to prevent, so it still fails. Only under shared leases is a conflict the design working, and the two
    lines of conflict_lines replace it (gate review, finding 3)."""
    bl, to, rj, vf, pt = b["blocked_lease_calls"], b["lease_wait_timeouts"], b["rejections"], b["verifications"], b["protocol_turns"]
    cfg = bl["configured_wait_s"] if wait_s is None else wait_s
    lines = []

    def add(ok: bool | None, what: str, detail: str) -> None:
        lines.append(("UNKNOWN" if ok is None else "PASS" if ok else "FAIL", what, detail))

    ae, tw = bl.get("acquire_extend"), bl.get("ticket_wait")
    if ae is None or tw is None:  # a block from before the split: every lease call had one cap
        add(None if cfg is None else bl["longest_s"] <= cfg + WAIT_TOLERANCE_S, "no blocked lease call longer than the configured wait",
            f"longest {bl['longest_s']} s against {cfg if cfg is not None else 'unknown'} s (+{WAIT_TOLERANCE_S:g} s clock tolerance); {bl['total_s']} s blocked in all, {bl['calls']} calls")
    else:  # lease_acquire/lease_extend against lease_wait; the lease_wait tool against ticket_wait (lease_wait's when unset)
        tcfg = cfg if tw["configured_wait_s"] is None else tw["configured_wait_s"]
        for part, limit, what in ((ae, cfg, "no blocked lease_acquire or lease_extend call longer than the configured lease_wait"),
                                  (tw, tcfg, "no blocked lease_wait call longer than the configured ticket_wait")):
            add(None if limit is None else part["longest_s"] <= limit + WAIT_TOLERANCE_S, what,
                f"longest {part['longest_s']} s against {limit if limit is not None else 'unknown'} s (+{WAIT_TOLERANCE_S:g} s clock tolerance); {part['total_s']} s blocked in all, {part['calls']} calls")
    add(None if to["after_lease_wait"] is None else to["after_lease_wait"] == 0, "zero sessions timed out after a lease wait",
        f"{to['after_lease_wait']} ({to['blocked_at_timeout']} of them blocked on a lease call at the kill; {to['sessions_timed_out']} sessions timed out in all; tasks {to['tasks'] or '-'})")
    add(rj["naming_nothing"] == 0, "zero rejections naming nothing",
        f"{rj['naming_nothing']} of {rj['total']} (a test named {rj['naming_a_test']}, the conflicting landings named {rj.get('naming_conflict_cause', 0)}, files only {rj['naming_files_only']})")
    spa = vf["full_suite_runs_per_attempt"]
    # The first landing after `fleet init` needs one computed baseline whatever the reuse does, so the
    # attainable minimum is (attempts + 1) / attempts; the line allows that plus the 0.1 slack.
    first = (1.0 / vf["attempts"]) if vf.get("attempts") else 0.0
    add(None if spa is None else spa <= MAX_SUITES_PER_ATTEMPT + first, f"full-suite runs per verification attempt <= {MAX_SUITES_PER_ATTEMPT}",
        f"{spa if spa is not None else 'not recorded'} (limit {MAX_SUITES_PER_ATTEMPT + first:.3f} with the one first baseline; {vf['full_suite_runs'] if vf['full_suite_runs'] is not None else '-'} runs over {vf['attempts']} attempts; "
        f"{vf['baseline_runs'] if vf['baseline_runs'] is not None else '-'} baselines; {vf['landings']} landings, {vf['attempts_per_landing']} attempts per landing)")
    mean = pt["per_task_mean"]
    add(None if mean is None else mean <= MAX_TURNS_PER_TASK, f"protocol turns per task <= {MAX_TURNS_PER_TASK}",
        f"mean {mean} MCP calls over {pt['tasks_started']} tasks (max {pt['per_task_max']}); by tool {pt['by_tool']}"
        + (f"; of them in conflict rounds {c['calls_by_tool'] or '{}'}" if c is not None else ""))
    if c is not None and c.get("lease_mode") == "shared":
        lines.extend(conflict_lines(c))
    else:
        add(None if b["conflicts"] is None else b["conflicts"] == 0, "zero conflicts", f"{b['conflicts']}")
        if c is not None:
            lines.append(rounds_line(c))
    add(None if b["broken_trunk_events"] is None else b["broken_trunk_events"] == 0, "zero broken-trunk events", f"{b['broken_trunk_events']}")
    add(None if b["regressions"] is None else b["regressions"] == 0, "zero regressions on final trunk (the guarantees hold)", f"{b['regressions']}")
    return lines


def conflict_lines(c: dict) -> list[tuple[str, str, str]]:
    """The 0.1.0 promise on conflicts, as checkable lines: no landed change carries conflict markers, and no task ends on an
    unresolved conflict. How many conflicts there were, and what resolving them cost, is reported (INFO), not judged: with shared
    leases a conflict is expected, found at landing (or at workspace_sync) and resolved by its author (conflicts.py)."""
    m, un = c["markers"], c["unresolved_at_end"]
    out = []
    if m["missing"]:
        out.append(("UNKNOWN", "no landed change carries conflict markers", f"no landed diff on disk for {m['missing']}"))
    else:
        out.append(("PASS" if m["marker_lines"] == 0 else "FAIL", "no landed change carries conflict markers",
                    f"{m['marker_lines']} marker lines in {m['diffs']} landed diffs{' (' + ', '.join(m['where']) + ')' if m['where'] else ''}"))
    out.append(("PASS" if not un else "FAIL", "no task ends on an unresolved conflict",
                f"{len(un)}" + (": " + "; ".join(f"{u['task']} ({u['why']}, status {u['status']})" for u in un) if un else "")))
    out.append(rounds_line(c))
    return out


def rounds_line(c: dict) -> tuple[str, str, str]:
    rw = c["rework"]
    return ("INFO", "conflict rounds (reported, not judged)",
            f"{c['conflict_rejections']} conflict rejections, {c['sync_rounds']} found at workspace_sync first; {c['rounds_total']} rounds, "
            f"{c['resolved_and_landed']} resolved and landed; rework {rw['tokens_total']:,} tokens, ${rw['cost_usd']:.4f}, {rw['wall_s'] / 60:.1f} min"
            + (f" ({'; '.join(rw['token_basis'])})" if rw["token_basis"] else ""))


def gate_section(works: list[tuple[str, dict]], wait_s: float | None, rerun: bool) -> None:
    """The 0.1.0 gate: S3's agent-friendliness counts against the thresholds, and S3 against S2 on cost per landed passing
    change; wall-clock to the last landing is a reported INFO line, not a verdict (A9). With --s3 the S3 is the rerun, and
    everything above and below says so. One run per setup: the pooled analysis (three runs per arm) is pooled_main."""
    print(f"\n=== 0.1.0 gate{' (' + RERUN_LABEL + ')' if rerun else ' (S3 as measured in the pilot)'} ===")
    tally = {"PASS": 0, "FAIL": 0, "UNKNOWN": 0}
    for w, S in works:
        run, d = S["S3"]["run"], S["S3"]["dir"]
        c = conflicts.of(run, d)
        print(f"\n{w}: S3 run {d} (lease_mode {c['lease_mode']}){'' if run.get('complete', True) else '  [INCOMPLETE RUN: aborted=' + str(run.get('aborted')) + ']'}")
        lines = gate_lines(friendliness.of(run, d), wait_s, c)
        c3, c2, w3, w2 = cost_per_landed(S, "S3"), cost_per_landed(S, "S2"), wall_s(S, "S3"), wall_s(S, "S2")
        lines.append(("PASS" if run.get("complete", True) else "FAIL", "S3 run is complete (no instrument abort)", f"complete={run.get('complete')} aborted={run.get('aborted')}"))
        lines.append(("PASS" if c3 <= c2 else "FAIL", "S3 no worse than S2 on cost per landed passing change",
                      f"S3 ${c3:.3f} against S2 ${c2:.3f} ({100 * (c3 - c2) / c2:+.0f}%; hidden-passing {S['S3']['run']['tasks_hidden_pass']} against {S['S2']['run']['tasks_hidden_pass']})"))
        lines.append(("INFO", "S3 against S2 on wall-clock to the last landing (recorded, not judged: A9)",
                      f"S3 {w3 / 60:.1f} min against S2 {w2 / 60:.1f} min ({(w3 - w2) / 60:+.1f} min)"))
        for status, what, detail in lines:
            if status != "INFO":
                tally[status] += 1
            print(f"  {status:7s} {what}: {detail}")
    verdict = "FAIL" if tally["FAIL"] else "NOT PROVEN (counts not recorded)" if tally["UNKNOWN"] else "PASS"
    print(f"\n0.1.0 gate over {len(works)} workload(s): {verdict} ({tally['PASS']} lines pass, {tally['FAIL']} fail, {tally['UNKNOWN']} not recorded)")


# ------------------------------------------------------------------------------------------------------------------------
# Pooled mode: protocol A8 as changed by A9. S2 and S3, several runs per arm, one test slot, the task as the paired unit.
# Everything above is the single-run analysis and is unchanged; main() sends a spec here only when it names several runs.
# ------------------------------------------------------------------------------------------------------------------------

COST_BOUND = 0.05          # A10: cost per landed passing change at most 5% above S2's, read on the 95% interval
DEV_LABEL = "development-rerun"
POOLED_ARMS = ("S2", "S3")


def is_pooled_spec(spec: str) -> bool:
    """A spec is pooled when an entry joins runs with '+', carries a setup label ('S2=...') or is '-' (a setup not run)."""
    rest = spec.split("=", 1)[1] if "=" in spec else ""
    if ":" not in rest:
        return False
    return any("+" in e or e == "-" or (e[:2] in SETUPS and e[2:3] == "=") for e in rest.split(":", 1)[1].split(","))


def parse_pooled_spec(spec: str) -> tuple[str, dict[str, list[Path]]]:
    """name=base:entries -> (name, {setup: [run dirs]}). Entries are positional in SETUPS order ("-" skips one) or all labelled."""
    name, rest = spec.split("=", 1)
    if ":" not in rest:
        raise SystemExit(f"{spec}: want <workload>=<base>:<entries>")
    base, dirs = rest.split(":", 1)
    entries = dirs.split(",")
    labelled = [e[:2] in SETUPS and e[2:3] == "=" for e in entries]
    if any(labelled) and not all(labelled):
        raise SystemExit(f"{name}: entries are either all labelled (S2=a+b,S3=c+d) or all positional ({','.join(SETUPS)} order), not both")
    groups: dict[str, list[Path]] = {}
    for i, e in enumerate(entries):
        if all(labelled):
            setup, e = e[:2], e[3:]
        elif i < len(SETUPS):
            setup = SETUPS[i]
        else:
            raise SystemExit(f"{name}: more than {len(SETUPS)} positional entries")
        if e == "-":
            continue
        if setup in groups:
            raise SystemExit(f"{name}: {setup} is given twice")
        parts = e.split("+")
        if not all(parts):
            raise SystemExit(f"{name}: {setup}: an empty run directory in '{e}'")
        groups[setup] = [Path(base) / d for d in parts]
    return name, groups


def load_pooled(spec: str) -> tuple[str, dict[str, list[dict]], list[str]]:
    name, groups = parse_pooled_spec(spec)
    for setup in POOLED_ARMS:
        if setup not in groups:
            raise SystemExit(f"{name}: pooled mode needs {setup} runs (S2 and S3 are the arms; S0 and S4 are not analysed here)")
    arms: dict[str, list[dict]] = {}
    for setup in POOLED_ARMS:
        arms[setup] = []
        for d in groups[setup]:
            f = d / "run.json"
            if not f.is_file():
                raise SystemExit(f"{name}: {setup}: no run.json in {d}")
            r = json.loads(f.read_text())
            ts = r["tasks"]
            ts = list(ts.values()) if isinstance(ts, dict) else ts
            arms[setup].append({"run": r, "tasks": {t["id"]: t for t in ts}, "dir": d})
    return name, arms, sorted(set(groups) - set(POOLED_ARMS))


def effective_config(setup: str, run: dict) -> tuple[int, int | None]:
    """(test_slots, verify_width). Runs from before --test-slots have neither: one slot. S3's verify_width defaults to the slots."""
    cfg = run.get("config") or {}
    slots = cfg.get("test_slots") or 1
    return slots, ((cfg.get("verify_width") or slots) if setup == "S3" else None)


def validate_pooled(works: list[tuple[str, dict[str, list[dict]]]], allow_unbalanced: bool) -> list[str]:
    """Refuse (SystemExit) what cannot be pooled; return the notes for what was left out (instrument failures)."""
    bad: list[str] = []
    names = [w for w, _ in works]
    if len(set(names)) != len(names):
        bad.append(f"workload names given twice: {sorted({n for n in names if names.count(n) > 1})}; their tasks would be merged")
    seen_dirs: dict[Path, str] = {}
    labels: dict[str | None, list[str]] = {}
    counts: dict[int, list[str]] = {}
    for w, arms in works:
        for setup, runs in arms.items():
            counts.setdefault(len(runs), []).append(f"{w} {setup}")
            for x in runs:
                r, d = x["run"], x["dir"]
                if r.get("setup") not in (None, setup):
                    bad.append(f"{w}: {d} is a {r.get('setup')} run given as {setup}")
                if r.get("scoring_incomplete"):
                    bad.append(f"{w}: {d} has incomplete scoring ({r['scoring_incomplete'].get('detail')}); a cut run is discarded whole and repeated once (protocol A12 item 5)")
                elif not r.get("complete", True) or r.get("aborted"):
                    bad.append(f"{w}: {d} is not a complete run (complete={r.get('complete')} aborted={r.get('aborted')}); an aborted run is not used (protocol §3)")
                key = d.resolve()
                if key in seen_dirs:
                    bad.append(f"{w}: {d} is given twice ({seen_dirs[key]} and {w} {setup})")
                seen_dirs[key] = f"{w} {setup}"
                labels.setdefault(r.get("label"), []).append(f"{w} {setup} {d}")
        everyone = [x for runs in arms.values() for x in runs]
        wl_names = {(x["run"].get("workload") or {}).get("name") for x in everyone}
        if len(wl_names) > 1:
            bad.append(f"{w}: runs of different workloads in one spec: {sorted(map(str, wl_names))}")
        ids = {frozenset(x["tasks"]) for x in everyone}
        if len(ids) > 1:
            union, common = set().union(*ids), set.intersection(*map(set, ids))
            bad.append(f"{w}: the runs do not all have the same tasks (differ on {sorted(union - common)})")
        for setup, runs in arms.items():
            cfgs = {effective_config(setup, x["run"]) for x in runs}
            if len(cfgs) > 1:
                bad.append(f"{w} {setup}: runs with different (test_slots, verify_width) in one arm: {sorted(map(str, cfgs))}")
        modes = {conflicts.lease_mode(x["run"], x["dir"]) for x in arms.get("S3", [])}
        if len(modes) > 1:
            bad.append(f"{w} S3: runs with different lease modes in one arm: {sorted(map(str, modes))} (run.json config.lease_mode, "
                       "else fleet-repo/.fleet/config.json; a config without the key is exclusive)")
        slots = {effective_config(s, x["run"])[0] for s, runs in arms.items() for x in runs}
        if len(slots) > 1:
            bad.append(f"{w}: S2 and S3 ran with different test_slots {sorted(slots)}; the comparison needs equal test resources (A9)")
    every_mode = {conflicts.lease_mode(x["run"], x["dir"]) for _, arms in works for x in arms.get("S3", [])}
    if len(every_mode) > 1:
        bad.append(f"S3 runs with different lease modes across workloads: {sorted(map(str, every_mode))}; one pooled S3 arm is one design")
    if len(labels) > 1:
        bad.append("development reruns mixed with measured runs (run.json label): " + "; ".join(f"label={k!r}: {len(v)} run(s), e.g. {v[0]}" for k, v in labels.items()))
    bad += source_refusals([(f"{w} {setup} {x['dir']}", x["run"]) for w, arms in works for setup, runs in arms.items() for x in runs])
    if len(counts) > 1 and not allow_unbalanced:
        bad.append("arms with different numbers of runs (" + "; ".join(f"{k}: {', '.join(v)}" for k, v in sorted(counts.items())) + "); give --allow-unbalanced to pool them anyway")
    if bad:
        raise SystemExit("pooled analysis refused:\n  " + "\n  ".join(bad))
    refuse_token_cut([(f"{w} {setup} {x['dir']}", x["run"]) for w, arms in works for setup, runs in arms.items() for x in runs])
    notes = []
    for w, arms in works:  # instrument failures are not the agent's result (protocol §3): the task leaves the denominator in every run
        out = sorted({tid for runs in arms.values() for x in runs for tid, t in x["tasks"].items() if t.get("status") in INSTRUMENT})
        if out:
            for runs in arms.values():
                for x in runs:
                    for tid in out:
                        x["tasks"].pop(tid, None)
            notes.append(f"{w}: left out for an instrument failure in at least one run (protocol §3): {out}")
        if not next(iter(arms.values()))[0]["tasks"]:
            raise SystemExit(f"{w}: every task is an instrument failure; nothing to analyse")
    return notes


def run_cost_passes(x: dict) -> tuple[float, int, int, int]:
    """(cost, hidden passes, landed, tasks) of one run, from its task records: the same basis as the pooled figure."""
    ts = list(x["tasks"].values())
    return (sum(t["cost_computed_usd"] for t in ts), sum(bool(t.get("hidden_pass")) for t in ts),
            sum(bool(t.get("landed")) for t in ts), len(ts))


def task_pair(runs: list[dict], tid: str) -> tuple[float, float]:
    """A task's value in an arm: (mean cost, mean hidden-pass indicator) over the arm's runs. A run in which the task did not land a
    passing change contributes its cost (spent) and a 0, exactly as the single-run analysis does."""
    return (st.fmean(x["tasks"][tid]["cost_computed_usd"] for x in runs),
            st.fmean(1.0 if x["tasks"][tid].get("hidden_pass") else 0.0 for x in runs))


def _interval(values: list[float], n: int) -> tuple[float, float]:
    v = sorted(values)
    return v[int(0.025 * n)], v[int(0.975 * n) - 1]


def ratio_quotient(pairs: list[tuple[tuple[float, float], tuple[float, float]]], n: int = 10_000, seed: int = 20261108) -> tuple[float, float, float]:
    """(point, lo, hi) of pooled_ratio(a) / pooled_ratio(b) over tasks, each pair (a's (cost, pass), b's (cost, pass)). The same
    resampling as ratio_difference (tasks are the unit, the same seed and indexing); the statistic is the quotient the bound is on."""
    def quot(idx: list[int]) -> float:
        ra, rb = pooled_ratio([pairs[i][0] for i in idx]), pooled_ratio([pairs[i][1] for i in idx])
        return ra / rb if rb else (math.inf if ra else 1.0)
    rng = random.Random(seed)
    k = len(pairs)
    point = quot(list(range(k)))
    lo, hi = _interval([quot([rng.randrange(k) for _ in range(k)]) for _ in range(n)], n)
    return point, lo, hi


def bound_verdict(point: float, lo: float, hi: float, bound: float = COST_BOUND) -> tuple[str, str]:
    """A10. (word, note). The bound is one-sided and read on the interval, not on the point estimate: fleet may cost at most
    `bound` more than S2 per landed passing change. It holds only when the whole 95% interval is at or below 1+bound, fails
    only when the whole interval is above it, and otherwise the run is too small to say. Cheaper is never a failure."""
    if lo > 1 + bound:
        return "fails", "S3 dearer than S2 by more than the bound: the whole interval is above it"
    if hi <= 1 + bound:
        return "holds", "the whole interval is at or below the bound" + ("; S3 is cheaper than S2, interval entirely below 1" if hi < 1 else "")
    return "not shown at this size", "the interval reaches above the bound"


def makespan(units: list[dict], idx: list[int], arm: str, fallback: dict) -> float:
    """Time to the last settled task of an arm over the tasks `idx`: per run the latest end among them, the mean over the arm's runs,
    summed over the workloads present (a workload is one machine's run; the pooled figure is their total)."""
    by_w: dict[str, list[int]] = {}
    for i in idx:
        by_w.setdefault(units[i]["w"], []).append(i)
    total = 0.0
    for w, ids in by_w.items():
        runs = []
        for j in range(len(units[ids[0]]["ends"][arm])):
            ends = [e for i in ids if (e := units[i]["ends"][arm][j]) is not None]
            runs.append(max(ends) if ends else fallback[(w, arm)][j])
        total += st.fmean(runs)
    return total


def makespan_ratio(units: list[dict], fallback: dict, n: int = 10_000, seed: int = 20261108) -> tuple[float, float, float]:
    """(point, lo, hi) of S3's over S2's time to the last settled task. The interval resamples tasks (the seed and indexing of the cost
    bound) and recomputes each arm's latest end over the resampled tasks, so it describes the sensitivity of the latest finish to which
    tasks are in the set. Descriptive: A9 gives it no verdict."""
    def quot(idx: list[int]) -> float:
        a, b = makespan(units, idx, "S3", fallback), makespan(units, idx, "S2", fallback)
        return a / b if b else 1.0
    rng = random.Random(seed)
    k = len(units)
    point = quot(list(range(k)))
    lo, hi = _interval([quot([rng.randrange(k) for _ in range(k)]) for _ in range(n)], n)
    return point, lo, hi


def majority(passes: list[bool]) -> bool:
    """A task passes in an arm when it passes in a strict majority of that arm's runs (a tie, possible only with an even number of
    runs under --allow-unbalanced, is not a pass)."""
    return 2 * sum(passes) > len(passes)


def lease_line(run: dict) -> tuple[str, str, str]:
    """Nothing landed outside a lease, read from run.json's lease_compliance (S3 runs): every changed file of a landed change was
    inside the lease its agent held. Out-of-lease attempts the fence refused are the guarantee working and are shown, not failed.
    The counts are fleet_metrics._lease_compliance's (fleet_metrics.py:93-113): landed jobs only, hot union-merged paths excluded."""
    lc = run.get("lease_compliance")
    what = "nothing landed outside a lease"
    if not lc or lc.get("changed_files") is None or lc.get("inside_lease") is None:
        return "UNKNOWN", what, "lease_compliance not recorded in run.json"
    ok = lc["inside_lease"] == lc["changed_files"]
    return ("PASS" if ok else "FAIL"), what, (f"{lc['inside_lease']} of {lc['changed_files']} changed files inside a lease; "
                                                f"{lc.get('out_of_lease_rejections', '-')} out-of-lease attempts refused at the fence")


def pooled_main(specs: list[str], wait_s: float | None, allow_unbalanced: bool) -> int:
    loaded = [load_pooled(s) for s in specs]
    works = [(w, arms) for w, arms, _ in loaded]
    ignored = sorted({f"{w}: {s}" for w, _, ig in loaded for s in ig})
    notes = validate_pooled(works, allow_unbalanced)
    labels = {x["run"].get("label") for _, arms in works for runs in arms.values() for x in runs}
    dev = DEV_LABEL in labels
    ks = {s: sorted({len(arms[s]) for _, arms in works}) for s in POOLED_ARMS}
    cfgs = {s: sorted({effective_config(s, x["run"]) for _, arms in works for x in arms[s]}) for s in POOLED_ARMS}
    tasks = [(w, tid) for w, arms in works for tid in arms["S3"][0]["tasks"]]
    print("=== POOLED ANALYSIS (protocol A8 as changed by A9): S3 against S2, the task as the paired unit ===")
    if dev:
        print("*** DEVELOPMENT RERUN (A7 item 7): in-sample; not the pre-registered measured run, never pooled with measured runs ***")
    print(f"workloads {[w for w, _ in works]}; {len(tasks)} tasks; runs per arm: S2 {ks['S2']}, S3 {ks['S3']}"
          + ("  [UNBALANCED, --allow-unbalanced]" if allow_unbalanced and (len(ks['S2']) > 1 or len(ks['S3']) > 1 or ks['S2'] != ks['S3']) else "")
          + f"; test_slots {sorted({c[0] for v in cfgs.values() for c in v})}, S3 verify_width {sorted({c[1] for c in cfgs['S3']})}"
          + f"; S3 lease_mode {sorted({str(conflicts.lease_mode(x['run'], x['dir'])) for _, arms in works for x in arms['S3']})}"
          + f"; login source {sorted({token_source(x['run']) for _, arms in works for runs in arms.values() for x in runs})}")
    for line in notes + [f"{i} is given but not analysed in pooled mode (S0 and S4 are not part of the 0.1.0 comparison)" for i in ignored]:
        print(f"NOTE {line}")

    # ---- cost per landed passing change
    print("\n-- Cost per landed passing change (§3): the cost of every task of a run, including tasks that never landed, over the run's hidden passes")
    print("   Each run's own figure (cost / max(1, passes)); a task that did not land a passing change keeps its cost and adds no pass.")
    for w, arms in works:
        for setup in POOLED_ARMS:
            for i, x in enumerate(arms[setup], 1):
                c, p, lnd, n = run_cost_passes(x)
                print(f"  {w:13s} {setup} run {i} {str(x['dir']):60s} ${c:7.4f} for {p} hidden passes ({lnd} landed) of {n} tasks = ${c / max(1, p):.4f} per passing change")
    units3 = {}
    for w, arms in works:
        for tid in arms["S3"][0]["tasks"]:
            units3[(w, tid)] = (task_pair(arms["S3"], tid), task_pair(arms["S2"], tid))
    pairs_all = list(units3.values())

    def arm_line(pairs: list, which: int, runs: int) -> str:
        ps = [p[which] for p in pairs]
        return f"${pooled_ratio(ps):.4f} (cost {sum(c for c, _ in ps):.4f}, {sum(p for _, p in ps):.2f} passes, as means over {runs} run(s))"

    print("\n   Pooled (a task's value in an arm is its mean over the arm's runs; the ratio of the means is the pooled ratio): the gate reads this one.")
    per_run_means = {s: st.fmean(run_cost_passes(x)[0] / max(1, run_cost_passes(x)[1]) for _, arms in works for x in arms[s]) for s in POOLED_ARMS}
    print(f"   Descriptive, not read by the gate: mean of the per-run figures above: S2 ${per_run_means['S2']:.4f}, S3 ${per_run_means['S3']:.4f}. "
          "A mean of ratios is not a ratio of sums: it weights a run with fewer passes more, so it differs from the pooled ratio even when the arms are balanced.")
    print(f"\n-- Cost bound (A10): S3/S2 at most +{COST_BOUND:.0%}, read on the interval; paired bootstrap, 10,000 resamples of tasks, 95% percentile interval")
    point, lo, hi = ratio_quotient(pairs_all)
    word, side = bound_verdict(point, lo, hi)
    print(f"  pooled ({len(pairs_all)} tasks): S3 {arm_line(pairs_all, 0, max(ks['S3']))}")
    print(f"                       S2 {arm_line(pairs_all, 1, max(ks['S2']))}")
    print(f"  S3/S2 = {point:.4f} ({point - 1:+.1%}); 95% interval [{lo:.4f}, {hi:.4f}]; the bound is {1 + COST_BOUND:.2f}")
    print(f"  verdict: cost bound {word.upper()}" + (f" ({side})" if side else ""))
    for w, arms in works:
        wp = [v for (ww, _), v in units3.items() if ww == w]
        p1, l1, h1 = ratio_quotient(wp)
        wword, wside = bound_verdict(p1, l1, h1)
        print(f"  {w:13s} ({len(wp)} tasks, too few to decide alone): S3/S2 = {p1:.4f} ({p1 - 1:+.1%}) [{l1:.4f}, {h1:.4f}] -> {wword}" + (f" ({wside.split(':')[0]})" if wside else ""))
    print("  per task (mean over runs; passes = runs with a hidden pass / runs):")
    for (w, tid), (a3, a2) in units3.items():
        k3, k2 = len(dict(works)[w]["S3"]), len(dict(works)[w]["S2"])
        n3 = sum(bool(x["tasks"][tid].get("hidden_pass")) for x in dict(works)[w]["S3"])
        n2 = sum(bool(x["tasks"][tid].get("hidden_pass")) for x in dict(works)[w]["S2"])
        print(f"    {w:13s} {tid:26s} S3 ${a3[0]:.3f} {n3}/{k3}   S2 ${a2[0]:.3f} {n2}/{k2}   cost S3-S2 {a3[0] - a2[0]:+.3f}")

    # ---- wall-clock: recorded, not judged
    print("\n-- Wall-clock: time to the last settled task (landed, rejected for good, or abandoned), recorded, not judged (A9)")
    units, fallback = [], {}
    for w, arms in works:
        for setup in POOLED_ARMS:
            fallback[(w, setup)] = [run_length(x["run"]) for x in arms[setup]]
        for tid in arms["S3"][0]["tasks"]:
            units.append({"w": w, "ends": {s: [task_end(x["run"], x["tasks"][tid]) for x in arms[s]] for s in POOLED_ARMS}})
    for w, arms in works:
        for setup in POOLED_ARMS:
            print(f"  {w:13s} {setup} " + "  ".join(f"run {i}: {settled_s({'r': x}, 'r') / 60:6.1f} min" for i, x in enumerate(arms[setup], 1))
                  + f"   mean {st.fmean(settled_s({'r': x}, 'r') for x in arms[setup]) / 60:6.1f} min")
    held_any = False
    for w, arms in works:
        for s in POOLED_ARMS:
            for i, x in enumerate(arms[s], 1):
                ends = [t["ended_s"] for t in x["tasks"].values() if t.get("ended_s") is not None and t.get("status") not in INSTRUMENT]
                for line in stall_lines(f"{w:13s} {s} run {i}", x["run"], ends):
                    held_any = True
                    print(f"  {line}")
    if not held_any:
        print("  no run held an agent start for the login: the times above are the raw times, no adjustment")
    wp, wl, wh = makespan_ratio(units, fallback)
    t3, t2 = makespan(units, list(range(len(units))), "S3", fallback), makespan(units, list(range(len(units))), "S2", fallback)
    print(f"  pooled (sum over workloads of the mean over runs): S3 {t3 / 60:.1f} min, S2 {t2 / 60:.1f} min; S3/S2 = {wp:.3f}; 95% interval [{wl:.3f}, {wh:.3f}]")
    for w, _ in works:
        u = [x for x in units if x["w"] == w]
        fb = {k: v for k, v in fallback.items() if k[0] == w}
        p1, l1, h1 = makespan_ratio(u, fb)
        print(f"  {w:13s} S3/S2 = {p1:.3f}; 95% interval [{l1:.3f}, {h1:.3f}]")
    print("  The interval resamples tasks (10,000, the cost bound's seed) and recomputes each arm's latest end over the resampled tasks;")
    print("  it shows how much the latest finish depends on which tasks are in the set. No verdict: recorded, not judged (A9).")

    # ---- hidden passes
    print("\n-- Hidden passes: a task passes in an arm when it passes in a majority of that arm's runs; exact paired test (McNemar), S2 against S3")
    for w, arms in works:
        for setup in POOLED_ARMS:
            print(f"  {w:13s} {setup} hidden passes per run: " + ", ".join(f"{run_cost_passes(x)[1]}/{run_cost_passes(x)[3]}" for x in arms[setup]))
    maj = {s: {(w, tid): majority([bool(x["tasks"][tid].get("hidden_pass")) for x in arms[s]]) for w, arms in works for tid in arms["S3"][0]["tasks"]} for s in POOLED_ARMS}
    s2_only = sum(maj["S2"][k] and not maj["S3"][k] for k in maj["S2"])
    s3_only = sum(maj["S3"][k] and not maj["S2"][k] for k in maj["S2"])
    one, two = mcnemar_exact(s2_only, s3_only)
    n2, n3 = sum(maj["S2"].values()), sum(maj["S3"].values())
    print(f"  by majority: S2 passed {n2}, S3 passed {n3} of {len(tasks)} tasks; S2-only passes {s2_only}, S3-only passes {s3_only}")
    print(f"  exact p, S2 better than S3, one-sided: {one:.4f}; two-sided: {two:.4f}")
    fewer = n2 - n3
    print(f"  A7(2)'s reading, for reference (S3 passes two or more fewer and the two-sided p < {ALPHA}): "
          f"{'FIRES' if fewer >= 2 and two < ALPHA else 'does not fire'}; hidden passes are printed beside the cost bound and are not a line of the gate")

    # ---- conflict rounds, both arms: reported, not judged
    print("\n-- Conflict rounds, both arms (reported, not judged; NOT like for like): a conflict costs its author a resolve round; S2 finds it at the "
          "lane's rebase after the session, S3 at landing (rebase_conflict) or at the agent's own workspace_sync. What a round is in each arm:")
    for s_ in POOLED_ARMS:
        print(f"   {s_}: {conflicts.ROUND_DEFINITIONS[s_]}")
    arm_c = {s: [] for s in POOLED_ARMS}
    for w, arms in works:
        for setup in POOLED_ARMS:
            for i, x in enumerate(arms[setup], 1):
                c = conflicts.of(x["run"], x["dir"])
                arm_c[setup].append(c)
                rw = c["rework"]
                print(f"  {w:13s} {setup} run {i}: {c['conflict_rejections']} rejections, {c['sync_rounds']} at sync; {c['resolved_and_landed']} of {c['rounds_total']} rounds "
                      f"resolved and landed; rework {rw['tokens_total']:,} tokens ${rw['cost_usd']:.4f} {rw['wall_s'] / 60:.1f} min; unresolved {len(c['unresolved_at_end'])}")
    ct = {s: conflicts.totals(arm_c[s]) for s in POOLED_ARMS}
    for s in POOLED_ARMS:
        t = ct[s]
        print(f"  {s} over {t['runs']} runs: {t['rounds_total']} rounds ({t['conflict_rejections']} rejections, {t['sync_rounds']} at sync), "
              f"{t['resolved_and_landed']} resolved and landed, {t['unresolved']} unresolved; rework {t['tokens_total']:,} tokens, ${t['cost_usd']:.4f}, {t['wall_s'] / 60:.1f} min")

    # ---- the gate
    print(f"\n=== 0.1.0 gate{' (DEVELOPMENT RERUN, in-sample)' if dev else ''} ===")
    tally = {"PASS": 0, "FAIL": 0, "UNKNOWN": 0, "NOT SHOWN": 0}
    failing: list[str] = []

    def emit(who: str, status: str, what: str, detail: str) -> None:
        tally[status] += 1
        print(f"  {status:9s} {what}: {detail}")
        if status != "PASS":
            failing.append(f"{who}: {status} {what}")

    for w, arms in works:
        for i, x in enumerate(arms["S3"], 1):
            who = f"{w} S3 run {i}"
            c = conflicts.of(x["run"], x["dir"])
            print(f"\n{who}: {x['dir']} (lease_mode {c['lease_mode']})")
            for status, what, detail in gate_lines(friendliness.of(x["run"], x["dir"]), wait_s, c) + [lease_line(x["run"])]:
                if status == "INFO":
                    print(f"  {status:9s} {what}: {detail}")
                else:
                    emit(who, status, what, detail)
    cfg_ok = cfgs["S2"] == [(1, None)] and cfgs["S3"] == [(1, 1)]
    print("\nthe comparison")
    emit("comparison", "PASS" if cfg_ok else "FAIL", "gate arms: one test slot, S3 at verify_width 1 (A9)", f"S2 test_slots {sorted({c[0] for c in cfgs['S2']})}; S3 test_slots {sorted({c[0] for c in cfgs['S3']})}, verify_width {sorted({c[1] for c in cfgs['S3']})}")
    status = {"holds": "PASS", "fails": "FAIL"}.get(word, "NOT SHOWN")
    emit("comparison", status, f"cost bound S3/S2 at most +{COST_BOUND:.0%} on cost per landed passing change (pooled, whole interval)",
         f"{point:.4f}, interval [{lo:.4f}, {hi:.4f}]: {word}")
    print(f"  {'INFO':9s} S3 against S2 on time to the last settled task (recorded, not judged: A9): S3/S2 = {wp:.3f}, interval [{wl:.3f}, {wh:.3f}]")
    r3, r2 = max(1, ct["S3"]["runs"]), max(1, ct["S2"]["runs"])
    print(f"  {'INFO':9s} conflict rounds per run, S3 beside S2 (NOT like for like: each arm counts a different thing, see the notes; reported, "
          f"not judged): S3 {ct['S3']['rounds_total'] / r3:.2f} ({ct['S3']['rejection_rounds'] / r3:.2f} from a rejection, {ct['S3']['sync_rounds'] / r3:.2f} "
          f"found at workspace_sync; {ct['S3']['resolved_and_landed']} of {ct['S3']['rounds_total']} resolved and landed, ${ct['S3']['cost_usd']:.4f} rework), "
          f"S2 {ct['S2']['rounds_total'] / r2:.2f} (all from a rejection; {ct['S2']['resolved_and_landed']} of {ct['S2']['rounds_total']}, ${ct['S2']['cost_usd']:.4f} rework)")
    for s_ in ("S3", "S2"):
        print(f"  {'':9s}   note, {s_}'s round: {conflicts.ROUND_DEFINITIONS[s_]}")
    if failing:
        print("\nlines not passing:")
        for f in failing:
            print(f"  {f}")
    if tally["FAIL"]:
        verdict = "FAIL"
    elif tally["UNKNOWN"]:
        verdict = "NOT PROVEN (counts not recorded)" + ("; cost bound not shown at this size" if tally["NOT SHOWN"] else "")
    elif tally["NOT SHOWN"]:
        verdict = "guarantees hold; cost bound not shown at this size"
    else:
        verdict = "PASS"
    print(f"\n0.1.0 gate over {len(works)} workload(s), {sum(len(a['S3']) for _, a in works)} S3 run(s): {verdict} "
          f"({tally['PASS']} lines pass, {tally['FAIL']} fail, {tally['UNKNOWN']} not recorded, {tally['NOT SHOWN']} not shown at this size)")
    return 0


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
    allow_unbalanced, force_pooled = "--allow-unbalanced" in argv, "--pooled" in argv
    argv[:] = [a for a in argv if a not in ("--allow-unbalanced", "--pooled")]
    if force_pooled or any(is_pooled_spec(s) for s in argv):
        if drop or score_as_pass or overrides:
            raise SystemExit("pooled mode: --drop, --score-as-pass and --s3 belong to the single-run analysis; give every S3 run in the spec")
        return pooled_main(argv, wait_s, allow_unbalanced)
    if allow_unbalanced:
        raise SystemExit("--allow-unbalanced applies to pooled specs (several runs per setup, joined with '+')")
    names = [s.split("=", 1)[0] for s in argv]
    if None in overrides:
        if len(names) != 1:
            raise SystemExit("a bare --s3=<dir> needs exactly one workload; use --s3=<workload>=<dir>")
        overrides[names[0]] = overrides.pop(None)
    if set(overrides) - set(names):
        raise SystemExit(f"--s3 names workloads that are not given: {sorted(set(overrides) - set(names))}")
    s3_override = bool(overrides)
    works = [load(s, overrides.get(s.split("=", 1)[0])) for s in argv]
    bad = source_refusals([(f"{w} {setup} {S[setup]['dir']}", S[setup]["run"]) for w, S in works for setup in SETUPS])
    if bad:
        raise SystemExit("analysis refused:\n  " + "\n  ".join(bad))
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
        for s in SETUPS:
            ends = [t["ended_s"] for t in S[s]["tasks"].values() if t.get("ended_s") is not None and t.get("status") not in INSTRUMENT]
            for line in stall_lines(f"{w:13s} {s}", S[s]["run"], ends):
                print(f"  {line}")
    print("\ncost per landed, hidden-passing change (run-level, the protocol's primary measure as a ratio)")
    for w, S in works:
        print(f"  {w:13s} " + "  ".join(f"{s}=${cost_per_landed(S, s):.3f}" for s in ["S0", "S2", "S4", "S3"]))
    gate_section(works, wait_s, bool(s3_override))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
