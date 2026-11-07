#!/usr/bin/env python3
"""A calibration run's per-task table, and what it says about the workload's timeout and turn cap.

usage: calibration_table.py <run.json>
Rule for the defaults: task timeout = 2 x the longest agent time on a task, turn cap = 1.5 x the most turns, each
rounded up and floored so that a small sample does not set a cap a normal task hits.
"""
from __future__ import annotations

import json
import math
import sys

TIMEOUT_FLOOR_S, TURNS_FLOOR = 900, 60


def k(n: int) -> str:
    return f"{n / 1000:.1f}k"


def main() -> int:
    run = json.load(open(sys.argv[1]))
    print(f"Calibration, not a measurement: {run['workload']['name']}, {run['setup']}, {run['config']['agents']} agent, {', '.join(run['models'])}, "
          f"load {run['environment']['load_start']} at start, {run['environment']['load_end']} at end. Wall-clock is an upper bound on a shared box.\n")
    print("| task | hidden | status | turns | agent s | input | cache write | cache read | output | cost $ | reported $ | explore before first edit | first edit | tools |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for t in run["tasks"]:
        tk = t["tokens"]
        edit = (t["first_edit"] or {})
        tools = " ".join(f"{n}:{c}" for n, c in sorted(t["tool_counts"].items(), key=lambda kv: -kv[1]))
        print(f"| {t['id']} | {'pass' if t['hidden_pass'] else 'FAIL'} | {t['status']} | {t['turns']} | {t['phases'].get('agent_s', 0):.0f} | {tk['input']} | {k(tk['cache_write'])} | {k(tk['cache_read'])} | {k(tk['output'])} | "
              f"{t['cost_computed_usd']:.3f} | {t['cost_usd']:.3f} | {k(t['exploration_tokens_total'])} | {edit.get('tool', '-')} {edit.get('target', '')} | {tools} |")
    c = run["cost"]
    print(f"\nTotal: computed ${c['computed_usd']:.3f}, Claude Code reported ${c['reported_usd']:.3f}, difference ${c['difference_usd']:+.4f} ({c['difference_pct']}%). "
          f"Cache writes: {run['cache_write_share']:.1%} of input-side tokens, {c['cache_write_cost_share']:.1%} of cost. Hidden tests: {run['tasks_hidden_pass']}/{run['tasks_total']}.")
    wall = max(t["phases"].get("agent_s", 0) for t in run["tasks"])
    turns = max(max(i["num_turns"] for i in t["invocations"]) for t in run["tasks"])
    print(f"Longest agent time on one task: {wall:.0f} s; most turns in one invocation: {turns}.")
    print(f"Defaults by the rule: task_timeout_s = {max(TIMEOUT_FLOOR_S, math.ceil(wall * 2 / 60) * 60)}, max_turns = {max(TURNS_FLOOR, math.ceil(turns * 1.5 / 10) * 10)}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
