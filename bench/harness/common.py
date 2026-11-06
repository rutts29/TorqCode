"""Shared plumbing: paths, run configuration, subprocess and git helpers, logging."""
from __future__ import annotations

import dataclasses
import json
import os
import random
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TASKS_DIR = ROOT / "bench" / "tasks"
HARNESS_DIR = ROOT / "bench" / "harness"
CACHE_DIR = ROOT / ".work" / "bench" / "cache"
SCHEMA_VERSION = 1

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
    order_resolved: list[str] = dataclasses.field(default_factory=list)
    setup_position: str = ""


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


def load_tasks(ids: list[str] | None = None) -> list[dict]:
    """Task records in their fixed benchmark order."""
    tasks = [json.loads(p.read_text()) for p in TASKS_DIR.glob("*/task.json")]
    tasks.sort(key=lambda t: t["order"])
    if ids:
        known = {t["id"] for t in tasks}
        unknown = set(ids) - known
        if unknown:
            sys.exit(f"unknown task ids: {sorted(unknown)}; known: {sorted(known)}")
        tasks = [t for t in tasks if t["id"] in ids]
    return tasks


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
        sys.exit(f"--order {order!r} must list exactly the selected tasks: {[t['id'] for t in tasks]}")
    by_id = {t["id"]: t for t in tasks}
    return [by_id[i] for i in ids]


def hidden_nodes(task: dict) -> list[str]:
    h = task["hidden_tests"]
    return [n["node"] if isinstance(n, dict) else n for n in h["fail_to_pass"] + h["pass_to_pass"]]


def write_json(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, indent=2, sort_keys=False, default=str) + "\n")
