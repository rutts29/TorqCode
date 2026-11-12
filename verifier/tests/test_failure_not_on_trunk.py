"""The rule behind every test rejection: in the candidate's full run no test ends failed, errored or unfinished, and no
file fails to collect, unless trunk's baseline already records it that way. What pass_to_pass (trunk's passing ids)
and fail_to_pass (the static pass's new keys) do not name is failure_not_on_trunk.

The defect (cs-pyd J4, 2026-11-12): an unchanged test parametrised over the capability directories on disk grew a
case from the directory the candidate added; it failed, was in neither set, and the change landed on a red trunk.
Every check here runs through cli.main with real pytest, in both run plans."""
import contextlib
import io
import json
import os
import shutil
import sys

import pytest

from fleet_verifier import __main__ as cli
from helpers import make_tree

# A trunk test parametrised over a directory listing, as pydantic-ai's test_capability_readme_links_source is.
PARITY = """\
import os
import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..", "pkg", "plugins")
NAMES = sorted(n for n in os.listdir(ROOT) if n.endswith(".py") and n != "__init__.py")


@pytest.mark.parametrize("name", NAMES)
def test_plugin_has_a_docstring(name):
    if name.startswith("skip_"):
        pytest.skip("not checked")
    if name.startswith("xf_"):
        pytest.xfail("known")
    with open(os.path.join(ROOT, name)) as f:
        assert f.read().startswith('\"\"\"'), name + " has no docstring"
"""

TRUNK = {
    "pkg/__init__.py": "def add(a, b):\n    return a + b\n",
    "pkg/plugins/__init__.py": "",
    "pkg/plugins/alpha.py": '"""Alpha."""\n',
    "tests/__init__.py": "",
    "tests/test_parity.py": PARITY,
    "tests/test_pkg.py": "from pkg import add\n\ndef test_add():\n    assert add(1, 2) == 3\n\ndef test_zero():\n    assert add(0, 0) == 0\n",
    "tests/test_cases.py": "import pytest\n\n@pytest.mark.parametrize('n', [1, 2])\ndef test_square(n):\n    assert n * n == n ** 2\n",
    "tests/test_feature.py": ("import os, pytest\n\nHAS = os.path.exists(os.path.join(os.path.dirname(__file__), '..', 'pkg', 'feature.py'))\n\n"
                              "@pytest.mark.skipif(not HAS, reason='no feature yet')\ndef test_feature_runs():\n"
                              "    from pkg import feature\n    assert feature.VALUE == 2\n"),
}
GENERATED = "tests/test_parity.py::test_plugin_has_a_docstring[beta.py]"


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEET_DEPS", str(tmp_path / "nodeps"))

    def go(files, trunk_files=None):
        trunk = make_tree(tmp_path / "trunk", {**TRUNK, **(trunk_files or {})})
        cand = tmp_path / "cand"
        shutil.rmtree(cand, ignore_errors=True)
        shutil.copytree(trunk, cand)
        make_tree(cand, files)
        spec = {"test_paths": ["tests"], "timeout_seconds": 120, "baseline": None,
                "env": {"PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}}
        (tmp_path / "spec.json").write_text(json.dumps(spec))
        (tmp_path / "work").mkdir(exist_ok=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main(["check", "--trunk", trunk, "--cand", str(cand), "--spec", str(tmp_path / "spec.json"), "--work", str(tmp_path / "work")])
        shutil.rmtree(tmp_path / "trunk")
        return json.loads(out.getvalue())

    return go


def named(res, code="failure_not_on_trunk"):
    return [t for r in res["reasons"] if r["code"] == code for t in r["tests"]]


def test_a_new_case_of_an_unchanged_test_generated_from_an_added_file_rejects(run):
    # The cs-pyd J4 shape: source only plus a new plugin, one run (the candidate's own tree); before: pass.
    res = run({"pkg/plugins/beta.py": "X = 1\n"})
    assert res["evidence"]["run_plan"]["single_run"] is True
    assert res["verdict"] == "fail", res["reasons"]
    assert named(res) == [GENERATED]
    reason = next(r for r in res["reasons"] if r["code"] == "failure_not_on_trunk")
    assert "did not exist on trunk" in reason["message"] and "generated from the files or data you added" in reason["message"]
    row = res["evidence"]["failure_not_on_trunk"][0]
    assert (row["id"], row["baseline"], row["candidate"]) == (GENERATED, "absent", "failed") and "beta.py has no docstring" in row["message"]
    assert [r["code"] for r in res["reasons"]] == ["failure_not_on_trunk"]  # not also pass_to_pass or a new-test reason


def test_the_same_case_in_the_two_run_plan_reads_tree_a(run):
    # A changed existing test makes it two runs: tree A (trunk's test files on the candidate's source) still collects the
    # generated case. Before: needs_human (existing_test_modified), which a person's approval would have landed.
    res = run({"pkg/plugins/beta.py": "X = 1\n",
               "tests/test_pkg.py": TRUNK["tests/test_pkg.py"].replace("assert add(0, 0) == 0", "assert add(0, 0) == 0 * 5")})
    assert res["evidence"]["run_plan"]["single_run"] is False
    assert res["verdict"] == "fail" and named(res) == [GENERATED], res["reasons"]


def test_a_failing_case_appended_to_a_changed_test_rejects(run):
    # cases_added keeps one run; the test is "changed", so fail_to_pass never rejected it. Before: pass.
    res = run({"tests/test_cases.py": TRUNK["tests/test_cases.py"].replace("[1, 2]", "[1, 2, 'x']")})
    assert res["verdict"] == "fail", res["reasons"]
    assert named(res) == ["tests/test_cases.py::test_square[x]"]


def test_a_test_skipped_on_trunk_that_now_runs_and_fails_rejects(run):
    res = run({"pkg/feature.py": "VALUE = 3\n"})
    assert res["verdict"] == "fail", res["reasons"]
    assert named(res) == ["tests/test_feature.py::test_feature_runs"]
    assert res["evidence"]["failure_not_on_trunk"][0]["baseline"] == "skipped"
    assert "trunk records as skipped" in next(r["message"] for r in res["reasons"] if r["code"] == "failure_not_on_trunk")


def test_a_failure_trunk_already_has_does_not_reject_by_this_rule(run):
    res = run({"pkg/__init__.py": TRUNK["pkg/__init__.py"] + "\nNEW = 1\n"}, trunk_files={"pkg/plugins/beta.py": "X = 1\n"})
    assert res["verdict"] == "pass", res["reasons"]
    assert res["evidence"]["failure_not_on_trunk"] == []
    assert res["next_baseline"]["outcomes"][GENERATED] == "failed"  # trunk's own failure, carried as it was


@pytest.mark.parametrize("name", ["skip_beta.py", "xf_beta.py"])
def test_new_skipped_and_xfailed_cases_do_not_reject(run, name):
    res = run({f"pkg/plugins/{name}": "X = 1\n"})
    assert res["verdict"] == "pass", res["reasons"]
    assert res["next_baseline"]["outcomes"][f"tests/test_parity.py::test_plugin_has_a_docstring[{name}]"] in ("skipped", "xfailed")


def test_a_new_test_file_that_fails_to_collect_rejects(run):
    # No test function the static pass can find (a syntax error): no key, so nothing in fail_to_pass. Before: pass.
    res = run({"tests/test_broken.py": "def test_x(:\n    pass\n"})
    assert res["verdict"] == "fail", res["reasons"]
    assert named(res) == ["tests/test_broken.py"]
    assert res["evidence"]["failure_not_on_trunk"][0]["candidate"] == "collection error"


def test_a_failing_new_test_is_named_once_as_before(run):
    res = run({"tests/test_new.py": "from pkg import add\n\ndef test_new():\n    assert add(1, 1) == 3\n"})
    assert [r["code"] for r in res["reasons"]] == ["new_test_fails_on_candidate"] and res["evidence"]["failure_not_on_trunk"] == []


@pytest.mark.parametrize("files", [
    {"pkg/plugins/beta.py": '"""Beta."""\n'},  # a new case that passes
    {"pkg/feature.py": "VALUE = 2\n"},  # a test skipped on trunk that now runs and passes
])
def test_a_passing_change_still_passes(run, files):
    res = run(files)
    assert res["verdict"] == "pass", res["reasons"]


# The invariant: a verdict that can land never leaves a next baseline with a failure trunk's baseline did not have.
@pytest.mark.parametrize("files", [
    {"pkg/plugins/beta.py": "X = 1\n"},
    {"pkg/plugins/beta.py": "X = 1\n", "tests/test_pkg.py": TRUNK["tests/test_pkg.py"] + "\ndef test_more():\n    assert add(2, 2) == 4\n"},
    {"tests/test_cases.py": TRUNK["tests/test_cases.py"].replace("[1, 2]", "[1, 2, 'x']")},
    {"pkg/feature.py": "VALUE = 3\n"},
    {"tests/test_broken.py": "def test_x(:\n    pass\n"},
    {"pkg/plugins/skip_beta.py": "X = 1\n"},
])
def test_no_landable_verdict_adds_a_failure_to_the_next_baseline(run, files):
    res = run(files)
    nb = res.get("next_baseline")
    if res["verdict"] in ("pass", "needs_human") and nb:
        bad = {k for k, v in nb["outcomes"].items() if v in ("failed", "error", "incomplete")}
        assert bad == set(), (res["verdict"], bad)
        assert not nb["collect_errors"], nb["collect_errors"]


# Tree C runs the changed files by name, which bypasses python_files: a helper module's test_* factory or its import
# error is not something the full suite collects, so it is not a failure of the candidate's full run (finding 9).
HELPERS = {"tests/helpers.py": "def make(x):\n    return x\n"}


@pytest.mark.parametrize("body", [
    "def make(x):\n    return x\n\ndef test_factory(n):\n    return n\n",  # a factory named test_*: a setup error if collected
    "raise ImportError('only imported by the tests that use it')\n",
])
def test_a_changed_helper_module_is_not_judged_as_tests(run, body):
    res = run({"tests/helpers.py": body,
               "tests/test_pkg.py": TRUNK["tests/test_pkg.py"].replace("assert add(0, 0) == 0", "assert add(0, 0) == 0 * 5")},
              trunk_files=HELPERS)
    assert res["evidence"]["run_plan"]["single_run"] is False
    assert res["evidence"]["failure_not_on_trunk"] == [], res["evidence"]["failure_not_on_trunk"]


def test_pass_to_pass_failures_past_its_evidence_cap_are_not_named_twice():
    # p2p's evidence list stops at CAP: the 201st broken trunk test must stay pass_to_pass's, not spill into this code
    from fleet_verifier import verdict
    from fleet_verifier.runner import Run
    ids = [f"tests/t.py::test_{i}" for i in range(250)]
    a = Run(outcomes={i: "failed" for i in ids}, finished=True)
    base = {"outcomes": {i: "passed" for i in ids}}
    p2p = verdict.pass_to_pass(base["outcomes"], a)
    assert len(p2p["failed"]) == verdict.CAP and p2p["failed_total"] == 250
    assert verdict.failures_not_on_trunk(base, verdict.full_result(True, a, a, [], lambda r: True), a, [], []) == []
