#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Benchmark harness: run a coordination setup on a workload, or compare finished runs.

  uv run bench/harness/run.py --workload bench/tasks-heavy --setup S0|S1|S2|S3|S4 --tasks all|id,id --agents 4 --model M --out DIR
  uv run bench/harness/run.py --setup S2 --fake-agent --out DIR      zero tokens
  uv run bench/harness/run.py --setup S0,S2,S3 --setup-order random:7 --out PARENT     several setups, in a recorded order
  uv run bench/harness/run.py report DIR [DIR ...]                   comparison table
"""
from __future__ import annotations

import argparse
import json
import random
import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import report  # noqa: E402
import workload as workloads  # noqa: E402
from common import Config  # noqa: E402


def _prefer_oom_kill() -> None:
    """Under memory pressure the kernel kills this job (and its children), not a Claude session."""
    try:
        Path("/proc/self/oom_score_adj").write_text("500")
    except OSError:
        pass


def main(argv: list[str]) -> int:
    _prefer_oom_kill()
    if argv[:1] == ["report"]:
        if len(argv) < 2:
            print("usage: run.py report DIR [DIR ...]", file=sys.stderr)
            return 2
        print(report.compare([Path(d) for d in argv[1:]]))
        return 0

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--workload", default=None, help="a workload directory: bench/tasks (the default), bench/tasks-heavy, bench/workloads/<repo>")
    p.add_argument("--setup", required=True, help="S0, S1, S2, S3 or S4; a comma-separated list runs each in turn, under --out/<setup>")
    p.add_argument("--setup-order", default="given", help="with several setups: 'given', or random:SEED")
    p.add_argument("--tasks", default="all", help="'all' or comma-separated task ids")
    p.add_argument("--order", default=None, help="the order agents pull tasks in: fixed, reverse, random:SEED, or id,id,...; recorded in run.json. "
                   "Default: fixed, and with --label development-rerun random:SEED (A7), the seed being --order-seed or drawn once and recorded")
    p.add_argument("--order-seed", default=None, help="the SEED for the default random order of a development rerun")
    p.add_argument("--label", default=None, help="stamp run.json and the summary header; development-rerun: 'in-sample (A7): never pooled with the pilot'")
    p.add_argument("--allow-dirty", action="store_true", help="start a measured (non-fake) run from a tree with uncommitted changes; recorded in run.json")
    p.add_argument("--agents", type=int, default=4, help="concurrent model sessions (S0 is always 1)")
    p.add_argument("--model", default="claude-sonnet-5-5")
    p.add_argument("--effort", default="medium", choices=["low", "medium", "high", "xhigh", "max"])
    p.add_argument("--max-turns", type=int, default=None, help="default: the workload's, from bench/harness/workloads.json")
    p.add_argument("--task-timeout", type=int, default=None, help="seconds for one agent invocation; default: the workload's")
    p.add_argument("--suite-timeout", type=int, default=None, help="seconds for one full-suite run; default: the workload's, from its gate when it has one")
    p.add_argument("--test-slots", type=int, default=1, help="how many full-suite runs may execute at once across a setup, in every setup: "
                   "the agents' own suites, the landing lane's suite (S0/S2/S4), fleet's verifier (S3) and the scorer; recorded in run.json")
    p.add_argument("--verify-width", type=int, default=None, help="S3: fleetd's verify_width (verifications at once); default --test-slots; at most --test-slots")
    p.add_argument("--lease-mode", choices=["shared", "exclusive"], default=None, help="S3: fleetd's lease_mode; default what fleet init writes (shared). "
                   "exclusive: every lease is, as before 0.1.0 (the Rich S3 proofs assert turns taken on a held file)")
    p.add_argument("--token-source", choices=["host", "env-file", "api-key"], default="host", help="the agents' login: the host's own (default; "
                   "each agent start waits, outside the measured wall-clock, until the host token outlives its whole safety stop) or env-file: the token "
                   "`claude setup-token` printed, saved once as FLEET_CLAUDE_OAUTH_TOKEN in ~/.config/fleet/cloud.env (mode 600); no expiry checked")
    p.add_argument("--token-wait-max", type=float, default=600.0, help="minutes an agent start may wait for the host to renew the login "
                   "before the run is refused (host source)")
    p.add_argument("--forced-conflict", default=None, metavar="FILE", help="smoke runs only: every task's prompt also asks for the line "
                   "`# conflict-smoke: <task>` as the first line of FILE, so two tasks collide on it; fake agents put their conflict line in FILE. "
                   "Recorded in run.json; refused with --label (a measured run never carries it)")
    p.add_argument("--max-fix-rounds", type=int, default=5, help="resumes per task after a rejection, in every setup")
    p.add_argument("--union-changelog", action="store_true", help="merge CHANGELOG.md with git's union driver")
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--usage-gate", type=float, default=90.0, help="refuse a real run at or above this 5-hour %%")
    p.add_argument("--probe-resume", action="store_true", help="smoke runs: resume each landed session once")
    fake = p.add_argument_group("fake agent (zero tokens)")
    fake.add_argument("--fake-agent", "--dry-run", dest="fake", action="store_true")
    fake.add_argument("--seed", type=int, default=20261106)
    fake.add_argument("--fake-plan", type=json.loads, default={}, help='JSON {"task-id": "good|conflict|broken|hopeless|hang"} and in S3 also outlease|recommit|parked|nosubmit|diehold')
    fake.add_argument("--fake-own-suite", default="proxy-isatty,prompt-case", help="tasks whose fake runs the full suite itself")
    a = p.parse_args(argv)

    if a.test_slots < 1:
        p.error("--test-slots: want 1 or more")
    if a.verify_width is not None and not 1 <= a.verify_width <= a.test_slots:
        p.error(f"--verify-width {a.verify_width}: want 1 to --test-slots ({a.test_slots}); fleetd's verifications take test slots, "
                "so a width above the slots would let the verifier alone run more full suites at once than every other setup may")
    if a.forced_conflict and a.label:
        p.error("--forced-conflict changes every task's prompt: smoke runs only, never with --label")
    if a.token_source == "api-key" and a.label:
        p.error("--token-source api-key is for development runs only, never with --label: a labelled run is a measured run, "
                "and its login is the account's (host, or env-file for a start that never waits)")
    setups = a.setup.split(",")
    known = {"S0", "S1", "S2", "S3", "S4"}
    if set(setups) - known or len(set(setups)) != len(setups):
        p.error(f"--setup: want distinct values from {sorted(known)}")
    if a.setup_order.startswith("random:"):
        random.Random(a.setup_order.removeprefix("random:")).shuffle(setups)
    elif a.setup_order != "given":
        p.error("--setup-order: want 'given' or random:SEED")

    order, order_seed = a.order, None
    if order is None:
        if a.label == "development-rerun":
            order_seed = a.order_seed or str(random.SystemRandom().randrange(10**6))
            order = f"random:{order_seed}"
        else:
            order = "fixed"
    elif order.startswith("random:"):
        order_seed = order.removeprefix("random:")
    if order_seed:
        print(f"task order: random:{order_seed} (recorded in run.json config.order_seed)", file=sys.stderr)

    workload = workloads.load(a.workload)

    def config(setup: str, position: int) -> Config:
        return Config(
            setup=setup, task_ids=[] if a.tasks == "all" else a.tasks.split(","), agents=a.agents, model=a.model,
            effort=a.effort, max_turns=a.max_turns or workload.max_turns, task_timeout_s=a.task_timeout or workload.task_timeout_s,
            suite_timeout_s=a.suite_timeout or workload.suite_timeout_s, workload=workload,
            max_fix_rounds=a.max_fix_rounds, out=a.out / setup if len(setups) > 1 else a.out, fake=a.fake, seed=a.seed, fake_plan=a.fake_plan,
            fake_own_suite=[x for x in a.fake_own_suite.split(",") if x], union_changelog=a.union_changelog,
            probe_resume=a.probe_resume, usage_gate=a.usage_gate, order=order, order_seed=order_seed,
            allow_dirty=a.allow_dirty, label=a.label, test_slots=a.test_slots, verify_width=a.verify_width, lease_mode=a.lease_mode,
            token_source=a.token_source, token_wait_max_s=a.token_wait_max * 60, forced_conflict=a.forced_conflict,
            setup_position=f"{position}/{len(setups)}: {','.join(setups)}",
        )
    from driver import Runner  # after the argument parse, so `report` needs nothing else

    from auth import TokenRefused

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so the sandbox's teardown runs
    worst = 0
    try:
        for i, setup in enumerate(setups, 1):
            worst = max(worst, Runner(config(setup, i)).run())
    except TokenRefused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 3
    return worst


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
