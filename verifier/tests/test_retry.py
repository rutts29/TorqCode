"""A project's own retry plugin (pytest-retry, pytest-rerunfailures) and the reporter.

The retry plugins report a failed try with an outcome of their own (`retried`, `rerun`) before they try again. The
reporter accepts exactly those two, takes a test's result from its final report, and keeps the first failure as
evidence. Unit tests feed it the plugins' event shapes; the end-to-end tests run the real plugins when the interpreter
has them (`uv run --with pytest-retry==1.7.0` and, on pytest >= 8.2, `--with pytest-rerunfailures==16.7`).
"""
import importlib.util
import json
import os
import sys

import pytest

from fleet_verifier import runner
from fleet_verifier.runner import _event, _parse
from test_e2e import TRUNK, env  # noqa: F401  (env is a fixture)

T = "tests/test_x.py::test_flaky"


def ev(t, **kw):
    return json.dumps({"t": t, **kw})


def rep(when, outcome, msg="", nid=T, wasxfail=False):
    return ev("report", id=nid, when=when, outcome=outcome, wasxfail=wasxfail, msg=msg)


def stream(*body, finish=True):
    lines = [ev("session", python="3", pytest="9"), ev("collected", ids=[T]), *body]
    return lines + [ev("finish", exit=0)] if finish else lines


START, END = ev("start", id=T), ev("end", id=T)


# ---- pytest-retry: one start, the call phase reported `retried` once, then the final call report


def test_retried_then_passed_is_passed_and_kept_as_evidence():
    run = _parse(stream(START, rep("setup", "passed"), rep("call", "retried", "RuntimeError: first"),
                        rep("call", "passed"), rep("teardown", "passed"), END))
    assert not run.broken and run.outcomes == {T: "passed"}
    assert run.retried == {T: "RuntimeError: first"} and T not in run.messages  # no failure text on a passed test


def test_retried_then_failed_is_failed_with_both_failures():
    run = _parse(stream(START, rep("setup", "passed"), rep("call", "retried", "RuntimeError: first"),
                        rep("call", "failed", "RuntimeError: last"), rep("teardown", "passed"), END))
    assert not run.broken and run.outcomes == {T: "failed"}
    msg = run.messages[T]
    assert msg.startswith("RuntimeError: last\n--- first try") and "RuntimeError: first" in msg and msg.endswith("RuntimeError: last")


def test_retried_with_no_final_report_is_not_a_pass():
    run = _parse(stream(START, rep("setup", "passed"), rep("call", "retried", "boom"), finish=False))
    assert run.outcomes == {T: "incomplete"} and run.running == [T]
    run = _parse(stream(START, rep("setup", "passed"), rep("call", "retried", "boom"), rep("teardown", "passed"), END))
    assert run.outcomes == {T: "incomplete"}  # a teardown is not a result
    run = _parse([ev("session", python="3", pytest="9"), rep("call", "retried", "boom")])  # nothing else at all
    assert run.outcomes == {T: "incomplete"}


# ---- pytest-rerunfailures: each try between its own start and end, the failed phase reported `rerun`


def test_rerun_then_passed():
    run = _parse(stream(START, rep("setup", "passed"), rep("call", "rerun", "first"), rep("teardown", "passed"), END,
                        START, rep("setup", "passed"), rep("call", "passed"), rep("teardown", "passed"), END))
    assert not run.broken and run.outcomes == {T: "passed"} and run.retried == {T: "first"}


def test_rerun_in_setup_then_failed():
    run = _parse(stream(START, rep("setup", "rerun", "fixture"), rep("teardown", "passed"), END,
                        START, rep("setup", "passed"), rep("call", "failed", "last"), rep("teardown", "passed"), END))
    assert run.outcomes == {T: "failed"} and run.retried == {T: "fixture"}


def test_a_try_that_dies_does_not_borrow_an_earlier_tries_phases():
    """Try 1 reported setup, call (rerun) and a passing teardown; try 2 died after its call passed. Without the reset
    at the second start, try 1's teardown would complete try 2 as passed."""
    run = _parse(stream(START, rep("setup", "passed"), rep("call", "rerun", "first"), rep("teardown", "passed"), END,
                        START, rep("setup", "passed"), rep("call", "passed"), finish=False))
    assert run.outcomes == {T: "incomplete"} and run.running == [T]


# ---- the closed set


@pytest.mark.parametrize("line", [
    rep("call", "flaky"), rep("call", "retry"), rep("call", "RETRIED"), rep("call", "xpassed"),
    rep("collect", "retried"), rep("???", "passed"), rep("???", "skipped"),
])
def test_anything_else_is_still_a_line_the_plugin_never_writes(line):
    assert _event(line) is None
    run = _parse(stream(START, rep("setup", "passed"), line, rep("call", "passed"), rep("teardown", "passed"), END))
    assert "never writes" in run.broken


def test_the_accepted_retry_outcomes_are_exactly_the_two_plugins_defaults():
    assert runner.RETRY == ("retried", "rerun")


def test_an_xdist_worker_crash_fails_the_test_by_name():
    """pytest-xdist reports a test whose worker died under it with phase `???` (dsession.handle_crashitem); the plugin's
    own hard stop in a worker ends that way. The test failed; the run is not a forgery."""
    run = _parse(stream(START, rep("???", "failed", "worker 'gw0' crashed while running 'tests/test_x.py::test_flaky'")))
    assert not run.broken and run.outcomes == {T: "failed"} and "crashed" in run.messages[T] and run.running == []
    run = _parse(stream(START, rep("???", "rerun", "crashed"), START, rep("setup", "passed"), rep("call", "passed"),
                        rep("teardown", "passed"), END))  # pytest-rerunfailures reschedules the crashed test
    assert run.outcomes == {T: "passed"} and run.retried == {T: "crashed"}


# ---- end to end, with the real plugins when the interpreter has them

FLAKY = """
import os
import tempfile

import pytest
from pkg import add

def _tries(name):
    path = os.path.join(tempfile.gettempdir(), name)  # TMPDIR is fresh for every run
    n = int(open(path).read()) + 1 if os.path.exists(path) else 1
    open(path, "w").write(str(n))
    return n

@pytest.mark.flaky({kw}=2)
def test_flaky():
    assert _tries("flaky") > 1, "fails on the first try"
    assert add(1, 1) == 2

@pytest.mark.flaky({kw}=2)
def test_always():
    assert add(1, 1) == 3, "always fails"
"""

PLUGINS = [("pytest_retry", "pytest_retry.retry_plugin", "retries", "retried"),
           ("pytest_rerunfailures", "pytest_rerunfailures", "reruns", "rerun")]


def _host_spec(plugin, **kw):
    return {"pytest_plugins": [plugin], "env": {"PYTHONPATH": os.pathsep.join(p for p in sys.path if p), **kw.pop("env", {})}, **kw}


@pytest.mark.parametrize("mod,plugin,kw,_", PLUGINS)
def test_baseline_and_check_with_a_real_retry_plugin(env, mod, plugin, kw, _):  # noqa: F811
    if importlib.util.find_spec(mod) is None:
        pytest.skip(f"{mod} is not installed here")
    from helpers import make_tree
    make_tree(os.path.join(os.path.dirname(os.environ["FLEET_DEPS"]), "trunk"), {"tests/test_flaky.py": FLAKY.format(kw=kw)})
    _, res = env(spec=_host_spec(plugin), mode="baseline")  # trunk has the flaky tests: the baseline sees them first
    b = res["baseline"]
    assert res["verdict"] == "pass" and b["finished"]
    assert b["outcomes"]["tests/test_flaky.py::test_flaky"] == "passed"
    assert b["outcomes"]["tests/test_flaky.py::test_always"] == "failed"
    assert b["outcomes"]["tests/test_pkg.py::test_add"] == "passed"
    assert set(b["retried"]) == {"tests/test_flaky.py::test_flaky", "tests/test_flaky.py::test_always"}
    assert b["retried"]["tests/test_flaky.py::test_flaky"]["outcome"] == "passed"
    assert "fails on the first try" in b["retried"]["tests/test_flaky.py::test_flaky"]["first_failure"]
    _, res = env(spec=_host_spec(plugin))  # check mode, the candidate is trunk: the inline baseline, then tree A
    assert res["verdict"] == "pass", res["reasons"]
    rows = {(r["run"], r["id"]): r["outcome"] for r in res["evidence"]["retried"]}
    assert rows[("T", "tests/test_flaky.py::test_flaky")] == rows[("A", "tests/test_flaky.py::test_flaky")] == "passed"
    assert rows[("A", "tests/test_flaky.py::test_always")] == "failed"
    assert res["next_baseline"]["outcomes"]["tests/test_flaky.py::test_flaky"] == "passed"
    assert res["next_baseline"]["retried"]["tests/test_flaky.py::test_always"]["outcome"] == "failed"
    _, res = env(spec={**_host_spec(plugin), "baseline": b})  # check mode against the stored baseline, as fleetd runs it
    assert res["verdict"] == "pass" and [r["run"] for r in res["evidence"]["retried"]] == ["A", "A"]


HANG = """
import time

import pytest

@pytest.mark.flaky({kw}=3)
def test_hang():
    time.sleep(60)

def test_after():
    assert True
"""


@pytest.mark.parametrize("mod,plugin,kw,_", PLUGINS)
def test_the_per_test_limit_covers_every_try(env, mod, plugin, kw, _):  # noqa: F811
    """A flaky-marked test that hangs: the limit interrupts it once, every later try fails at once, so the test fails
    by name with the line it was stuck on, the run goes on to the next test and is not hard-stopped."""
    if importlib.util.find_spec(mod) is None:
        pytest.skip(f"{mod} is not installed here")
    _, res = env({"tests/test_hang.py": HANG.format(kw=kw)},
                 spec=_host_spec(plugin, per_test_timeout_seconds=2, timeout_seconds=90, env={"FLEET_PER_TEST_GRACE": "20"}))
    row = next(r for r in res["evidence"]["fail_to_pass"] if r["test"] == "tests/test_hang.py::test_hang")
    assert row["candidate"] == {"tests/test_hang.py::test_hang": "failed"}
    msg = row["messages"]["tests/test_hang.py::test_hang"]
    assert "not tried again" in msg and "time.sleep(60)" in msg, msg  # the final try's text, then the stuck line
    assert next(r for r in res["evidence"]["fail_to_pass"] if r["test"] == "tests/test_hang.py::test_after")["passes_on_candidate"]
    assert not [r for r in res["reasons"] if r["code"] in ("runner_died", "timeout", "candidate_run_crashed")]
    assert max(r["seconds"] for r in res["evidence"]["runs"]) < 20  # one limit per test, not one per try


@pytest.mark.parametrize("mod,plugin,kw,_", PLUGINS)
def test_a_composed_next_baseline_keeps_tree_cs_retries(env, mod, plugin, kw, _):  # noqa: F811
    """Two-run shape: the candidate changes a test (not only adds), so tree A runs trunk's tests and tree C the
    candidate's file; the composed next baseline takes C's results and C's retries for that file."""
    if importlib.util.find_spec(mod) is None:
        pytest.skip(f"{mod} is not installed here")
    from helpers import make_tree
    make_tree(os.path.join(os.path.dirname(os.environ["FLEET_DEPS"]), "trunk"), {"tests/test_flaky.py": FLAKY.format(kw=kw)})
    fixed = FLAKY.format(kw=kw).replace("assert add(1, 1) == 3, \"always fails\"", "assert add(1, 1) == 2")
    _, res = env({"tests/test_flaky.py": fixed}, spec=_host_spec(plugin))
    assert res["evidence"]["run_plan"]["single_run"] is False and res["verdict"] == "needs_human"  # existing_test_modified
    nb = res["next_baseline"]
    assert nb["outcomes"]["tests/test_flaky.py::test_always"] == "passed"
    assert nb["retried"] == {"tests/test_flaky.py::test_flaky": nb["retried"]["tests/test_flaky.py::test_flaky"]}
    assert nb["retried"]["tests/test_flaky.py::test_flaky"]["outcome"] == "passed"
    assert {r["run"] for r in res["evidence"]["retried"]} == {"T", "A", "B", "C"}  # B: the changed file on trunk's source


def test_a_hand_off_baseline_with_retries_is_used_as_any_other(tmp_path, monkeypatch):
    """A speculative check's hand-off is the job ahead's next_baseline, which may carry `retried`: only its outcomes
    count, and a test that passed there on a retry is a passing test the candidate must keep."""
    from test_handoff import GOOD, check, late
    doc = {**GOOD, "retried": {"tests/test_pkg.py::test_add": {"outcome": "passed", "first_failure": "boom"}}}
    res = check(tmp_path, monkeypatch, {}, late(doc, 0))
    assert res["verdict"] == "pass", res["reasons"]
    res = check(tmp_path / "b", monkeypatch, {"pkg/__init__.py": "def add(a, b):\n    return 0\n"}, late(doc, 0))
    assert res["verdict"] == "fail" and res["evidence"]["pass_to_pass"]["failed"][0]["id"] == "tests/test_pkg.py::test_add"
