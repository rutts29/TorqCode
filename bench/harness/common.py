"""Shared plumbing: paths, run configuration, subprocess and git helpers, logging."""
from __future__ import annotations

import dataclasses
import json
import os
import random
import subprocess
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HARNESS_DIR = ROOT / "bench" / "harness"
CACHE_DIR = ROOT / ".work" / "bench" / "cache"
SCHEMA_VERSION = 2

_log_lock = threading.Lock()
_log_file = None


def set_log_file(path: Path) -> None:
    global _log_file
    _log_file = open(path, "a", buffering=1)


def log(msg: str) -> None:
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    with _log_lock:
        print(line, flush=True)
        if _log_file:
            _log_file.write(line + "\n")


@dataclasses.dataclass
class Config:
    setup: str
    task_ids: list[str]
    agents: int
    model: str
    effort: str
    max_turns: int
    task_timeout_s: int
    suite_timeout_s: int
    max_fix_rounds: int
    out: Path
    fake: bool
    seed: int
    fake_plan: dict[str, str]
    fake_own_suite: list[str]
    union_changelog: bool
    probe_resume: bool
    usage_gate: float
    order: str = "fixed"
    order_seed: str | None = None  # the seed behind a random:SEED order, recorded in run.json
    allow_dirty: bool = False      # a measured run from a tree with uncommitted changes (recorded)
    label: str | None = None       # e.g. development-rerun (A7): stamped in run.json and the summary header
    test_slots: int = 1            # full-suite runs that may execute at once, in every setup (run.py --test-slots)
    verify_width: int | None = None  # S3: fleetd's verify_width; None means test_slots (run.py --verify-width)
    lease_mode: str | None = None    # S3: fleetd's lease_mode; None leaves what fleet init writes (shared) (run.py --lease-mode)
    token_source: str = "host"       # where agents' login comes from: host credentials or the setup-token in cloud.env (auth.py)
    forced_conflict: str | None = None  # smoke runs only (scripts/proof/conflict-smoke.sh): every task also puts a line at the top of this file
    token_wait_max_s: float = 36000.0  # how long an agent start may wait for the host to renew its login before the run is refused
    order_resolved: list[str] = dataclasses.field(default_factory=list)
    setup_position: str = ""
    workload: object = None  # a workload.Workload; common.py stays below it in the import order


# Host-side git never reads the operator's config, and always has an identity for landing commits.
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "fleet-bench",
    "GIT_AUTHOR_EMAIL": "bench@fleet.invalid",
    "GIT_COMMITTER_NAME": "fleet-bench",
    "GIT_COMMITTER_EMAIL": "bench@fleet.invalid",
    "GIT_TERMINAL_PROMPT": "0",
}


def git(repo: Path, *args: str, check: bool = True, env: dict | None = None) -> subprocess.CompletedProcess:
    """Run git on a harness-owned repo. Never point this at an agent's workspace: its .git/config
    and hooks are agent-controlled, so agent repos are only touched from inside their container."""
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        text=True,
        capture_output=True,
        check=check,
        env={**os.environ, **GIT_ENV, **(env or {})},
    )


def git_out(repo: Path, *args: str) -> str:
    return git(repo, *args).stdout.strip()


def order_tasks(tasks: list[dict], order: str) -> list[dict]:
    """The order agents pull tasks in. A warm prompt cache and a moving trunk make order matter, so it is
    a recorded choice. fixed: the benchmark's order. reverse. random:SEED. Or an explicit id,id,..."""
    if order == "fixed":
        return tasks
    if order == "reverse":
        return tasks[::-1]
    if order.startswith("random:"):
        shuffled = list(tasks)
        random.Random(order.removeprefix("random:")).shuffle(shuffled)
        return shuffled
    ids = order.split(",")
    if sorted(ids) != sorted(t["id"] for t in tasks):
        raise SystemExit(f"--order {order!r} must list exactly the selected tasks: {[t['id'] for t in tasks]}")
    by_id = {t["id"]: t for t in tasks}
    return [by_id[i] for i in ids]


def concurrency(intervals) -> tuple[int, dict[str, float]]:
    """Peak number of (start, end, ...) intervals open at once, and the seconds spent at each level from the first start to
    the last end (level "0" is the gaps). Half-open [start, end): one that starts as another ends does not overlap it, so
    ends sort before starts at the same instant."""
    edges = sorted([(e, -1) for _, e, *_ in intervals] + [(s, 1) for s, _, *_ in intervals])
    level, peak, at, spent = 0, 0, None, {}
    for t, step in edges:
        if at is not None and t > at:
            spent[str(level)] = spent.get(str(level), 0.0) + (t - at)
        level, at = level + step, t
        peak = max(peak, level)
    return peak, {k: round(v, 3) for k, v in sorted(spent.items(), key=lambda kv: int(kv[0]))}


def hidden_nodes(task: dict) -> list[str]:
    h = task["hidden_tests"]
    return [n["node"] if isinstance(n, dict) else n for n in h["fail_to_pass"] + h["pass_to_pass"]]


def write_json(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, indent=2, sort_keys=False, default=str) + "\n")
