"""The checker's own second look at a failing verdict a flaky test can explain (__main__.Look), in place of the lane's
retry of the whole verification (queue.MayBeFlaky), and the early stop on a failure trunk does not have (item 5).

Before, a check failing on pass_to_pass_failed or failure_not_on_trunk ended there and the lane ran all of it again
(pydantic-ai-long pilot J4: 189 s + 191 s for the same failure). Now the failing tests run again on their own: one that
fails again is certain and the rejection is final; if none does, the whole suite runs again in the same check and its
verdict is final, so nothing lands that the second full run would have rejected (a test another test breaks passes on
its own). Every check here runs through cli.main with real pytest."""
import contextlib
import io
import json
import os
import shutil
import sys

import pytest

from fleet_verifier import __main__ as cli
from helpers import make_tree

PYPATH = os.pathsep.join(p for p in sys.path if p)
PARITY = """\
import os
import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..", "pkg", "plugins")


@pytest.mark.parametrize("name", sorted(n for n in os.listdir(ROOT) if n.endswith(".py") and n != "__init__.py"))
def test_plugin_has_a_docstring(name):
    from pkg.plugins import has_docstring
    assert has_docstring(os.path.join(ROOT, name)), name + " has no docstring"
"""
TRUNK = {
    "pkg/__init__.py": "OFFSET = 0\n\ndef add(a, b):\n    return a + b + OFFSET\n",
    "pkg/plugins/__init__.py": "def has_docstring(path):\n    with open(path) as f:\n        return f.read().startswith('\"\"\"')\n",
    "pkg/plugins/alpha.py": '"""Alpha."""\n',
    "tests/__init__.py": "",
    "tests/test_a.py": "from pkg import add\n\ndef test_add():\n    assert add(1, 2) == 3\n\ndef test_zero():\n    assert add(0, 0) == 0\n",
    "tests/test_parity.py": PARITY,
    "tests/test_z.py": "def test_z1():\n    assert 2 * 2 == 4\n\ndef test_z2():\n    assert 3 * 3 == 9\n",
    # a slow tail, so a stop has a suite left to cut (the stop waits fail_fast_grace_seconds for more failures first)
    "tests/test_zz.py": "import time\n\n" + "".join(f"def test_slow_{i}():\n    time.sleep(0.3)\n\n" for i in range(6)),
}
GENERATED = "tests/test_parity.py::test_plugin_has_a_docstring[beta.py]"
# wrong on its first call ever (a marker outside every tree): the flaky test, fails once and then passes
FLAKY = {"pkg/__init__.py": "import os\nOFFSET = 0\n\ndef add(a, b):\n    m = os.environ['FLAKY_MARKER']\n"
                            "    if not os.path.exists(m):\n        open(m, 'w').close()\n        return 0\n    return a + b\n"}


@pytest.fixture
def check(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEET_DEPS", str(tmp_path / "nodeps"))
    trunk = make_tree(tmp_path / "trunk", TRUNK)
    ids = ["tests/test_a.py::test_add", "tests/test_a.py::test_zero", "tests/test_parity.py::test_plugin_has_a_docstring[alpha.py]",
           "tests/test_z.py::test_z1", "tests/test_z.py::test_z2", *(f"tests/test_zz.py::test_slow_{i}" for i in range(6))]

    def run(files, spec=None):
        cand = tmp_path / "cand"
        shutil.rmtree(cand, ignore_errors=True)
        shutil.copytree(trunk, cand)
        make_tree(cand, files)
        full = {"test_paths": ["tests"], "timeout_seconds": 90, "baseline": {"outcomes": {i: "passed" for i in ids}, "finished": True, "seconds": 1},
                "fail_fast_grace_seconds": 0.5, "env": {"PYTHONPATH": PYPATH, "FLAKY_MARKER": str(tmp_path / "flaky-ran-once")}, **(spec or {})}
        (tmp_path / "spec.json").write_text(json.dumps(full))
        (tmp_path / "work").mkdir(exist_ok=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["check", "--trunk", trunk, "--cand", str(cand), "--spec", str(tmp_path / "spec.json"), "--work", str(tmp_path / "work")])
        assert code == 0 and not os.listdir(tmp_path / "work")
        return json.loads(out.getvalue())

    return run


def codes(res):
    return [r["code"] for r in res["reasons"]]


def runs(res):
    return [r["run"] for r in res["evidence"]["runs"]]


NO_STOP = {"fail_fast": False}


def test_a_real_failure_fails_again_on_its_own_and_the_rejection_is_final(check):
    res = check({"pkg/__init__.py": "OFFSET = 0\n\ndef add(a, b):\n    return a - b\n"}, NO_STOP)
    assert res["verdict"] == "fail" and codes(res) == ["pass_to_pass_failed"] and res["reasons"][0]["tests"] == ["tests/test_a.py::test_add"]
    assert runs(res) == ["A", "A:rerun"] and res["evidence"]["runs"][1]["targets"] == ["tests/test_a.py::test_add"]
    rr = res["rerun"]
    assert rr["final"] and not rr["full_rerun"] and rr["flaky"] == []
    t = rr["tests"]["tests/test_a.py::test_add"]
    assert (t["run"], t["first"], t["rerun"]) == ("A", "failed", "failed") and "assert -1 == 3" in t["rerun_message"]
    assert res["next_baseline"] is None and res["timings"]["rerun_seconds"] > 0


def test_a_flaky_test_passes_on_its_own_then_in_the_whole_suite_again_and_lands_named_flaky(check):
    res = check(FLAKY, NO_STOP)
    assert res["verdict"] == "pass", res["reasons"]
    assert runs(res) == ["A", "A:rerun", "A:again"]
    rr = res["rerun"]
    assert rr["final"] and rr["full_rerun"] and rr["flaky"] == ["tests/test_a.py::test_add"]
    t = rr["tests"]["tests/test_a.py::test_add"]
    assert (t["first"], t["rerun"], t["again"]) == ("failed", "passed", "passed") and "assert 0 == 3" in t["message"]
    nb = res["next_baseline"]  # the second full run's, every test passed
    assert nb["finished"] and set(nb["outcomes"].values()) == {"passed"} and res["timings"]["full_rerun_seconds"] > 0


def test_a_test_another_test_breaks_passes_on_its_own_but_never_lands(check):
    """A new test leaves the candidate's OFFSET at 5: trunk's test_add fails beside it and passes on its own. The
    second full run is what today's lane retry would show, and it fails again: rejected, final, not called flaky."""
    files = {"pkg/__init__.py": "OFFSET = 0\n\ndef set_offset(n):\n    global OFFSET\n    OFFSET = n\n\ndef add(a, b):\n    return a + b + OFFSET\n",
             "tests/test_0offset.py": "import pkg\n\ndef test_offset():\n    pkg.set_offset(5)\n    assert pkg.add(1, 2) == 8\n"}
    for spec in (NO_STOP, {}):
        res = check(files, spec)
        assert res["verdict"] == "fail" and codes(res) == ["pass_to_pass_failed"], res["reasons"]
        assert runs(res) == (["A", "B", "A:rerun", "A:again"] if spec else ["A", "A:rerun", "A:again", "B"]), runs(res)
        t = res["rerun"]["tests"]["tests/test_a.py::test_add"]
        assert (t["first"], t["rerun"], t["again"]) == ("failed", "passed", "failed"), t
        assert res["rerun"]["final"] and res["rerun"]["full_rerun"] and res["rerun"]["flaky"] == []


def test_the_j4_shape_stops_on_the_generated_case_and_is_final_after_one_rerun(check):
    """A case of an unchanged test generated from the file the candidate adds, failing (cs-pyd J4, pilot J4): item 5
    stops the run on it (it is in no baseline), it fails again on its own, final. Before: no stop, the full suite,
    then the lane's whole retry."""
    res = check({"pkg/plugins/beta.py": "X = 1\n"})
    assert res["verdict"] == "fail" and codes(res) == ["failure_not_on_trunk"] and res["reasons"][0]["tests"] == [GENERATED]
    st = res["evidence"]["stopped_early"]
    assert st["hits"] == {GENERATED: "failed"} and "others may too" in res["reasons"][0]["message"]
    assert res["evidence"]["failure_not_on_trunk_total"] == 1 and res["evidence"]["failure_not_on_trunk"][0]["baseline"] == "absent"
    assert runs(res) == ["A", "A:rerun"] and res["rerun"]["final"] and res["rerun"]["tests"][GENERATED]["rerun"] == "failed"
    full = check({"pkg/plugins/beta.py": "X = 1\n"}, NO_STOP)  # the same verdict as the full run gives
    assert codes(full) == codes(res) and full["reasons"][0]["tests"] == [GENERATED] and full["rerun"]["final"]


def test_a_stop_on_a_failure_not_on_trunk_that_passes_on_its_own_runs_the_suite_in_full(check):
    """The generated case fails once (the candidate's has_docstring is wrong on its first call ever) and passes after:
    the stop it caused is not certain, so the suite runs in full and lands, the case named flaky."""
    flaky = {"pkg/plugins/beta.py": '"""Beta."""\n', "pkg/plugins/__init__.py": (
        "import os\n\ndef has_docstring(path):\n    m = os.environ['FLAKY_MARKER']\n    if 'beta' in path and not os.path.exists(m):\n"
        "        open(m, 'w').close()\n        return False\n    with open(path) as f:\n        return f.read().startswith('\"\"\"')\n")}
    res = check(flaky)
    assert res["evidence"]["run_plan"]["single_run"] is True
    assert res["verdict"] == "pass", res["reasons"]
    assert runs(res) == ["A", "A:rerun", "A:again"] and res["evidence"]["runs"][0]["stopped_early"]
    t = res["rerun"]["tests"][GENERATED]
    assert (t["first"], t["rerun"], t["again"]) == ("failed", "passed", "passed") and res["rerun"]["flaky"] == [GENERATED]


def test_a_new_test_failing_does_not_stop_the_run_and_fails_again_on_its_own(check):
    res = check({"tests/test_new.py": "from pkg import add\n\ndef test_new():\n    assert add(1, 1) == 3\n"})
    assert codes(res) == ["new_test_fails_on_candidate"] and "stopped_early" not in res["evidence"]
    assert runs(res) == ["A", "B", "A:rerun"] and res["rerun"]["final"] and res["rerun"]["tests"]["tests/test_new.py::test_new"]["rerun"] == "failed"


def test_a_failure_that_cannot_run_on_its_own_gets_the_whole_suite_again(check):
    res = check({"tests/test_broken.py": "def test_x(:\n    pass\n"})  # a collection error: no test id to rerun
    assert codes(res) == ["failure_not_on_trunk"] and runs(res) == ["A", "A:again"]
    assert res["rerun"]["final"] and res["rerun"]["full_rerun"] and res["rerun"]["tests"]["tests/test_broken.py"]["again"] == "missing"


def test_a_static_reason_is_left_to_the_lane_rule_and_nothing_runs_again(check):
    files = {"pkg/__init__.py": "OFFSET = 0\n\ndef add(a, b):\n    return a - b\n",
             "tests/test_new.py": "from pkg import add\n\ndef test_nothing():\n    add(1, 2)\n"}
    res = check(files, NO_STOP)
    assert "vacuous_test" in codes(res) and "rerun" not in res and not any(r.endswith((":rerun", ":again")) for r in runs(res))


def test_with_no_time_left_for_the_suite_the_lane_keeps_its_retry(check):
    res = check(FLAKY, {**NO_STOP, "timeout_seconds": 14})  # the targeted rerun passes; the suite again does not fit
    assert res["verdict"] == "fail" and runs(res) == ["A", "A:rerun"]
    assert res["rerun"]["final"] is False and res["rerun"]["flaky"] == [] and "no time" in res["rerun"]["why"]


def test_a_flaky_stop_passes_on_its_own_and_the_full_run_lands(check):
    res = check(FLAKY)  # stops on test_add (it passed on trunk), reruns it, runs the suite in full
    assert res["verdict"] == "pass" and runs(res) == ["A", "A:rerun", "A:again"] and res["evidence"]["runs"][0]["stopped_early"]
    assert res["rerun"]["flaky"] == ["tests/test_a.py::test_add"] and res["next_baseline"]["finished"]
