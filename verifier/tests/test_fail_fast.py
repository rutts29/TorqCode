"""Fail fast in the lane: tree A stops once the check's verdict can only be fail (runner.FailFast).

A test that passed in trunk's baseline ending failed, or a vacuous new test turning out to be collected, fixes the
verdict; the rest of the suite would only add names. The stop must never land anything, never become a baseline, never
turn a flaky test into a rejection that a rerun cannot clear, and say in the reason that the suite did not finish."""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import time

import pytest

from fleet_verifier import __main__ as cli
from helpers import make_tree

SLOW_TAIL = 12  # tests of 0.5 s each after the one that breaks: a full run takes at least 6 s more than a stopped one
TRUNK = {
    "pkg/__init__.py": "def add(a, b):\n    return a + b\n",
    "tests/__init__.py": "",
    "tests/test_a.py": "from pkg import add\n\ndef test_add():\n    assert add(1, 2) == 3\n\ndef test_zero():\n    assert add(0, 0) == 0\n",
    "tests/test_z.py": "import time\n\n" + "".join(f"def test_slow_{i}():\n    time.sleep(0.5)\n\n" for i in range(SLOW_TAIL)),
}
IDS = ["tests/test_a.py::test_add", "tests/test_a.py::test_zero", *(f"tests/test_z.py::test_slow_{i}" for i in range(SLOW_TAIL))]
BASE = {"outcomes": {i: "passed" for i in IDS}, "finished": True}
BROKEN = {"pkg/__init__.py": "def add(a, b):\n    return a - b\n"}  # test_add fails, test_zero passes
PYPATH = os.pathsep.join(p for p in sys.path if p)


@pytest.fixture
def check(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEET_DEPS", str(tmp_path / "nodeps"))
    trunk = make_tree(tmp_path / "trunk", TRUNK)

    def run(files=None, spec=None, base=BASE):
        cand = tmp_path / "cand"
        shutil.rmtree(cand, ignore_errors=True)
        shutil.copytree(trunk, cand)
        make_tree(cand, files or {})
        full = {"test_paths": ["tests"], "timeout_seconds": 60, "baseline": base, "fail_fast_grace_seconds": 0.5,
                "env": {"PYTHONPATH": PYPATH}, **(spec or {})}
        (tmp_path / "spec.json").write_text(json.dumps(full))
        (tmp_path / "work").mkdir(exist_ok=True)
        out, t = io.StringIO(), time.monotonic()
        with contextlib.redirect_stdout(out):
            code = cli.main(["check", "--trunk", str(trunk), "--cand", str(cand), "--spec", str(tmp_path / "spec.json"), "--work", str(tmp_path / "work")])
        assert code == 0 and not os.listdir(tmp_path / "work")
        res = json.loads(out.getvalue())
        res["_wall"] = time.monotonic() - t
        return res

    return run


def codes(res):
    return [r["code"] for r in res["reasons"]]


def test_a_broken_existing_test_stops_the_run_and_names_it(check):
    full = check(BROKEN, {"fail_fast": False})
    fast = check(BROKEN)
    assert full["verdict"] == fast["verdict"] == "fail" and codes(full) == codes(fast) == ["pass_to_pass_failed"]
    named = lambda r: r["reasons"][0]["tests"]  # noqa: E731
    assert named(fast) == named(full) == ["tests/test_a.py::test_add"]
    st = fast["evidence"]["stopped_early"]
    assert st["hits"] == {"tests/test_a.py::test_add": "failed"} and st["baseline_passed_not_run"] > 0
    assert "stopped" in fast["reasons"][0]["message"] and "others may too" in fast["reasons"][0]["message"]
    # no run B, no second full A: the broken test alone, once more, failing again makes the rejection final
    assert [(r["run"], r["targets"] if not r["full"] else "suite") for r in fast["evidence"]["runs"]] == [("A", "suite"), ("A:rerun", ["tests/test_a.py::test_add"])]
    assert fast["evidence"]["runs"][0]["stopped_early"] and fast["rerun"]["final"] and not fast["rerun"]["full_rerun"]
    assert fast["rerun"]["tests"]["tests/test_a.py::test_add"]["rerun"] == "failed" and fast["rerun"]["flaky"] == []
    assert "stopped_early" not in full["evidence"]
    assert fast["next_baseline"] is None and "stopped early" in fast["next_baseline_skipped"]  # never a baseline
    assert fast["evidence"]["pass_to_pass"]["failed_total"] == 1  # unrun tests are not named as failed
    assert full["_wall"] - fast["_wall"] > SLOW_TAIL * 0.5 * 0.6, (full["_wall"], fast["_wall"])


def test_a_flaky_test_fails_once_then_passes_and_the_stop_never_lands_or_keeps_a_baseline(check, tmp_path):
    """The checker's second look tells flaky from real: the stopped test passes on its own, so the suite runs again in
    full in the same check, passes, and is the baseline; the test is named flaky with both outcomes. Before, the stopped
    check was a fail the lane retried (queue.MayBeFlaky), the whole verification a second time."""
    marker = tmp_path / "flaky-ran-once"  # outside every tree: the candidate's add() is wrong on its first call ever
    flaky = {"pkg/__init__.py": "import os\n\ndef add(a, b):\n    m = os.environ['FLAKY_MARKER']\n"
                                "    if not os.path.exists(m):\n        open(m, 'w').close()\n        return 0\n    return a + b\n"}
    spec = {"env": {"PYTHONPATH": PYPATH, "FLAKY_MARKER": str(marker)}}
    first = check(flaky, spec)
    assert first["verdict"] == "pass", first["reasons"]
    assert [r["run"] for r in first["evidence"]["runs"]] == ["A", "A:rerun", "A:again"] and first["evidence"]["runs"][0]["stopped_early"]
    assert first["rerun"]["final"] and first["rerun"]["full_rerun"] and first["rerun"]["flaky"] == ["tests/test_a.py::test_add"]
    t = first["rerun"]["tests"]["tests/test_a.py::test_add"]
    assert (t["first"], t["rerun"], t["again"]) == ("failed", "passed", "passed") and "assert 0 == 3" in t["message"]
    assert "stopped_early" not in first["evidence"]  # the verdict is the full second run's
    nb = first["next_baseline"]
    assert nb["finished"] and nb["outcomes"]["tests/test_a.py::test_add"] == "passed" and len(nb["outcomes"]) == len(IDS)


def test_a_test_that_fails_on_trunk_too_does_not_stop_the_run(check):
    base = {"outcomes": {**BASE["outcomes"], "tests/test_a.py::test_add": "failed"}, "finished": True}
    res = check(BROKEN, base=base)
    assert res["verdict"] == "pass" and "stopped_early" not in res["evidence"] and res["next_baseline"]["finished"]


def test_a_collected_vacuous_new_test_stops_the_run(check):
    files = {"pkg/mul.py": "def mul(a, b):\n    return a * b\n", "tests/test_new.py": "from pkg.mul import mul\n\ndef test_nothing():\n    mul(1, 2)\n"}
    full = check(files, {"fail_fast": False})
    fast = check(files)
    assert codes(full) == codes(fast) == ["vacuous_test"]
    assert fast["reasons"][0]["tests"] == full["reasons"][0]["tests"]
    st = fast["evidence"]["stopped_early"]
    assert st["hits"] == {"tests/test_new.py::test_nothing": "collected"} and fast["next_baseline"] is None
    assert st["after_seconds"] < 1 and st["tests_ran"] < len(IDS) // 2, st  # at collection, not when the test runs


def test_a_broken_existing_test_and_a_collected_vacuous_test_are_named_together(check):
    files = {**BROKEN, "pkg/mul.py": "def mul(a, b):\n    return a * b\n",
             "tests/test_new.py": "from pkg.mul import mul\n\ndef test_nothing():\n    mul(1, 2)\n"}
    full = check(files, {"fail_fast": False})
    fast = check(files, {"fail_fast_grace_seconds": 3})
    assert sorted(codes(full)) == sorted(codes(fast)) == ["pass_to_pass_failed", "vacuous_test"]
    assert {r["code"]: r["tests"] for r in fast["reasons"]} == {r["code"]: r["tests"] for r in full["reasons"]}


@pytest.mark.skipif(not importlib.util.find_spec("xdist"), reason="needs pytest-xdist")
def test_under_xdist_a_vacuous_test_stops_at_the_workers_collection(check):
    files = {"pkg/mul.py": "def mul(a, b):\n    return a * b\n", "tests/test_new.py": "from pkg.mul import mul\n\ndef test_nothing():\n    mul(1, 2)\n"}
    res = check(files, {"pytest_plugins": ["xdist"], "pytest_args": ["-n", "2"]})
    assert codes(res) == ["vacuous_test"] and res["evidence"]["stopped_early"]["hits"] == {"tests/test_new.py::test_nothing": "collected"}
    assert res["evidence"]["stopped_early"]["tests_ran"] < len(IDS) // 2


@pytest.mark.skipif(not importlib.util.find_spec("xdist"), reason="needs pytest-xdist")
def test_under_xdist_a_broken_existing_test_stops_the_run(check):
    res = check(BROKEN, {"pytest_plugins": ["xdist"], "pytest_args": ["-n", "2"]})
    assert codes(res) == ["pass_to_pass_failed"] and res["reasons"][0]["tests"] == ["tests/test_a.py::test_add"]
    assert res["evidence"]["stopped_early"] and res["next_baseline"] is None


def test_a_vacuous_key_pytest_does_not_collect_does_not_stop_the_run(check):
    """collected_keys drops a static key pytest never runs (a method of a class it does not collect): no stop on it."""
    files = {"tests/test_new.py": "from pkg import add\n\nclass Helper:\n    def __init__(self):\n        pass\n\n"
                                  "    def test_nothing(self):\n        add(1, 2)\n\n"
                                  "def test_mul():\n    assert add(2, 2) == 4\n"}
    res = check(files)
    assert "stopped_early" not in res["evidence"], res["evidence"].get("stopped_early")


def test_a_changed_test_file_stops_in_tree_a_with_trunks_tests(check):
    """Not the single-run plan (the candidate edits an existing test): tree A runs trunk's tests on the candidate's
    source, and a broken one stops it there; no tree C or B runs."""
    files = {**BROKEN, "tests/test_a.py": TRUNK["tests/test_a.py"].replace("add(0, 0) == 0", "add(0, 0) == 0 and True")}
    res = check(files)
    assert not res["evidence"]["run_plan"]["single_run"]
    assert "pass_to_pass_failed" in codes(res) and res["evidence"]["stopped_early"]
    assert [r["run"] for r in res["evidence"]["runs"]] == ["A"] and res["next_baseline"] is None


def test_a_speculative_check_has_no_baseline_to_stop_on(check, tmp_path):
    handoff = tmp_path / "handoff.json"
    handoff.write_text(json.dumps(BASE))
    res = check(BROKEN, {"baseline_file": str(handoff), "baseline_wait_seconds": 10}, base=None)
    assert res["verdict"] == "fail" and "stopped_early" not in res["evidence"]
    assert [r["run"] for r in res["evidence"]["runs"]] == ["A", "A:rerun"] and not res["evidence"]["runs"][0].get("stopped_early")


def test_several_failures_together_are_all_named_up_to_the_cap(check):
    files = {"pkg/__init__.py": "def add(a, b):\n    return 7\n"}  # both tests of test_a.py fail, back to back
    res = check(files, {"fail_fast_grace_seconds": 3})
    assert res["evidence"]["stopped_early"] and sorted(res["reasons"][0]["tests"]) == ["tests/test_a.py::test_add", "tests/test_a.py::test_zero"]
    capped = check(files, {"fail_fast_grace_seconds": 3, "fail_fast_max_failures": 1})
    assert len(capped["reasons"][0]["tests"]) >= 1 and capped["evidence"]["stopped_early"]


@pytest.mark.skipif(not importlib.util.find_spec("pytest_rerunfailures"), reason="needs pytest-rerunfailures (test_retry.py's command)")
def test_a_try_the_projects_retry_plugin_repeats_does_not_stop_the_run(check, tmp_path):
    marker = tmp_path / "rerun-once"
    flaky = {"pkg/__init__.py": "import os\n\ndef add(a, b):\n    m = os.environ['FLAKY_MARKER']\n"
                                "    if not os.path.exists(m):\n        open(m, 'w').close()\n        return 0\n    return a + b\n"}
    res = check(flaky, {"env": {"PYTHONPATH": PYPATH, "FLAKY_MARKER": str(marker)}, "pytest_plugins": ["pytest_rerunfailures"],
                        "pytest_args": ["--reruns", "1"]})
    assert res["verdict"] == "pass" and "stopped_early" not in res["evidence"] and res["evidence"]["retried"]


def test_a_vacuous_hanging_test_is_rejected_at_collection_without_waiting_for_the_hang(check):
    """Today's checker would sit in the hang until the per-test limit (or the whole check's) and answer with a timeout;
    the test asserts nothing, so the verdict is fixed once pytest has collected it."""
    files = {"tests/test_hang.py": "import time\n\ndef test_hang():\n    time.sleep(60)\n"}
    res = check(files, {"per_test_timeout_seconds": 0, "timeout_seconds": 50})
    assert res["verdict"] == "fail" and codes(res) == ["vacuous_test"], res["reasons"]
    assert res["evidence"]["stopped_early"]["hits"] == {"tests/test_hang.py::test_hang": "collected"}
    assert res["_wall"] < 20, res["_wall"]  # the hang alone is 60 s and the check's limit 50 s
