#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Benchmark harness: run a coordination setup on the Rich tasks, or compare finished runs.

  uv run bench/harness/run.py --setup S0|S1|S2|S3|S4 --tasks all|id,id --agents 4 --model M --out DIR
  uv run bench/harness/run.py --setup S2 --fake-agent --out DIR      zero tokens
  uv run bench/harness/run.py report DIR [DIR ...]                   comparison table
"""
from __future__ import annotations

import argparse
import json
import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import report  # noqa: E402
from common import Config  # noqa: E402


def main(argv: list[str]) -> int:
    if argv[:1] == ["report"]:
        if len(argv) < 2:
            print("usage: run.py report DIR [DIR ...]", file=sys.stderr)
            return 2
        print(report.compare([Path(d) for d in argv[1:]]))
        return 0

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--setup", required=True, choices=["S0", "S1", "S2", "S3", "S4"])
    p.add_argument("--tasks", default="all", help="'all' or comma-separated task ids")
    p.add_argument("--agents", type=int, default=4, help="concurrent model sessions (S0 is always 1)")
    p.add_argument("--model", default="claude-sonnet-5-5")
    p.add_argument("--effort", default="medium", choices=["low", "medium", "high", "xhigh", "max"])
    p.add_argument("--max-turns", type=int, default=80)
    p.add_argument("--task-timeout", type=int, default=1500, help="seconds for one agent invocation")
    p.add_argument("--suite-timeout", type=int, default=120, help="seconds for one full-suite run")
    p.add_argument("--max-fix-rounds", type=int, default=5, help="resumes per task after a rejection, in every setup")
    p.add_argument("--union-changelog", action="store_true", help="merge CHANGELOG.md with git's union driver")
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--usage-gate", type=float, default=90.0, help="refuse a real run at or above this 5-hour %%")
    p.add_argument("--probe-resume", action="store_true", help="smoke runs: resume each landed session once")
    fake = p.add_argument_group("fake agent (zero tokens)")
    fake.add_argument("--fake-agent", "--dry-run", dest="fake", action="store_true")
    fake.add_argument("--seed", type=int, default=20261106)
    fake.add_argument("--fake-plan", type=json.loads, default={}, help='JSON {"task-id": "good|conflict|broken|hopeless|hang"}')
    fake.add_argument("--fake-own-suite", default="proxy-isatty,prompt-case", help="tasks whose fake runs the full suite itself")
    a = p.parse_args(argv)

    cfg = Config(
        setup=a.setup, task_ids=[] if a.tasks == "all" else a.tasks.split(","), agents=a.agents, model=a.model,
        effort=a.effort, max_turns=a.max_turns, task_timeout_s=a.task_timeout, suite_timeout_s=a.suite_timeout,
        max_fix_rounds=a.max_fix_rounds, out=a.out, fake=a.fake, seed=a.seed, fake_plan=a.fake_plan,
        fake_own_suite=[x for x in a.fake_own_suite.split(",") if x], union_changelog=a.union_changelog,
        probe_resume=a.probe_resume, usage_gate=a.usage_gate,
    )
    from driver import Runner  # after the argument parse, so `report` needs nothing else

    from auth import TokenRefused

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so the sandbox's teardown runs
    try:
        return Runner(cfg).run()
    except TokenRefused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
