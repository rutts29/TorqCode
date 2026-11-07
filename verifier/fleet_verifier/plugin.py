"""pytest plugin: stream per-test results as JSON lines on an inherited pipe."""
import json
import os
import platform

import pytest

_MAX = 2000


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


def pytest_configure(config):
    fd = os.environ.get("FLEET_RESULT_FD")
    # Under pytest-xdist the controller sees every report; a worker has no result pipe.
    if fd and not hasattr(config, "workerinput"):
        config.pluginmanager.register(Reporter(int(fd)), "fleet-reporter")
