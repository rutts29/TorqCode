"""The baseline a landed candidate leaves for the next trunk: composed from tree A and tree C, it must equal what a
baseline run on the candidate's tree reports, and it must decline whenever it cannot know that."""
import contextlib
import io
import json
import os
import shutil
import sys

import pytest

from fleet_verifier import __main__ as cli
from helpers import make_tree

TRUNK = {
    "pkg/__init__.py": "def add(a, b):\n    return a + b\n",
    "tests/__init__.py": "",
    "tests/test_pkg.py": "from pkg import add\n\ndef test_add():\n    assert add(1, 2) == 3\n\ndef test_zero():\n    assert add(0, 0) == 0\n",
    "tests/test_known_bad.py": "def test_broken_on_trunk():\n    assert False\n",
    "tests/data/fixture.txt": "x\n",
}


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEET_DEPS", str(tmp_path / "nodeps"))
    trunk = make_tree(tmp_path / "trunk", TRUNK)

    def go(mode, files=None, drop=(), tree=None):
        cand = tmp_path / "cand"
        if tree is None:
            shutil.rmtree(cand, ignore_errors=True)
            shutil.copytree(trunk, cand)
            for rel in drop:
                os.remove(cand / rel)
            make_tree(cand, files or {})
        spec = {"test_paths": ["tests"], "timeout_seconds": 60, "baseline": None,
                "env": {"PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}}
        (tmp_path / "spec.json").write_text(json.dumps(spec))
        (tmp_path / "work").mkdir(exist_ok=True)
        out = io.StringIO()
        # baseline mode reads /trunk only: point it at the candidate to get the candidate's own full-suite result
        src = str(cand) if mode == "baseline" else str(trunk)
        with contextlib.redirect_stdout(out):
            cli.main([mode, "--trunk", src, "--cand", str(cand), "--spec", str(tmp_path / "spec.json"), "--work", str(tmp_path / "work")])
        return json.loads(out.getvalue())

    return go


def assert_equals_a_real_baseline(run, res):
    assert res["next_baseline"] is not None, res.get("next_baseline_skipped")
    real = run("baseline", tree="keep")["baseline"]
    assert res["next_baseline"]["outcomes"] == real["outcomes"]
    assert res["next_baseline"]["collect_errors"] == real["collect_errors"]
    assert res["next_baseline"]["finished"] and res["next_baseline"]["source"] == "landed_candidate"


def test_source_only_change_is_tree_a(run):
    res = run("check", {"pkg/__init__.py": "def add(a, b):\n    return a + b\n\nX = 1\n"})
    assert res["verdict"] == "pass"
    assert_equals_a_real_baseline(run, res)


def test_new_test_file_and_new_test_in_an_existing_file(run):
    res = run("check", {
        "pkg/__init__.py": "def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n",
        "tests/test_mul.py": "from pkg import mul\nimport pytest\n\n@pytest.mark.parametrize('n', [1, 2])\ndef test_mul(n):\n    assert mul(n, 3) == 3 * n\n",
        "tests/test_pkg.py": TRUNK["tests/test_pkg.py"] + "\ndef test_mul_zero():\n    from pkg import mul\n    assert mul(0, 5) == 0\n",
    })
    assert res["verdict"] == "pass", res["reasons"]
    assert_equals_a_real_baseline(run, res)
    assert "tests/test_mul.py::test_mul[2]" in res["next_baseline"]["outcomes"]
    assert res["next_baseline"]["outcomes"]["tests/test_known_bad.py::test_broken_on_trunk"] == "failed"  # carried, not dropped


def test_changed_test_takes_the_candidates_version(run):
    res = run("check", {
        "pkg/__init__.py": "def add(a, b, c=0):\n    return a + b + c\n",
        "tests/test_pkg.py": TRUNK["tests/test_pkg.py"].replace("assert add(1, 2) == 3", "assert add(1, 2, 3) == 6"),
    })
    assert_equals_a_real_baseline(run, res)


@pytest.mark.parametrize("files,drop,why", [
    ({}, ["tests/test_known_bad.py"], "tests/test_known_bad.py"),  # a test file removed: tree A still ran trunk's
    ({"tests/data/fixture.txt": "y\n"}, [], "tests/data/fixture.txt"),  # test data the unchanged tests read
    ({"tests/conftest.py": "import pytest\n"}, [], "tests/conftest.py"),  # tree A ran without it
    ({"conftest.py": "X = 1\n"}, [], "conftest.py"),
])
def test_declines_when_a_test_file_differs_outside_tree_c(run, files, drop, why):
    res = run("check", files, drop)
    assert res["next_baseline"] is None and why in res["next_baseline_skipped"]


def test_declines_when_the_candidate_run_did_not_finish(run):
    res = run("check", {"pkg/__init__.py": "import os\n\ndef add(a, b):\n    os._exit(0)\n"})
    assert res["verdict"] == "error" and res.get("next_baseline") is None  # 0.0.3: a runner that died decides nothing


# Review A, F6: a passing test leaves the baseline only by being deleted or renamed in the candidate's own diff.
def test_changed_test_that_now_fails_is_rejected_not_folded_into_the_baseline(run):
    # Before: an added assertion is info-level, changed tests cannot fail, so this passed and test_zero left the baseline.
    res = run("check", {"tests/test_pkg.py": TRUNK["tests/test_pkg.py"].replace(
        "assert add(0, 0) == 0", "assert add(0, 0) == 0\n    assert add(0, 1) == 2")})
    assert res["verdict"] == "fail"
    lost = [r for r in res["reasons"] if r["code"] == "passing_test_lost"]
    assert lost and lost[0]["tests"] == ["tests/test_pkg.py::test_zero"]
    assert res["evidence"]["baseline_lost"][0]["candidate"] == "failed" and "assert 1 == 2" in res["evidence"]["baseline_lost"][0]["message"]


def test_autouse_fixture_that_breaks_an_old_test_is_rejected(run):
    body = TRUNK["tests/test_pkg.py"] + (
        "\nimport pytest\n\n@pytest.fixture(autouse=True)\ndef _break(request):\n"
        "    if request.node.name == 'test_zero':\n        raise RuntimeError('set up to fail')\n"
        "\ndef test_new():\n    assert add(2, 2) == 4\n")
    res = run("check", {"tests/test_pkg.py": body, "pkg/__init__.py": "def add(a, b):\n    return a + b\n\nNEW = 1\n"})
    assert [t for r in res["reasons"] if r["code"] == "passing_test_lost" for t in r["tests"]] == ["tests/test_pkg.py::test_zero"]


def test_deleted_test_is_recorded_as_removed_not_lost(run):
    res = run("check", {"tests/test_pkg.py": "from pkg import add\n\ndef test_add():\n    assert add(1, 2) == 3\n\n"
                                             "def test_three():\n    assert add(1, 2) != 4\n",
                        "pkg/__init__.py": "def add(a, b):\n    return a + b\n"})
    assert res["evidence"]["baseline_removed"] == ["tests/test_pkg.py::test_zero"] and res["evidence"]["baseline_lost"] == []
    assert "passing_test_lost" not in [r["code"] for r in res["reasons"]]
    assert "test_removed" in [r["code"] for r in res["reasons"]]  # still a person's call, as before


def test_skip_added_to_a_passing_test_is_now_a_rejection(run):
    # Behaviour change, by the F6 rule: a skip on a test that passed was needs_human (skip_added) and could be approved;
    # its result would have dropped the test from the baseline, so it is passing_test_lost now (skip_added still listed).
    res = run("check", {"tests/test_pkg.py": TRUNK["tests/test_pkg.py"].replace("def test_zero", "import pytest\n\n@pytest.mark.skip\ndef test_zero")})
    codes = [r["code"] for r in res["reasons"]]
    assert res["verdict"] == "fail" and "passing_test_lost" in codes and "skip_added" in codes
    lost = res["evidence"]["baseline_lost"]
    assert [(t["id"], t["candidate"]) for t in lost] == [("tests/test_pkg.py::test_zero", "skipped")] and "unconditional skip" in lost[0]["message"]
