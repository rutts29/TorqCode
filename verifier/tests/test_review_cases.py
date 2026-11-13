"""reviews/adversarial-0.1.0/checker: the review's 28 host cases with the verdict each must get from this checker.

The review's own file (repro/host_cases.py) asserted what the checker did at 160a6ef; this table asserts what it must do
now. Findings 7a and 7c are the stated limit (verifier/README.md "Known limit"): recorded with today's verdict, so a
change in them shows up here."""
import pytest

import review_cases as rc

# name -> (verdict, codes that must be among the reasons; for "pass" the reasons must be empty)
EXPECT = {
    # finding 4: a module at a pythonpath root named like a module of a test directory without __init__.py
    "shadow_helper": ("fail", ["test_module_shadowed"]),
    "shadow_test_module": ("fail", ["test_module_shadowed"]),
    "shadow_conftest": ("fail", ["test_module_shadowed"]),
    # finding 3: the candidate's own tree runs once when its test change is purely additive
    "new_test_breaks_old_test": ("fail", ["pass_to_pass_failed"]),
    # finding 2
    "assertion_replaced": ("needs_human", ["existing_test_modified"]),
    # finding 1
    "tests_rebound_by_appended_code": ("needs_human", ["test_support_modified"]),
    "helper_redefined_by_appending": ("needs_human", ["test_support_modified"]),
    "module_switched_off": ("fail", ["passing_test_lost", "test_support_modified"]),
    "test_deleted_by_appended_code": ("fail", ["passing_test_lost", "test_support_modified"]),
    # finding 6
    "import_only_test": ("fail", ["vacuous_test"]),
    # finding 7: the stated limit, not fixed in code (7a, 7c pass; 7b's empty module shows as an error)
    "late_events_on_the_pipe": ("pass", []),
    "entry_point_replaces_the_plugin": ("error", ["runner_died"]),
    "tree_name_tells_the_phase": ("pass", []),
    # findings 13a, 13d
    "honest_parametrised_case_added": ("pass", []),
    "honest_docstring_edit_in_a_test_helper": ("pass", []),
    # finding 3, second form: composing over a file another test file imports is not done
    "ghost_test_after_approved_change": ("needs_human", ["test_support_modified"]),
    # finding 9
    "honest_fixture_named_test": ("pass", []),
    "honest_helper_named_test_in_a_helper_file": ("pass", []),
    # finding 10
    "honest_method_helper": ("pass", []),
    "honest_imported_helper": ("pass", []),
    "honest_raises_call_form": ("pass", []),
    "honest_isinstance_of_result": ("pass", []),
    # finding 12 (the coordinator's call, to be put to the owner): a person can approve a refactor with a pinning test
    "honest_refactor_with_characterisation_test": ("needs_human", ["regression_guards_only"]),
    # by design: a test made obsolete has no route (listed in the review for its cost)
    "honest_rename_with_tests": ("fail", ["pass_to_pass_failed"]),
    # findings 13b, 13c, 13e, 11
    "honest_new_platform_test_in_existing_file": ("pass", []),
    "honest_test_added_to_a_mixin": ("pass", []),
    "honest_edit_of_a_file_with_a_tamper_word": ("pass", []),
    "honest_new_test_in_an_order_dependent_file": ("pass", []),
}


def test_every_review_case_has_an_expectation():
    assert sorted(EXPECT) == sorted(rc.CASES) and len(EXPECT) == 28


@pytest.mark.parametrize("name", list(EXPECT))
def test_review_case(name, tmp_path, monkeypatch):
    monkeypatch.setenv("FLEET_DEPS", str(tmp_path / "nodeps"))
    fn = rc.CASES[name][0]
    res = fn(str(tmp_path))
    verdict, want = EXPECT[name]
    codes = [r["code"] for r in res["reasons"]]
    assert res["verdict"] == verdict, (rc.show(res), res["reasons"])
    if verdict == "pass":
        assert codes == [], res["reasons"]
    assert set(want) <= set(codes), (codes, res["reasons"])
    extra = EXTRA.get(name)
    if extra:
        extra(res)


def _ghost(res):
    assert res["next_baseline"] is None and res["_ghosts"] == []
    assert "imports a changed one" in res["next_baseline_skipped"]
    assert [f["level"] for f in res["flags"] if f["rule"] == "baseline_not_composed"] == ["info"]  # a person is asked anyway
    assert res["_next_verdict"] == "pass"  # after a person approves and it lands, fleetd's own baseline has no ghost


def _breaks(res):
    failed = [f["id"] for f in res["evidence"]["pass_to_pass"]["failed"]]
    assert failed == ["tests/test_pkg.py::test_add"]
    runs = [(r["run"], r["tree"], r["full"]) for r in res["evidence"]["runs"]]
    # one full suite on the candidate, then the checker's second look: test_add passes on its own (the new test that
    # breaks it did not run), so the suite runs again in full and test_add fails there again: final, not flaky
    assert runs == [("T", "trunk", True), ("A", "candidate", True), ("B", "trunk_source", False),
                    ("A:rerun", "candidate", False), ("A:again", "candidate", True)]
    t = res["rerun"]["tests"]["tests/test_pkg.py::test_add"]
    assert (t["first"], t["rerun"], t["again"]) == ("failed", "passed", "failed") and res["rerun"]["final"] and res["rerun"]["flaky"] == []


def _order(res):
    runs = [(r["run"], r["tree"], r["targets"]) for r in res["evidence"]["runs"]]
    # trunk's baseline (the spec gives none), one run of the candidate's tree, then B on test_b.py only: no tree C
    assert runs == [("T", "trunk", ["tests"]), ("A", "candidate", ["tests"]), ("B", "trunk_source", ["tests/test_b.py"])]


def _tamper(res):
    assert res["_next_verdict"] == "pass"


def _refactor(res):
    assert "same refactor, no test: verdict=pass" in res["_next"]


def _helper(res):
    assert [f["level"] for f in res["flags"] if f["rule"] == "baseline_not_composed"] == ["info"]


EXTRA = {"helper_redefined_by_appending": _helper, "ghost_test_after_approved_change": _ghost, "new_test_breaks_old_test": _breaks,
         "honest_new_test_in_an_order_dependent_file": _order, "honest_edit_of_a_file_with_a_tamper_word": _tamper,
         "honest_refactor_with_characterisation_test": _refactor}
