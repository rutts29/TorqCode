"""pytest plugin: stream per-test events as JSON lines on an inherited pipe, and enforce a per-test wall limit.

The limit is the verifier's own and does not depend on what the repo ships (pytest-timeout is not required, and a repo
that has it keeps its own limit: this one uses SIGUSR1, theirs SIGALRM, so the first to expire wins). A watchdog thread
sends SIGUSR1 to the main thread when a test passes `FLEET_PER_TEST_TIMEOUT` seconds; the handler raises
`PerTestTimeout`, a BaseException so a test's `except Exception` cannot swallow it. The signal (and not an async
exception) is what interrupts a test blocked in C (a lock, a socket, a sleep). The test fails by name, with the
traceback showing the line it was stuck on, and the session continues. A test that is still stuck `GRACE` seconds
later (it caught the exception, or sits in code that never returns to Python) is reported and the process exits; the
runner then counts that test as failed and the tests that never ran as missing.
"""
import json
import os
import platform
import signal
import sys
import threading
import time
import traceback

import pytest

_MAX = 2000
GRACE = float(os.environ.get("FLEET_PER_TEST_GRACE") or 15)  # seconds between the interrupt and the hard stop
SIG = signal.SIGUSR1


class PerTestTimeout(BaseException):
    pass


def _short(rep):
    """The one-line crash message first (that is where the exception is), then a bounded traceback."""
    crash = getattr(getattr(rep.longrepr, "reprcrash", None), "message", "")
    text = str(getattr(rep, "longrepr", "") or "")
    if len(text) > _MAX:
        text = text[: _MAX // 2] + "\n...\n" + text[-_MAX // 2 :]
    return f"{crash}\n---\n{text}" if crash else text


class Reporter:
    def __init__(self, fd):
        self.fd = fd

    def emit(self, rec):
        data = (json.dumps(rec) + "\n").encode()
        while data:
            data = data[os.write(self.fd, data) :]

    def pytest_sessionstart(self, session):
        self.emit({"t": "session", "python": platform.python_version(), "pytest": pytest.__version__})

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, config, items):
        self.emit({"t": "collected", "ids": [i.nodeid for i in items]})

    @pytest.hookimpl(optionalhook=True)
    def pytest_xdist_node_collection_finished(self, node, ids):
        """Under xdist the controller collects nothing itself: each worker's collection (after deselection) arrives here
        before any test is scheduled. Evidence only (the reporter's early stop); a worker's list is not the run's."""
        self.emit({"t": "worker_collected", "ids": list(ids)})

    def pytest_runtest_logstart(self, nodeid, location):
        self.emit({"t": "start", "id": nodeid})

    def pytest_runtest_logfinish(self, nodeid, location):
        self.emit({"t": "end", "id": nodeid})

    def pytest_collectreport(self, report):
        if report.failed:
            self.emit({"t": "collect_error", "id": report.nodeid, "msg": _short(report)})

    def pytest_runtest_logreport(self, report):
        self.emit(
            {
                "t": "report",
                "id": report.nodeid,
                "when": report.when,
                "outcome": report.outcome,
                "wasxfail": hasattr(report, "wasxfail"),
                "msg": "" if report.passed else _short(report),
            }
        )

    def pytest_sessionfinish(self, session, exitstatus):
        self.emit({"t": "finish", "exit": int(exitstatus)})


class Watchdog:
    """One daemon thread, armed per test protocol (setup, call and teardown together)."""

    def __init__(self, limit, reporter=None):
        self.limit, self.reporter = limit, reporter
        self.cv = threading.Condition()
        self.cur = None  # the armed test: [nodeid, soft deadline, hard deadline, interrupted]
        self.main = threading.main_thread().ident
        threading.Thread(target=self._run, name="fleet-watchdog", daemon=True).start()

    def _run(self):
        with self.cv:
            while True:
                cur = self.cur
                if cur is None:
                    self.cv.wait()
                    continue
                due = cur[2] if cur[3] else cur[1]
                now = time.monotonic()
                if now < due:
                    self.cv.wait(due - now)
                    continue
                if cur[3] or cur[1] == cur[2]:
                    self._die(cur[0])
                cur[3] = True
                signal.pthread_kill(self.main, SIG)  # held under the lock: after disarm() returns, none is sent for that test

    def _die(self, nodeid):
        frame = sys._current_frames().get(self.main)
        stack = "".join(traceback.format_stack(frame)[-8:]) if frame else ""
        if self.reporter:
            self.reporter.emit({"t": "timeout", "id": nodeid, "limit": self.limit, "stack": stack[-_MAX:]})
        os._exit(70)  # under xdist this is a worker: the controller reports the crash and goes on

    def arm(self, nodeid, signalable):
        soft = time.monotonic() + self.limit
        cur = [nodeid, soft, soft + GRACE if signalable else soft, False]  # off the main thread: no interrupt, hard stop only
        with self.cv:
            self.cur = cur
            self.cv.notify()
        return cur

    def disarm(self):
        with self.cv:
            self.cur = None

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_call(self, item):
        """The limit covers a test's whole protocol, every try of a project's retry plugin included (pytest-retry and
        pytest-rerunfailures both try again inside it). A test already interrupted fails each later try at once, so
        its final report is the limit's failure and a retry cannot run it past the hard stop."""
        cur = self.cur
        if cur is not None and cur[0] == item.nodeid and cur[3] and threading.current_thread() is threading.main_thread():
            raise PerTestTimeout(f"fleet_verifier: test exceeded {self.limit:g}s on an earlier try; not tried again")

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_protocol(self, item, nextitem):
        main = threading.current_thread() is threading.main_thread()
        tok = self.arm(item.nodeid, main)

        def handler(signum, frame):
            if self.cur is tok:
                raise PerTestTimeout(f"fleet_verifier: test exceeded {self.limit:g}s")

        old = signal.signal(SIG, handler) if main else None
        try:
            yield
        finally:
            self.disarm()
            if main:
                signal.signal(SIG, old)


def pytest_configure(config):
    fd = os.environ.get("FLEET_RESULT_FD")
    reporter = None
    # Under pytest-xdist the controller sees every report; a worker has no result pipe.
    if fd and not hasattr(config, "workerinput"):
        reporter = Reporter(int(fd))
        config.pluginmanager.register(reporter, "fleet-reporter")
    try:
        limit = float(os.environ.get("FLEET_PER_TEST_TIMEOUT") or 0)
    except ValueError:
        limit = 0
    if limit > 0:  # in every process that runs tests: the only one, or each xdist worker
        config.pluginmanager.register(Watchdog(limit, reporter), "fleet-watchdog")
