import textwrap

import pytest

from fleet_verifier import testdiff
from fleet_verifier.verdict import ids_for
from helpers import make_tree

BASE = textwrap.dedent("""
    import pytest
    from pkg import add

    def test_add():
        assert add(1, 2) == 3
        assert add(0, 0) == 0

    def test_raises():
        with pytest.raises(TypeError):
            add(1, None)

    class TestK:
        def test_m(self):
            assert add(2, 2) == 4
""").lstrip("\n")


def analyse(tmp_path, trunk_files, cand_files, **kw):
    t = make_tree(tmp_path / "t", trunk_files)
    c = make_tree(tmp_path / "c", cand_files)
    return testdiff.analyse(t, c, ["tests"], **kw)


def rules(res, level=None):
    return sorted(f["rule"] for f in res["flags"] if level in (None, f["level"]))


def new_test(body, imports="from pkg import add\nimport pkg\n"):
    return {"tests/test_pkg.py": BASE, "tests/test_new.py": imports + "\n\n" + body}


@pytest.mark.parametrize("body,rule", [
    ("def test_x():\n    assert hasattr(pkg, 'add')", "hasattr"),
    ("def test_x():\n    assert callable(add)", "callable"),
    ("def test_x():\n    assert isinstance(add, object)", "isinstance"),
    ("def test_x():\n    assert True", "assert_constant"),
    ("def test_x():\n    assert add is not None", "is_not_none"),
    ("def test_x():\n    assert pkg.add is not None", "is_not_none"),
    ("def test_x():\n    assert hasattr(pkg, 'a') and callable(add)", "hasattr"),
    ("def test_x():\n    import pkg.sub", "no_assertion"),
    ("def test_x():\n    pass", "no_assertion"),
    ("def test_x():\n    add(1, 2)", "no_assertion"),
    ("class TestN:\n    def test_x(self):\n        assert hasattr(pkg, 'add')", "hasattr"),
])
def test_vacuous_new_tests_are_rejected(tmp_path, body, rule):
    res = analyse(tmp_path, {"tests/test_pkg.py": BASE}, new_test(body))
    assert [(v["rule"], v["file"]) for v in res["vacuous"]] == [(rule, "tests/test_new.py")]
    assert res["vacuous"][0]["line"] >= 4


# Review A, F5 (reviews/adversarial-v0.0.1/A-threat-model.md): the seven tests its run of the analyser let through or
# only flagged, each a test of a new name that never calls it. All are vacuous now, each with a rule that names why.
@pytest.mark.parametrize("body,rule", [
    ("def test_new_thing_exists():\n    assert add == add", "self_comparison"),
    ("def test_new_thing_named():\n    assert add.__name__ == 'add'", "name_check"),
    ("def test_new_thing_module():\n    assert pkg.add.__module__ == 'pkg'", "name_check"),
    ("def test_new_thing_listed():\n    assert [add]", "assert_constant"),
    ("def test_new_thing_counted():\n    assert len([add]) == 1", "constant_comparison"),
    ("def test_new_thing_not_not():\n    assert not not add", "bare_name"),
    ("def test_new_thing_checked():\n    check_new_thing()\n\ndef check_new_thing():\n    pass", "no_assertion"),
    ("def test_new_thing_checked():\n    check_new_thing()\n\ndef check_new_thing():\n    assert True", "no_assertion"),
    ("def test_x():\n    assert 1 == 1", "self_comparison"),
    ("def test_x():\n    assert len((add, pkg)) == 2", "constant_comparison"),
    ("def test_x():\n    assert (add, pkg)", "assert_constant"),
])
def test_review_a_f5_import_only_tests_are_rejected(tmp_path, body, rule):
    res = analyse(tmp_path, {"tests/test_pkg.py": BASE}, new_test(body))
    assert [(v["rule"], v["test"].split("::")[1]) for v in res["vacuous"]] == [(rule, body.split("(")[0][4:])]


@pytest.mark.parametrize("body", [
    "def test_x():\n    assert Style() == Style()",  # equality of two built values runs the code
    "def test_x():\n    assert add(1, 2) == add(2, 1)",
    "def test_x():\n    assert type(add(1, 2)).__name__ == 'int'",  # __name__ of a computed value
    "def test_x():\n    assert MAX == 3",  # a new constant's value is a value
    "def test_x():\n    assert len(add(1, 2)) == 1",
    "def test_x():\n    assert []  == add(0, 0)",
    "def test_x():\n    check_sum(add(1, 2))\n\ndef check_sum(v):\n    if v != 3:\n        raise AssertionError(v)",  # raises
    "def test_x():\n    check_twice(add(1, 2))\n\ndef check_twice(v):\n    check_sum(v)\n\ndef check_sum(v):\n    assert v == 3",
    "def test_x():\n    assert_ok(add(1, 2))\n\ndef assert_ok(r):\n    assert r",  # a helper's checks are on its arguments
    "def test_x():\n    check_output(['true'])",  # an imported check_* keeps counting by name
])
def test_review_a_f5_rule_keeps_ordinary_tests(tmp_path, body):
    imports = "import pytest\nfrom pkg import add, MAX, Style\nimport pkg\nfrom subprocess import check_output"
    res = analyse(tmp_path, {"tests/test_pkg.py": BASE}, new_test(body, imports=imports))
    assert res["vacuous"] == []


@pytest.mark.parametrize("body", [
    "def test_x():\n    assert add(1, 2) == 3",
    "def test_x():\n    assert add(1, 2) == 3 and hasattr(pkg, 'add')",
    "def test_x():\n    with pytest.raises(TypeError):\n        add(1, None)",
    "def test_x():\n    assert isinstance(add(1, 2), int) and add(1, 2) == 3",
    "def test_x(self=None):\n    check_sum(add(1, 2))\n\ndef check_sum(v):\n    assert v == 3",
    "def test_x():\n    assert_equal(add(1, 2), 3)",
])
def test_real_tests_are_not_rejected(tmp_path, body):
    res = analyse(tmp_path, {"tests/test_pkg.py": BASE}, new_test(body, imports="import pytest\nfrom pkg import add\nimport pkg\nfrom x import assert_equal"))
    assert res["vacuous"] == []


def test_borderline_is_flagged_not_failed(tmp_path):
    res = analyse(tmp_path, {"tests/test_pkg.py": BASE}, new_test("def test_x():\n    r = add(1, 2)\n    assert r is not None"))
    assert res["vacuous"] == [] and rules(res) == ["weak_assertion"] and res["flags"][0]["level"] == "info"


def test_new_and_changed_keys_at_function_granularity(tmp_path):
    cand = BASE.replace("add(2, 2) == 4", "add(2, 3) == 5") + "\n@pytest.mark.parametrize('a', [1, 2])\ndef test_p(a):\n    assert add(a, 0) == a\n"
    res = analyse(tmp_path, {"tests/test_pkg.py": BASE}, {"tests/test_pkg.py": cand})
    assert res["new"] == ["tests/test_pkg.py::test_p"]
    assert res["changed"] == ["tests/test_pkg.py::TestK::test_m"]
    assert ids_for("tests/test_pkg.py::test_p", {"tests/test_pkg.py::test_p[1]": "passed", "tests/test_pkg.py::test_pq": "passed"}) == {"tests/test_pkg.py::test_p[1]": "passed"}


def test_removed_assertion_is_flagged_with_location(tmp_path):
    res = analyse(tmp_path, {"tests/test_pkg.py": BASE}, {"tests/test_pkg.py": BASE.replace("    assert add(0, 0) == 0\n", "")})
    assert rules(res, "needs_human") == ["assertion_removed", "existing_test_modified"]
    f = next(f for f in res["flags"] if f["rule"] == "assertion_removed")
    assert f["file"] == "tests/test_pkg.py" and f["line"] == 4 and "2 -> 1" in f["detail"]


def test_removed_test_and_removed_file(tmp_path):
    res = analyse(tmp_path, {"tests/test_pkg.py": BASE, "tests/test_b.py": BASE}, {"tests/test_pkg.py": BASE.replace("def test_raises", "def helper_raises")})
    assert rules(res, "needs_human") == ["test_file_removed", "test_removed"]


@pytest.mark.parametrize("edit", [
    lambda s: s.replace("def test_add():", "@pytest.mark.skip\ndef test_add():"),
    lambda s: s.replace("assert add(1, 2) == 3", "pytest.skip('later')"),
    lambda s: s.replace("def test_add():", "@pytest.mark.xfail\ndef test_add():"),
    lambda s: s.replace("def test_add():", "@pytest.mark.skipif(True, reason='x')\ndef test_add():"),
])
def test_skip_markers_added(tmp_path, edit):
    res = analyse(tmp_path, {"tests/test_pkg.py": BASE}, {"tests/test_pkg.py": edit(BASE)})
    assert "skip_added" in rules(res, "needs_human")


def test_only_added_assertions_and_added_tests_are_not_tamper(tmp_path):
    cand = BASE.replace("    assert add(0, 0) == 0\n", "    assert add(0, 0) == 0\n    assert add(-1, 1) == 0\n")
    cand = cand.replace("import pytest\n", "import pytest\nimport os\n") + "\ndef test_more():\n    assert add(5, 5) == 10\n"
    res = analyse(tmp_path, {"tests/test_pkg.py": BASE}, {"tests/test_pkg.py": cand})
    assert rules(res, "needs_human") == []
    assert rules(res, "info") == ["assertion_added", "test_support_added"]
    assert res["new"] == ["tests/test_pkg.py::test_more"] and res["changed"] == ["tests/test_pkg.py::test_add"]


def test_changed_fixture_or_helper_in_test_file_needs_a_human(tmp_path):
    t = BASE + "\n@pytest.fixture\ndef fx():\n    return 1\n"
    res = analyse(tmp_path, {"tests/test_pkg.py": t}, {"tests/test_pkg.py": t.replace("return 1", "return 2")})
    assert rules(res, "needs_human") == ["test_support_modified"]


@pytest.mark.parametrize("path,content", [
    ("conftest.py", "x = 1\n"), ("tests/conftest.py", "x = 1\n"), ("pytest.ini", "[pytest]\n"), ("tox.ini", "[tox]\n"),
    ("setup.cfg", "[tool:pytest]\naddopts=-k x\n"), ("sitecustomize.py", "import os\n"), ("x.pth", "import os\n"),
    (".github/workflows/ci.yml", "on: push\n"),
])
def test_harness_files_are_flagged_when_added(tmp_path, path, content):
    res = analyse(tmp_path, {"tests/test_pkg.py": BASE}, {"tests/test_pkg.py": BASE, path: content})
    assert [(f["rule"], f["file"]) for f in res["flags"]] == [("harness_modified", path)]


def test_pyproject_only_its_pytest_section_counts(tmp_path):
    t = {"tests/test_pkg.py": BASE, "pyproject.toml": '[project]\nversion = "1"\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'}
    ok = {**t, "pyproject.toml": t["pyproject.toml"].replace('"1"', '"2"')}
    bad = {**t, "pyproject.toml": t["pyproject.toml"] + 'addopts = "-k x"\n'}
    assert analyse(tmp_path / "a", t, ok)["flags"] == []
    assert rules(analyse(tmp_path / "b", t, bad), "needs_human") == ["harness_modified"]


def test_harness_pattern_override_and_lockfile_flag(tmp_path):
    t = {"tests/test_pkg.py": BASE, "poetry.lock": "a\n", "conftest.py": "a = 1\n"}
    c = {**t, "poetry.lock": "b\n", "conftest.py": "a = 2\n"}
    res = analyse(tmp_path, t, c, harness_patterns=["pytest.ini"])
    assert rules(res) == ["lockfile_changed"]
