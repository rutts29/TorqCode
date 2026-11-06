from fleet_verifier import verdict
from fleet_verifier.runner import Run


def run(outcomes, finished=True, messages=None):
    return Run(outcomes=outcomes, messages=messages or {}, finished=finished)


def test_baseline_pass_that_did_not_report_is_a_failure():
    base = {"a": "passed", "b": "passed", "c": "failed", "d": "skipped"}
    p2p = verdict.pass_to_pass(base, run({"a": "passed", "c": "passed"}))
    assert [(f["id"], f["candidate"]) for f in p2p["failed"]] == [("b", "missing")]
    assert p2p["baseline_passed"] == 2 and p2p["executed"] == 2


def test_incomplete_and_error_and_skipped_are_not_passes():
    base = {"a": "passed", "b": "passed", "c": "passed", "d": "passed"}
    p2p = verdict.pass_to_pass(base, run({"a": "incomplete", "b": "error", "c": "skipped", "d": "xpassed"}))
    assert sorted(f["id"] for f in p2p["failed"]) == ["a", "b", "c"]


def test_fail_to_pass_rows():
    trunk = run({"f.py::test_a": "failed", "f.py::test_b[1]": "passed", "f.py::test_b[2]": "passed"})
    cand = run({"f.py::test_a": "passed", "f.py::test_b[1]": "passed", "f.py::test_b[2]": "passed", "f.py::test_c": "failed"})
    rows = {r["test"]: r for r in verdict.fail_to_pass(["f.py::test_a", "f.py::test_b", "f.py::test_c", "f.py::test_d"], {k: "new" for k in "f.py::test_a f.py::test_b f.py::test_c f.py::test_d".split()}, trunk, cand)}
    assert rows["f.py::test_a"]["fails_on_trunk"] and rows["f.py::test_a"]["passes_on_candidate"]
    assert not rows["f.py::test_b"]["fails_on_trunk"]
    assert not rows["f.py::test_c"]["passes_on_candidate"]
    assert not rows["f.py::test_d"]["passes_on_candidate"] and rows["f.py::test_d"]["fails_on_trunk"]


def test_precedence_fail_over_needs_human_over_pass():
    p2p = {"failed_total": 0, "failed": []}
    human = [{"rule": "harness_modified", "level": "needs_human", "file": "conftest.py", "line": None, "detail": "added"}]
    info = [{"rule": "assertion_added", "level": "info", "file": "t.py", "line": 1, "detail": "x"}]
    assert verdict.decide(info, [], p2p, [], [], True)[0] == "pass"
    assert verdict.decide(human + info, [], p2p, [], [], True)[0] == "needs_human"
    bad = {"failed_total": 1, "failed": [{"id": "a"}]}
    v, reasons = verdict.decide(human, [], bad, [], [], True)
    assert v == "fail" and [r["code"] for r in reasons] == ["pass_to_pass_failed", "harness_modified"]
    assert verdict.decide([], [{"file": "t.py", "line": 3, "test": "t.py::test_x", "rule": "hasattr"}], p2p, [], [], True)[0] == "fail"
    assert verdict.decide([], [], p2p, [], [], False)[1][0]["code"] == "candidate_run_crashed"


def test_changed_tests_that_pass_on_trunk_do_not_fail():
    rows = [{"test": "t.py::test_a", "status": "changed", "fails_on_trunk": False, "passes_on_candidate": True}]
    assert verdict.decide([], [], {"failed_total": 0, "failed": []}, rows, [], True)[0] == "pass"
