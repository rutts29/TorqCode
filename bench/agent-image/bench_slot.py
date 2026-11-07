"""Pytest plugin (activated by PYTEST_PLUGINS=bench_slot): the fixed test slot, in the agent's pytest.

A full-suite run started by an agent takes the same lock as the harness's own suite runs, so at most
one full-suite run is executing across a whole setup, in every setup. Small runs (a test file or two)
do not take it. The lock is an flock on a file the harness bind-mounts read-only; the kernel releases
it when pytest exits, however it exits. Every session appends one accounting line to ~/.bench-pytest.jsonl.

Under pytest-xdist the controller collects nothing and only the workers know the tests, so the controller
takes the lock when the first worker reports its collection, before any test is handed out. Workers do
nothing here: a worker that blocked on the lock would hold up the run it belongs to.
"""
from __future__ import annotations

import fcntl
import json
import os
import resource
import time

import pytest

# How many tests make a run "the full suite": half the workload's suite, from the harness's environment.
FULL_SUITE_MIN_ITEMS = int(os.environ.get("BENCH_FULL_SUITE_MIN_ITEMS", "500"))
LOCK = "/bench-slot/lock"
LOG = os.path.expanduser("~/.bench-pytest.jsonl")
_state = {"fd": None, "wait_s": 0.0, "items": 0, "t0": 0.0, "slot_start": None}


def _is_worker(config) -> bool:
    return hasattr(config, "workerinput")


def _take_slot(items: int) -> None:
    _state["items"] = items
    if _state["fd"] is None and items >= FULL_SUITE_MIN_ITEMS and os.path.exists(LOCK):
        t = time.monotonic()
        _state["fd"] = os.open(LOCK, os.O_RDONLY)
        fcntl.flock(_state["fd"], fcntl.LOCK_EX)
        _state["wait_s"] = time.monotonic() - t
        _state["slot_start"] = time.time()


def pytest_sessionstart(session):
    _state["t0"] = time.monotonic()


def pytest_runtestloop(session):
    if not _is_worker(session.config) and session.items:
        _take_slot(len(session.items))
    return None  # let pytest run the loop


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_node_collection_finished(node, ids):
    _take_slot(len(ids))


def pytest_sessionfinish(session, exitstatus):
    if _is_worker(session.config):
        return
    ended_at = time.time()  # before the lock is released, so the audit of the slot is exact
    if _state["fd"] is not None:
        os.close(_state["fd"])
        _state["fd"] = None
    ru = resource.getrusage(resource.RUSAGE_SELF)
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    line = {
        "items": _state["items"],
        "full_suite": _state["items"] >= FULL_SUITE_MIN_ITEMS,
        "slot_wait_s": round(_state["wait_s"], 3),
        "wall_s": round(time.monotonic() - _state["t0"], 3),
        "cpu_s": round(ru.ru_utime + ru.ru_stime + children.ru_utime + children.ru_stime, 3),
        "exit": int(exitstatus),
        "slot_start": _state["slot_start"],
        "ended_at": ended_at,
    }
    try:
        with open(LOG, "a") as f:
            f.write(json.dumps(line) + "\n")
    except OSError:
        pass  # accounting must never fail an agent's test run
