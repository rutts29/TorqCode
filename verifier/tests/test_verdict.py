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


def test_timeout_reason_names_running_tests():
    from fleet_verifier.verdict import timeout_reason
    r = timeout_reason(["tests/x.py::test_y"], 900.2)
    assert r == {"code": "timeout", "message": "tests/x.py::test_y still running at 900 s", "tests": ["tests/x.py::test_y"]}
    many = timeout_reason([f"t.py::t{i}" for i in range(8)], 30)
    assert many["message"].endswith("t.py::t4 and 3 more still running at 30 s") and len(many["tests"]) == 8
    assert "no test running" in timeout_reason([], 30)["message"]


def test_guard_that_passes_on_trunk_rejects_only_when_nothing_new_fails_on_trunk():
    p2p = {"failed_total": 0, "failed": []}
    fix = {"test": "t.py::test_fix", "status": "new", "fails_on_trunk": True, "passes_on_candidate": True}
    guard = {"test": "t.py::test_still_works", "status": "new", "fails_on_trunk": False, "passes_on_candidate": True}
    assert verdict.passes_on_trunk([fix, guard]) == ["t.py::test_still_works"]
    assert verdict.decide([], [], p2p, [fix, guard], [], True) == ("pass", [])  # the guard is information
    v, reasons = verdict.decide([], [], p2p, [guard], [], True)  # only guards: a refactor's pinning test, a person's call (finding 12)
    assert v == "needs_human" and [(r["code"], r["tests"]) for r in reasons] == [("regression_guards_only", ["t.py::test_still_works"])]
    est = [{"node_id": "t.py::test_still_works", "kind": "establish", "ok": False, "why": "passes on trunk"}]
    v, reasons = verdict.decide([], [], p2p, [guard], est, True)  # the task asked for a failing test: still a hard failure
    assert v == "fail" and [r["code"] for r in reasons] == ["new_test_passes_on_trunk", "declared_check_unsatisfied"]
    changed_fails = {"test": "t.py::test_old", "status": "changed", "fails_on_trunk": True, "passes_on_candidate": True}
    assert verdict.decide([], [], p2p, [changed_fails, guard], [], True)[0] == "pass"  # a sharpened test that fails on trunk counts
    changed_passes = {"test": "t.py::test_old", "status": "changed", "fails_on_trunk": False, "passes_on_candidate": True}
    assert verdict.decide([], [], p2p, [changed_passes], [], True)[0] == "pass"  # no new test: nothing to reject
    assert verdict.decide([], [], p2p, [changed_passes, guard], [], True)[0] == "needs_human"
    broken = {**fix, "passes_on_candidate": False}
    assert [r["code"] for r in verdict.decide([], [], p2p, [broken, guard], [], True)[1]] == ["new_test_fails_on_candidate"]


def test_carried_test_failing_is_a_trunk_regression_not_the_candidates_p2p():
    p2p = {"failed_total": 2, "failed": [{"id": "t.py::test_reg"}, {"id": "t.py::test_mine"}]}
    v, reasons = verdict.decide([], [], p2p, [], [], True, carried={"t.py::test_reg": {"outcome": "failed", "since": "abc123"}})
    assert v == "fail"
    assert [(r["code"], r["tests"]) for r in reasons] == [("pass_to_pass_failed", ["t.py::test_mine"]), ("trunk_regression", ["t.py::test_reg"])]
    assert "abc123" in reasons[1]["message"] and reasons[0]["message"].startswith("1 test(s)")


def test_baseline_losses_split_removed_from_lost():
    base = {"a::t1": "passed", "a::t2": "passed", "a::t3[x]": "passed", "a::t4": "failed", "a::t5": "passed"}
    nxt = {"a::t1": "failed", "a::t3[y]": "passed", "a::t5": "skipped"}
    removed, lost = verdict.baseline_losses(base, nxt, lambda k: k == "a::t2", {"a::t3"})
    assert removed == ["a::t2", "a::t3[x]"] and lost == ["a::t1", "a::t5"]
