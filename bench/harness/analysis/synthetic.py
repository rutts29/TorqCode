"""Small synthetic run directories for pilot_rules.py's pooled mode (tests and docs/proof/analysis-pooled/synthetic.txt).

`write_run` writes one run.json with the fields pooled mode reads (and nothing it does not); `write_pooled_example` writes
the three-run example kept under bench/harness/analysis/testdata/pooled-synthetic/ (python3 synthetic.py <dir> regenerates it).
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

GOOD_FRIENDLINESS = {
    "version": 2, "setup": "S3", "fleet": True,
    "blocked_lease_calls": {"longest_s": 12.0, "total_s": 40.0, "calls": 4, "configured_wait_s": 60.0},
    "lease_wait_timeouts": {"sessions_timed_out": 0, "after_lease_wait": 0, "blocked_at_timeout": 0, "tasks": []},
    "rejections": {"total": 1, "naming_a_test": 1, "naming_files_only": 0, "naming_nothing": 0},
    "verifications": {"attempts": 8, "landings": 8, "attempts_per_landing": 1.0, "full_suite_runs": 9, "full_suite_runs_per_attempt": 1.125, "baseline_runs": 1},
    "protocol_turns": {"tasks_started": 8, "calls_total": 28, "per_task_mean": 3.5, "per_task_max": 6, "by_tool": {"land_submit": 8, "lease_acquire": 8}},
    "conflicts": 0, "broken_trunk_events": 0, "regressions": 0,
}


def task(tid: str, cost: float, passed: bool = True, landed: bool = True, ended_s: float | None = 600.0, status: str | None = None) -> dict:
    return {"id": tid, "status": status or ("landed" if landed else "agent_timeout"), "landed": landed, "hidden_pass": passed,
            "cost_computed_usd": cost, "tokens_total": int(cost * 1_000_000), "ended_s": ended_s}


def write_run(d: Path, setup: str, tasks: list[dict], workload: str = "wa", label: str | None = None, test_slots: int | None = 1,
              verify_width: int | None = None, complete: bool = True, aborted: str | None = None, friendliness: dict | None = None,
              lease: dict | None = None, run_s: float = 1000.0, markers: set[str] = frozenset(), lease_mode: str | None = None,
              token_source: str | None = None, token_waits: list[dict] | None = None) -> Path:
    """Write d/run.json, and d/landed-diffs/<task>.diff for each landed task (conflicts.py reads them; a task in `markers` gets a
    conflict marker in its diff). `test_slots`/`verify_width` None leave the key out (a run from before --test-slots)."""
    d.mkdir(parents=True, exist_ok=True)
    cfg: dict = {}
    if test_slots is not None:
        cfg["test_slots"] = test_slots
    if verify_width is not None:
        cfg["verify_width"] = verify_width
    if lease_mode is not None:
        cfg["lease_mode"] = lease_mode
    if token_source is not None:
        cfg["token_source"] = token_source
    run = {"schema_version": 2, "run_id": f"{setup}-{d.name}", "workload": {"name": workload}, "setup": setup, "label": label,
           "complete": complete, "aborted": aborted, "config": cfg, "wall": {"run_s": run_s, **({"token_waits": token_waits} if token_waits else {})},
           "cost_computed_usd": round(sum(t["cost_computed_usd"] for t in tasks), 4), "tasks_hidden_pass": sum(bool(t["hidden_pass"]) for t in tasks),
           "tasks": tasks}
    if setup == "S3":
        run["agent_friendliness"] = friendliness or GOOD_FRIENDLINESS
        changed = sum(bool(t["landed"]) for t in tasks) * 3
        run["lease_compliance"] = lease or {"changed_files": changed, "inside_lease": changed, "share": 1.0, "out_of_lease_rejections": 1, "file_tool_edit_denials": 0}
    (d / "run.json").write_text(json.dumps(run, indent=1))
    (d / "landed-diffs").mkdir(exist_ok=True)
    for t in tasks:
        if t["landed"]:
            body = "+<<<<<<< HEAD\n+x = 1\n+=======\n+x = 2\n+>>>>>>> theirs\n" if t["id"] in markers else "+x = 1\n"
            (d / "landed-diffs" / f"{t['id']}.diff").write_text(f"diff --git a/{t['id']}.py b/{t['id']}.py\n+++ b/{t['id']}.py\n@@ -0,0 +1 @@\n{body}")
    return d / "run.json"


def arm_tasks(rng: random.Random, base: dict[str, float], factor: float, spread: float, skip_pass: set[str] = frozenset(),
              never_lands: set[str] = frozenset()) -> list[dict]:
    """One run of one arm: each task costs base * factor * (1 +- spread); `never_lands` tasks keep their cost and neither land nor pass."""
    out = []
    for i, (tid, c) in enumerate(base.items()):
        cost = round(c * factor * (1 + rng.uniform(-spread, spread)), 4)
        lands = tid not in never_lands
        out.append(task(tid, cost, passed=lands and tid not in skip_pass, landed=lands, ended_s=round(300 + 90 * i + rng.uniform(0, 60), 1)))
    return out


def write_arms(root: Path, workload: str, base: dict[str, float], s3_factor: float, spread: float, runs: int = 3, seed: int = 1,
               s3_never_lands: dict[int, set[str]] | None = None, s3_skip_pass: dict[int, set[str]] | None = None,
               s2_skip_pass: dict[int, set[str]] | None = None, **kw) -> None:
    """root/<workload>/S2-1..S2-<runs> and S3-1..: S2 at cost 1, S3 at s3_factor, noise `spread`; seeded, so the files are reproducible."""
    rng = random.Random(seed)
    for i in range(1, runs + 1):
        write_run(root / workload / f"S2-{i}", "S2", arm_tasks(rng, base, 1.0, spread, (s2_skip_pass or {}).get(i, set())), workload, **kw)
        write_run(root / workload / f"S3-{i}", "S3", arm_tasks(rng, base, s3_factor, spread, (s3_skip_pass or {}).get(i, set()),
                                                               (s3_never_lands or {}).get(i, set())), workload, **kw)


def spec(root: Path, workload: str, runs: int = 3) -> str:
    return f"{workload}={root / workload}:S2=" + "+".join(f"S2-{i}" for i in range(1, runs + 1)) + ",S3=" + "+".join(f"S3-{i}" for i in range(1, runs + 1))


EXAMPLE_BASE = {"wa": {"alpha": 0.30, "bravo": 0.45, "charlie": 0.25, "delta": 0.40},
                "wb": {"echo": 0.35, "foxtrot": 0.50, "golf": 0.28, "hotel": 0.33}}


def write_pooled_example(root: Path) -> list[str]:
    """Two workloads, four tasks each, three runs per arm. S3 costs about 3% more per task; in S3 run 2 `charlie` never lands
    (cost spent, no pass) and in S2 run 3 `golf` fails its hidden tests, so a task's pass counts are 2/3 in one arm."""
    write_arms(root, "wa", EXAMPLE_BASE["wa"], 1.03, 0.06, seed=11, s3_never_lands={2: {"charlie"}})
    write_arms(root, "wb", EXAMPLE_BASE["wb"], 1.03, 0.06, seed=12, s2_skip_pass={3: {"golf"}})
    return [spec(root, "wa"), spec(root, "wb")]


if __name__ == "__main__":
    out = Path(sys.argv[1])
    print("\n".join(write_pooled_example(out)))
