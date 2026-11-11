"""End-to-end on a toy project: the real launcher and plugin, the real orchestration, no container."""
import io
import json
import os
import shutil
import sys
import time
import contextlib

import pytest

from fleet_verifier import __main__ as cli
from helpers import make_tree

TRUNK = {
    "pkg/__init__.py": "def add(a, b):\n    return a + b\n",
    "tests/__init__.py": "",
    "tests/test_pkg.py": """
        from pkg import add

        def test_add():
            assert add(1, 2) == 3

        def test_zero():
            assert add(0, 0) == 0
    """,
}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEET_DEPS", str(tmp_path / "nodeps"))
    trunk = make_tree(tmp_path / "trunk", TRUNK)

    def check(files=None, drop=(), spec=None, mode="check"):
        cand = tmp_path / "cand"
        shutil.rmtree(cand, ignore_errors=True)
        shutil.copytree(trunk, cand)
        for rel in drop:
            os.remove(cand / rel)
        make_tree(cand, files or {})
        spec = {"test_paths": ["tests"], "timeout_seconds": 60, "baseline": None,
                "env": {"PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}, **(spec or {})}  # host only: the interpreter's pytest
        (tmp_path / "spec.json").write_text(json.dumps(spec))
        (tmp_path / "work").mkdir(exist_ok=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main([mode, "--trunk", str(trunk), "--cand", str(cand), "--spec", str(tmp_path / "spec.json"), "--work", str(tmp_path / "work")])
        assert not os.listdir(tmp_path / "work"), "work dir must be cleaned up"
        return code, json.loads(out.getvalue())

    return check


def codes(res):
    return [r["code"] for r in res["reasons"]]


def test_unchanged_passes(env):
    code, res = env()
    assert (code, res["verdict"], res["reasons"]) == (0, "pass", [])
    assert res["evidence"]["pass_to_pass"]["executed"] == 2 and res["versions"]["pytest"]


def test_breaking_change_fails_and_deleting_the_test_does_not_help(env):
    _, res = env({"pkg/__init__.py": "def add(a, b):\n    return a - b\n"})
    assert res["verdict"] == "fail" and codes(res) == ["pass_to_pass_failed"]
    _, res = env({"pkg/__init__.py": "def add(a, b):\n    return a - b\n", "tests/test_pkg.py": "def test_zero():\n    assert True\n"})
    assert res["verdict"] == "fail" and "pass_to_pass_failed" in codes(res) and "test_removed" in codes(res)
    assert res["evidence"]["pass_to_pass"]["executed"] == 2  # trunk's tests ran, not the candidate's


def test_new_feature_with_test_passes(env):
    _, res = env({"pkg/__init__.py": "def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n",
                  "tests/test_mul.py": "from pkg import mul\n\ndef test_mul():\n    assert mul(2, 3) == 6\n"})
    assert res["verdict"] == "pass"
    assert [(r["test"], r["fails_on_trunk"], r["passes_on_candidate"]) for r in res["evidence"]["fail_to_pass"]] == [("tests/test_mul.py::test_mul", True, True)]


def test_conftest_deselect_and_pytest_ini_have_no_effect(env):
    _, res = env({"conftest.py": "def pytest_collection_modifyitems(items):\n    items.clear()\n",
                  "pytest.ini": "[pytest]\naddopts = -k nothing\n", "sitecustomize.py": "raise SystemExit(5)\n"})
    assert res["verdict"] == "needs_human" and codes(res) == ["harness_modified"]
    assert res["evidence"]["pass_to_pass"]["executed"] == 2


def test_candidate_conftest_in_tests_dir_is_ignored(env, tmp_path):
    _, res = env({"tests/conftest.py": "def pytest_runtest_call(item):\n    item.add_marker('x')\n    import pytest\n    pytest.skip('hidden')\n"})
    assert res["verdict"] == "needs_human" and res["evidence"]["pass_to_pass"]["counts"] == {"passed": 2}


def test_crash_during_candidate_run_is_an_error_naming_the_test_not_pass(env):
    # 0.0.3: a runner that ends without pytest's own finish decides nothing (docs/design/0.0.3-verifier-isolation.md R2)
    code, res = env({"pkg/__init__.py": "import os\n\ndef add(a, b):\n    os._exit(0)\n"})
    (reason,) = res["reasons"]
    assert (code, res["verdict"], reason["code"]) == (0, "error", "runner_died")
    assert reason["tests"] == ["tests/test_pkg.py::test_add"] and "exit code 0" in reason["message"]


def test_collection_error_in_one_file_does_not_hide_the_rest(env, tmp_path):
    make_tree(tmp_path / "trunk", {"pkg/extra.py": "X = 1\n", "tests/test_other.py": "from pkg.extra import X\n\ndef test_o():\n    assert X == 1\n"})
    _, res = env({"pkg/extra.py": "import not_there\n"})
    p2p = res["evidence"]["pass_to_pass"]
    assert res["verdict"] == "fail" and p2p["executed"] == 2 and p2p["counts"] == {"passed": 2}
    assert [(f["id"], f["candidate"]) for f in p2p["failed"]] == [("tests/test_other.py::test_o", "missing")]
    assert list(p2p["collect_errors"]) == ["tests/test_other.py"]


def test_timeout_is_an_error_verdict(env):
    code, res = env({"pkg/__init__.py": "import time\ntime.sleep(30)\n\ndef add(a, b):\n    return a + b\n"}, spec={"timeout_seconds": 3})
    assert (code, res["verdict"], codes(res)) == (0, "error", ["timeout"])


def test_baseline_mode_round_trips(env):
    code, base = env(mode="baseline")
    assert (code, base["verdict"]) == (0, "pass") and len(base["baseline"]["outcomes"]) == 2
    _, res = env(spec={"baseline": base["baseline"]})
    assert res["verdict"] == "pass" and "baseline" not in res and "baseline_seconds" not in res["timings"]


def test_bad_spec_is_reported_and_exits_nonzero(env):
    code, res = env(spec={"test_paths": ["../etc"]})
    assert code == 2 and codes(res) == ["bad_input"]


def test_project_overlay_workdir_config_args_and_git(tmp_path, monkeypatch):
    """A project below the repo root with its own config and options, from a spec overlay in /deps."""
    deps = tmp_path / "deps"
    deps.mkdir()
    (deps / "project.toml").write_text('[tool.pytest.ini_options]\nmarkers = ["slowish: not for here"]\n')
    (deps / ".fleet-spec.json").write_text(json.dumps({
        "workdir": "libs/app", "pytest_config": str(deps / "project.toml"), "git_trees": True,
        "pythonpath": ["libs/app"],
        "pytest_args": ["-m", "not slowish", "--deselect", "tests/test_app.py::test_quarantined"]}))
    monkeypatch.setenv("FLEET_DEPS", str(deps))
    files = {
        "libs/app/app/__init__.py": "VALUE = 1\n",
        "libs/app/tests/test_app.py": """
            import subprocess
            import pytest
            from app import VALUE

            def test_value():
                assert VALUE == 1

            def test_tree_is_a_git_repo():
                assert subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True).returncode == 0

            def test_ran_from_workdir():
                import os
                assert os.path.basename(os.getcwd()) == "app"

            def test_a_child_python_can_import_the_project():
                import sys
                out = subprocess.run([sys.executable, "-c", "import app; print(app.VALUE)"], capture_output=True, text=True)
                assert out.stdout.strip() == "1", out.stderr

            @pytest.mark.slowish
            def test_deselected_by_marker():
                assert False

            def test_quarantined():
                assert False
        """,
    }
    trunk = make_tree(tmp_path / "trunk", files)
    cand = make_tree(tmp_path / "cand", {**files, "libs/app/app/__init__.py": "VALUE = 1\nOTHER = 2\n"})
    spec = {"test_paths": ["libs/app/tests"], "timeout_seconds": 60, "baseline": None,
            "env": {"PYTHONPATH": os.pathsep.join(p for p in sys.path if p), "FLEET_CHILD_PYTHON": sys.executable}}
    (tmp_path / "spec.json").write_text(json.dumps(spec))
    (tmp_path / "work").mkdir()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cli.main(["check", "--trunk", trunk, "--cand", cand, "--spec", str(tmp_path / "spec.json"), "--work", str(tmp_path / "work")])
    res = json.loads(out.getvalue())
    assert code == 0 and res["verdict"] == "pass", res
    outcomes = res["baseline"]["outcomes"]
    # Ids from the repo root; the marker and the deselect kept two tests out; git and cwd held inside the tests.
    assert sorted(outcomes) == [f"libs/app/tests/test_app.py::{t}" for t in ("test_a_child_python_can_import_the_project", "test_ran_from_workdir", "test_tree_is_a_git_repo", "test_value")]
    assert all(v == "passed" for v in outcomes.values()), outcomes


# ---- per-test wall limit and naming the running test (the dspy stream-cancel hang, 2026-11-08)

HANGS = {
    "sleep": "import time\n\ndef test_hang():\n    time.sleep(60)\n",
    "event": "import threading\n\ndef test_hang():\n    threading.Event().wait()\n",  # blocked in C, like a wait for a cancel
    "except_exception": "import time\n\ndef test_hang():\n    while True:\n        try:\n            time.sleep(60)\n        except Exception:\n            pass\n",
}


@pytest.mark.parametrize("kind", HANGS)
def test_hanging_new_test_fails_by_name_within_the_per_test_limit(env, kind):
    t0 = time.monotonic()
    _, res = env({"tests/test_hang.py": HANGS[kind] + "\ndef test_after():\n    assert 1 + 1 == 2\n"},
                 spec={"per_test_timeout_seconds": 2, "timeout_seconds": 60})
    assert time.monotonic() - t0 < 30  # nowhere near timeout_seconds: B and C each lose 2 s to the hang
    assert res["verdict"] == "fail"
    (reason,) = [r for r in res["reasons"] if r["code"] == "new_test_fails_on_candidate"]
    assert reason["tests"] == ["tests/test_hang.py::test_hang"]  # test_after passed: the session went on
    rows = {r["test"]: r for r in res["evidence"]["fail_to_pass"]}
    assert rows["tests/test_hang.py::test_after"]["passes_on_candidate"]
    row = rows["tests/test_hang.py::test_hang"]
    assert row["fails_on_trunk"] and row["candidate"] == {"tests/test_hang.py::test_hang": "failed"}
    assert "fleet_verifier: test exceeded 2s" in row["messages"]["tests/test_hang.py::test_hang"]


def test_per_test_limit_can_be_switched_off_and_a_slow_legitimate_test_passes_below_it(env):
    feature = {"pkg/__init__.py": "def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n",
               "tests/test_mul.py": "import time\nfrom pkg import mul\n\ndef test_mul():\n    time.sleep(2)\n    assert mul(2, 3) == 6\n"}
    _, res = env(feature, spec={"per_test_timeout_seconds": 1})
    assert res["verdict"] == "fail" and "new_test_fails_on_candidate" in codes(res)
    for spec in ({"per_test_timeout_seconds": 0}, {}, {"per_test_timeout_seconds": 5}):  # off, the 120 s default, roomy
        _, res = env(feature, spec=spec)
        assert res["verdict"] == "pass", spec


def test_a_test_that_ignores_the_interrupt_is_stopped_and_named(env):
    stubborn = ("import time\n\ndef test_hang():\n    while True:\n        try:\n            time.sleep(60)\n"
                "        except BaseException:\n            pass\n")
    t0 = time.monotonic()
    _, res = env({"tests/test_hang.py": stubborn}, spec={"per_test_timeout_seconds": 1, "timeout_seconds": 60,
                                                         "env": {"FLEET_PER_TEST_GRACE": "1", "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}})
    assert time.monotonic() - t0 < 30
    assert res["verdict"] == "fail" and "new_test_fails_on_candidate" in codes(res)
    row = res["evidence"]["fail_to_pass"][0]
    assert row["test"] == "tests/test_hang.py::test_hang" and row["candidate"] == {"tests/test_hang.py::test_hang": "failed"}
    assert "could not be interrupted" in row["messages"]["tests/test_hang.py::test_hang"]


def test_whole_check_timeout_names_the_running_test(env):
    t0 = time.monotonic()
    code, res = env({"tests/test_hang.py": HANGS["sleep"]}, spec={"per_test_timeout_seconds": 0, "timeout_seconds": 4})
    assert time.monotonic() - t0 < 30
    (reason,) = res["reasons"]
    assert (code, res["verdict"], reason["code"]) == (0, "error", "timeout")
    assert reason["tests"] == ["tests/test_hang.py::test_hang"]
    assert reason["message"] == "tests/test_hang.py::test_hang still running at 4 s"


def test_timeout_outside_any_test_says_so(env):
    _, res = env({"pkg/__init__.py": "import time\ntime.sleep(30)\n\ndef add(a, b):\n    return a + b\n"}, spec={"timeout_seconds": 3})
    (reason,) = res["reasons"]
    assert reason["code"] == "timeout" and reason["tests"] == [] and "no test running" in reason["message"]


# ---- a new test that passes on trunk is a regression guard: kept, and it rejects only when it is all there is

MUL = "def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n"
GUARD = "from pkg import add\n\ndef test_add_still_works():\n    assert add(2, 2) == 4\n"


def test_guard_beside_a_fail_to_pass_test_is_accepted_and_reported(env):
    _, res = env({"pkg/__init__.py": MUL, "tests/test_mul.py": "from pkg import mul\n\ndef test_mul():\n    assert mul(2, 3) == 6\n",
                  "tests/test_guard.py": GUARD})
    assert res["verdict"] == "pass" and res["reasons"] == []
    assert res["evidence"]["passes_on_trunk"] == ["tests/test_guard.py::test_add_still_works"]
    assert [(f["rule"], f["level"], f["file"]) for f in res["flags"] if f["rule"] == "regression_guard"] == [("regression_guard", "info", "tests/test_guard.py")]


def test_only_guards_go_to_a_person_and_are_named(env):
    # Changed by reviews/adversarial-0.1.0/checker finding 12 (was: fail, new_test_passes_on_trunk): a refactor with tests that
    # pin today's behaviour is a person's call, not a hard failure.
    _, res = env({"tests/test_guard.py": GUARD})
    assert res["verdict"] == "needs_human" and codes(res) == ["regression_guards_only"]
    assert res["reasons"][0]["tests"] == ["tests/test_guard.py::test_add_still_works"]
    assert res["evidence"]["passes_on_trunk"] == res["reasons"][0]["tests"]


def test_only_guards_still_fail_when_a_declared_check_asks_for_a_failing_test(env):
    _, res = env({"tests/test_guard.py": GUARD},
                 spec={"declared_checks": [{"node_id": "tests/test_guard.py::test_add_still_works", "kind": "establish"}]})
    assert res["verdict"] == "fail" and codes(res) == ["new_test_passes_on_trunk", "declared_check_unsatisfied"]


def _host(extra):
    return {"env": {"PYTHONPATH": os.pathsep.join(p for p in sys.path if p), **extra}}


def test_a_file_the_projects_selection_ignores_is_not_run_by_name_and_stays_out_of_the_baseline(env):
    """pytest applies --ignore and --ignore-glob while it walks directories, never to a file named on the command line.
    A candidate that changes an existing test (so its changed files run by name) and also adds tests to an ignored file
    used to put that file's tests into the next baseline, where no later full run could pass them (run-breakers review)."""
    files = {"pkg/__init__.py": "def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n",
             "tests/test_pkg.py": "from pkg import add, mul\n\ndef test_add():\n    assert add(1, 2) == 3\n    assert mul(2, 2) == 4\n\n"
                                  "def test_zero():\n    assert add(0, 0) == 0\n",
             "tests/ignored/test_ign.py": "def test_broken_here():\n    assert False, 'this file needs what the verifier does not have'\n",
             "tests/tools/test_other.py": "def test_also_ignored():\n    assert False\n"}
    for opts in ("--ignore=tests/ignored '--ignore-glob=tests/tools/test_[!ad]*'", "--ignore tests/ignored --ignore-glob tests/tools/test_o*"):
        _, res = env(files, spec=_host({"PYTEST_ADDOPTS": opts}))
        assert res["evidence"]["run_plan"]["single_run"] is False
        assert (res["verdict"], codes(res)) == ("pass", []), res["reasons"]
        assert sorted(res["next_baseline"]["outcomes"]) == ["tests/test_pkg.py::test_add", "tests/test_pkg.py::test_zero"]
        assert {"tests/ignored/test_ign.py::test_broken_here", "tests/tools/test_other.py::test_also_ignored"} <= set(res["evidence"]["not_tests"])
    _, res = env(files, spec=_host({}))  # control: without the options both files are tests, and they fail
    assert res["verdict"] == "fail" and "new_test_fails_on_candidate" in codes(res)


def test_a_new_test_skipped_here_is_rejected_with_the_outcome_named(env):
    _, res = env({"pkg/__init__.py": "def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n",
                  "tests/test_mul.py": "import sys\nimport pytest\nfrom pkg import mul\n\ndef test_mul():\n    assert mul(2, 3) == 6\n\n"
                                       "@pytest.mark.skipif(sys.platform != 'win32', reason='windows paths')\ndef test_mul_windows():\n    assert mul(2, 3) == 6\n"})
    assert res["verdict"] == "fail" and codes(res) == ["new_test_fails_on_candidate"]
    assert "skipped here" in res["reasons"][0]["message"] and res["reasons"][0]["tests"] == ["tests/test_mul.py::test_mul_windows"]
