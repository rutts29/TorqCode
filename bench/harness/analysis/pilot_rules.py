#!/usr/bin/env python3
"""The protocol's decision rules (docs/benchmark/protocol.md §1, §4) over the measured pilot runs.

  uv run bench/harness/analysis/pilot_rules.py <workload>=<dir with S0,S2,S4,S3 run dirs> ...   e.g. dspy=.work/bench/pilot/dspy:S0,S2-rerun,S4,S3-rerun

Unit: the task, paired across setups. Interval: paired bootstrap, 10,000 resamples of the pooled tasks with
replacement, percentile 95% interval of the mean paired difference. Per-task differences are printed beside every
aggregate. A task that never landed in a setup keeps its tokens (they were spent) and counts as hidden FAIL.
"""
from __future__ import annotations

import json
import random
import statistics as st
import sys
from pathlib import Path

RULES = [
    ("R1 primary: list-price cost per task, S3 - S2 (supports if < 0)", "cost", "S3", "S2"),
    ("R2 guard: hidden pass, S3 - S0 (falsified if S3 passes 2+ fewer and interval excludes 0)", "pass", "S3", "S0"),
    ("R4 secondary: list-price cost per task, S3 - S4 (reported either way)", "cost", "S3", "S4"),
    ("R1 descriptive: tokens per task, S3 - S2", "tokens", "S3", "S2"),
]


def load(spec: str) -> tuple[str, dict[str, dict]]:
    name, rest = spec.split("=", 1)
    base, dirs = rest.split(":", 1)
    out = {}
    for setup, d in zip(["S0", "S2", "S4", "S3"], dirs.split(",")):
        r = json.loads((Path(base) / d / "run.json").read_text())
        ts = r["tasks"]
        ts = list(ts.values()) if isinstance(ts, dict) else ts
        out[setup] = {"run": r, "tasks": {t["id"]: t for t in ts}}
    return name, out


def value(t: dict, what: str) -> float:
    if what == "cost":
        return t["cost_computed_usd"]
    if what == "tokens":
        return t["tokens_total"]
    return 1.0 if t["hidden_pass"] else 0.0


def bootstrap(diffs: list[float], n: int = 10_000, seed: int = 20261108) -> tuple[float, float]:
    rng = random.Random(seed)
    k = len(diffs)
    means = sorted(st.fmean(rng.choices(diffs, k=k)) for _ in range(n))
    return means[int(0.025 * n)], means[int(0.975 * n) - 1]


def main(argv: list[str]) -> int:
    drop = set()
    for a in list(argv):
        if a.startswith("--drop="):  # --drop=workload/task-id : a sensitivity check that leaves one pair out (reported as such)
            drop.add(a.removeprefix("--drop=")); argv.remove(a)
    works = [load(s) for s in argv]
    for w, S in works:
        for setup in S.values():
            for tid in [t for t in setup["tasks"] if f"{w}/{t}" in drop]:
                del setup["tasks"][tid]
    if drop:
        print(f"SENSITIVITY: dropped {sorted(drop)}")
    tasks = [(w, tid) for w, S in works for tid in S["S0"]["tasks"]]
    print(f"pooled tasks: {len(tasks)} over {[w for w, _ in works]}; 10,000 paired bootstrap resamples, 95% percentile interval\n")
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
    print("R3: wall-clock to the last landing, S3 against S0, per workload (run-level, no interval at one run per setup)")
    for w, S in works:
        def wall(s: str) -> float:
            r = S[s]["run"]
            ts = list(S[s]["tasks"].values())
            ends = [t["ended_s"] for t in ts if t.get("landed") and t.get("ended_s") is not None]
            return max(ends) if ends else r["wall"]["run_s"]
        print(f"  {w:13s} " + "  ".join(f"{s}={wall(s) / 60:6.1f} min" for s in ["S0", "S2", "S4", "S3"]) + f"   S3-S0={(wall('S3') - wall('S0')) / 60:+.1f} min")
    print("\ncost per landed, hidden-passing change (run-level, the protocol's primary measure as a ratio)")
    for w, S in works:
        print(f"  {w:13s} " + "  ".join(f"{s}=${S[s]['run']['cost_computed_usd'] / max(1, S[s]['run']['tasks_hidden_pass']):.3f}" for s in ["S0", "S2", "S4", "S3"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
