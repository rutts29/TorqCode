"""Pytest plugin (activated by PYTEST_PLUGINS=bench_slot): the fixed test slot, in the agent's pytest.

A full-suite run started by an agent takes the same lock as the harness's own suite runs, so at most
one full-suite run is executing across a whole setup, in every setup. Small runs (a test file or two)
do not take it. The lock is an flock on a file the harness bind-mounts read-only; the kernel releases
it when pytest exits, however it exits. Every session appends one accounting line to ~/.bench-pytest.jsonl.
"""
from __future__ import annotations

import fcntl
import json
import os
import resource
import time

FULL_SUITE_MIN_ITEMS = 500  # the trunk has 970 tests; a focused run has far fewer
LOCK = "/bench-slot/lock"
LOG = os.path.expanduser("~/.bench-pytest.jsonl")
_state = {"fd": None, "wait_s": 0.0, "items": 0, "t0": 0.0, "slot_start": None}


def pytest_sessionstart(session):
    _state["t0"] = time.monotonic()


def pytest_runtestloop(session):
    _state["items"] = len(session.items)
    if _state["items"] >= FULL_SUITE_MIN_ITEMS and os.path.exists(LOCK):
        t = time.monotonic()
        _state["fd"] = os.open(LOCK, os.O_RDONLY)
        fcntl.flock(_state["fd"], fcntl.LOCK_EX)
        _state["wait_s"] = time.monotonic() - t
        _state["slot_start"] = time.time()
    return None  # let pytest run the loop


def pytest_sessionfinish(session, exitstatus):
    ended_at = time.time()  # before the lock is released, so the audit of the slot is exact
    if _state["fd"] is not None:
        os.close(_state["fd"])
        _state["fd"] = None
    ru = resource.getrusage(resource.RUSAGE_SELF)
    line = {
        "items": _state["items"],
        "full_suite": _state["items"] >= FULL_SUITE_MIN_ITEMS,
        "slot_wait_s": round(_state["wait_s"], 3),
        "wall_s": round(time.monotonic() - _state["t0"], 3),
        "cpu_s": round(ru.ru_utime + ru.ru_stime, 3),
        "exit": int(exitstatus),
        "slot_start": _state["slot_start"],
        "ended_at": ended_at,
    }
    try:
        with open(LOG, "a") as f:
            f.write(json.dumps(line) + "\n")
    except OSError:
        pass  # accounting must never fail an agent's test run
