"""Pytest plugin (activated by PYTEST_PLUGINS=bench_slot): the fixed test slot, in the agent's pytest.

A full-suite run started by an agent takes one of the same locks as the harness's own suite runs, so at
most N full-suite runs are executing across a whole setup, in every setup (N is the run's --test-slots, 1
by default). Small runs (a test file or two) do not take one. A slot is an flock on a file the harness
bind-mounts read-only (lock, lock.1, ... lock.<N-1>, fleetd's names); the kernel releases it when pytest
exits, however it exits. One slot: a blocking flock, as always. Several: the scheme every taker uses, fleetd
included (bench/harness/sandbox.py take_slot): try each non-blocking, sleep 0.2 s, again; from the last file,
since fleetd tries its verify_width files from the first.
Every session appends one accounting line to ~/.bench-pytest.jsonl.

Under pytest-xdist the controller collects nothing and only the workers know the tests, so the controller
takes the lock when the first worker reports its collection, before any test is handed out. Workers do
nothing here: a worker that blocked on the lock would hold up the run it belongs to.
"""
from __future__ import annotations

import fcntl
import glob
import json
import os
import resource
import time

import pytest

# How many tests make a run "the full suite": half the workload's suite, from the harness's environment.
FULL_SUITE_MIN_ITEMS = int(os.environ.get("BENCH_FULL_SUITE_MIN_ITEMS", "500"))
LOCK = "/bench-slot/lock"
POLL_S = 0.2  # fleetd's period (internal/verify takeSlot)


SLOT_FILES_AWARE = True  # the harness's preflight greps the image for this name before a run with several slots


def slot_files() -> list[str]:
    """The slot files the harness made: lock, then lock.1 ... in index order."""
    extra = [p for p in glob.glob(LOCK + ".*") if p.rsplit(".", 1)[1].isdigit()]
    return [LOCK, *sorted(extra, key=lambda p: int(p.rsplit(".", 1)[1]))]


def _lock(files: list[str]) -> int:
    if len(files) == 1:
        fd = os.open(files[0], os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd
    fds = [os.open(f, os.O_RDONLY) for f in files]
    try:
        while True:
            for i in reversed(range(len(fds))):
                try:
                    fcntl.flock(fds[i], fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                fd, fds[i] = fds[i], -1
                return fd
            time.sleep(POLL_S)
    finally:
        for fd in fds:
            if fd != -1:
                os.close(fd)
LOG = os.path.expanduser("~/.bench-pytest.jsonl")
_state = {"fd": None, "wait_s": 0.0, "items": 0, "t0": 0.0, "slot_start": None}


def _is_worker(config) -> bool:
    return hasattr(config, "workerinput")


def _take_slot(items: int) -> None:
    _state["items"] = items
    if _state["fd"] is None and items >= FULL_SUITE_MIN_ITEMS and os.path.exists(LOCK):
        t = time.monotonic()
        _state["fd"] = _lock(slot_files())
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
