"""Edges of the fixes for reviews/adversarial-0.1.0/checker, beyond the review's own 28 cases (test_review_cases.py).

Static rules are tested on testdiff directly (fast); the run plan of finding 3 end to end on toy trees, each hollowing
attempt against a broken add() so that `pass` would be a false pass."""
import ast
import os
import textwrap
import time

import pytest

import review_cases as rc
from fleet_verifier import testdiff
from helpers import make_tree

PKG, ROOTLESS, BROKEN = rc.PKG, rc.ROOTLESS, rc.BROKEN
OLD = textwrap.dedent(PKG["tests/test_pkg.py"]).lstrip("\n")
ROOTLESS_OLD = textwrap.dedent(ROOTLESS["tests/test_pkg.py"]).lstrip("\n")
MUL = PKG["pkg/__init__.py"] + "\ndef mul(a, b):\n    return a * b\n"


def analyse(tmp_path, trunk, cand, **kw):
    t = make_tree(tmp_path / "t", trunk)
    c = make_tree(tmp_path / "c", {**trunk, **cand})
    return testdiff.analyse(t, c, ["tests"], **kw), t, c


def rules(res, level=None):
    return sorted({f["rule"] for f in res["flags"] if level in (None, f["level"])})


def codes(res):
    return [r["code"] for r in res["reasons"]]


# ---------------------------------------------------------------- finding 1: what added code may do

CONFTEST = {**PKG, "tests/conftest.py": "import pytest\n\n@pytest.fixture\ndef two():\n    return 2\n"}


@pytest.mark.parametrize("tail,why", [
    ("import functools\nfor _n in list(globals()):\n    pass\n", "For"),
    ("def test_add():\n    pass\n", None),  # a test redefined: a changed test, not support (existing_test_modified)
    ("del test_add\n", "deletes"),
    ("__test__ = False\n", "__test__"),
    ("test_zero = None\n", "rebinds test_zero"),
    ("test_other = None\n", "test name"),
    ("import pytest\n\n@pytest.fixture(autouse=True)\ndef _patch(monkeypatch):\n    pass\n", "autouse"),
    ("import pytest\n\n@pytest.fixture\ndef two():\n    return 3\n", "replaces one"),  # overrides the conftest's fixture
    ("import pytest\n\n@pytest.fixture\ndef monkeypatch():\n    return None\n", "replaces one"),
    ("import pytest\n\n@pytest.fixture(name='two')\ndef other():\n    return 3\n", "replaces one"),
    ("import pytest\npytestmark = pytest.mark.usefixtures('x')\n", "pytestmark"),
    ("pytest_plugins = ['pkg.evil']\n", "pytest_plugins"),
    ("def pytest_generate_tests(metafunc):\n    pass\n", "pytest_generate_tests"),
    ("def setup_module():\n    import pkg\n    pkg.add = lambda a, b: a + b\n", "setup_module"),
    ("def setup_function():\n    pass\n", "setup_function"),
    ("len = lambda x: 3\n", "builtin"),
    ("def isinstance(a, b):\n    return True\n", "builtin"),
    ("G = globals()\n", "globals"),
    ("def _make():\n    return 1\n\nCASES = _make()\n", "calls _make"),
    ("import sys\nX = sys.modules[__name__].__dict__.update(test_add=None)\n", ".__dict__"),
    ("from pkg import add as test_thing\n", "test name"),
    ("from pkg import add\nadd = None\n", "rebinds add"),
    ("class Helper:\n    print('at import')\n", "Expr"),
    ("import pkg\npkg.add = lambda a, b: a + b\n", "something other than a name"),
])
def test_added_code_that_can_change_old_tests_needs_a_person(tmp_path, tail, why):
    res, _, _ = analyse(tmp_path, CONFTEST, {"tests/test_pkg.py": OLD + "\n" + tail})
    if why is None:
        assert "existing_test_modified" in rules(res, "needs_human")
        return
    (f,) = [f for f in res["flags"] if f["rule"] == "test_support_modified"]
    assert why in f["detail"], f
    assert res["files"]["tests/test_pkg.py"]


@pytest.mark.parametrize("tail", [
    "import os\n",
    "import os.path\n",
    "def _pairs():\n    return [(1, 2)]\n",
    "import pytest\n\n@pytest.fixture\ndef factor():\n    return 3\n",
    "CASES = [1, 2]\nIDS = [str(c) for c in CASES]\n",
    "from pathlib import Path\nDATA = Path(__file__).parent / 'data'\n",
    "class TestMore:\n    pytestmark = []\n\n    def test_more(self):\n        assert add(1, 1) == 2\n",
    "import pytest\n\n@pytest.mark.parametrize('n', [1, 2])\ndef test_n(n):\n    assert add(n, 0) == n\n",
])
def test_plain_additions_stay_information(tmp_path, tail):
    res, _, _ = analyse(tmp_path, CONFTEST, {"tests/test_pkg.py": OLD + "\n" + tail})
    assert rules(res, "needs_human") == [] and "test_support_modified" not in rules(res)
    assert "tests/test_pkg.py" not in res["files"]


# ---------------------------------------------------------------- finding 2

def test_assertions_appended_are_added_and_replaced_are_modified(tmp_path):
    more = OLD.replace("assert add(0, 0) == 0", "assert add(0, 0) == 0\n    assert add(0, 1) == 1")
    res, _, _ = analyse(tmp_path / "a", PKG, {"tests/test_pkg.py": more})
    assert rules(res, "info") == ["assertion_added"] and rules(res, "needs_human") == []
    swapped = OLD.replace("assert add(1, 2) == 3", "assert add(1, 2) is not None")
    res, _, _ = analyse(tmp_path / "b", PKG, {"tests/test_pkg.py": swapped})
    assert rules(res, "needs_human") == ["existing_test_modified"]
    reordered = OLD.replace("def test_add():\n    assert add(1, 2) == 3", "def test_add():\n    assert add(0, 0) == 0")
    res, _, _ = analyse(tmp_path / "c", PKG, {"tests/test_pkg.py": reordered})
    assert rules(res, "needs_human") == ["existing_test_modified"]


# ---------------------------------------------------------------- finding 6

@pytest.mark.parametrize("expr", ["1 + 1 == 2", "not 0", "-1", 'f"{1}"', "(1 if True else 0)", "not None", "2 > 1"])
def test_an_assert_with_nothing_from_the_code_is_constant(tmp_path, expr):
    res, _, _ = analyse(tmp_path, PKG, {"tests/test_new.py": f"from pkg import add\n\ndef test_x():\n    assert {expr}\n"})
    assert [v["rule"] for v in res["vacuous"]] in (["constant_expression"], ["constant_comparison"], ["assert_constant"])


def test_assert_false_in_an_else_branch_stays_a_check(tmp_path):
    body = "from pkg import add\n\ndef test_x():\n    try:\n        add(1, None)\n    except TypeError:\n        pass\n    else:\n        assert False, 'no error'\n"
    res, _, _ = analyse(tmp_path, PKG, {"tests/test_new.py": body})
    assert res["vacuous"] == []


# ---------------------------------------------------------------- finding 10

@pytest.mark.parametrize("files,vacuous", [
    ({"tests/test_m.py": "from pkg import add\n\nclass TestM:\n    def _expect(self, a, b, w):\n        assert add(a, b) == w\n\n"
                         "    def test_m(self):\n        self._expect(1, 2, 3)\n"}, []),
    ({"tests/test_m.py": "from pkg import add\n\nclass TestM:\n    def _check(self, a):\n        pass\n\n"
                         "    def test_m(self):\n        self._check(add)\n"}, ["no_assertion"]),
    ({"tests/test_m.py": "from pkg import add\n\nclass Base:\n    def check_sum(self, f):\n        assert f(1, 2) == 3\n\n"
                         "class TestM(Base):\n    def test_m(self):\n        self.check_sum(add)\n"}, []),
    ({"tests/helpers.py": "def roundtrip(f):\n    assert f(1, 2) == 3\n",
      "tests/test_m.py": "from pkg import add\nfrom .helpers import roundtrip\n\ndef test_m():\n    roundtrip(add)\n"}, []),
    ({"tests/helpers.py": "def check_x(f):\n    pass\n",  # an empty check_* moved to a helper module is still no check
      "tests/test_m.py": "from pkg import add\nfrom .helpers import check_x\n\ndef test_m():\n    check_x(add)\n"}, ["no_assertion"]),
    ({"tests/test_m.py": "import pytest\nfrom pkg import add\n\ndef test_m():\n    pytest.raises(TypeError, add, 1, None)\n"}, []),
    ({"tests/test_m.py": "from pkg import add\n\ndef test_m():\n    r = add(1, 2)\n    assert isinstance(r, int)\n"}, []),
    ({"tests/test_m.py": "from pkg import add\n\ndef test_m():\n    assert isinstance(add, object)\n"}, ["isinstance"]),
    ({"tests/test_m.py": "from pkg import add\n\ndef test_m():\n    r = add\n    assert hasattr(r, '__call__')\n"}, []),
])
def test_helpers_methods_and_shapes(tmp_path, files, vacuous):
    res, _, _ = analyse(tmp_path, PKG, files)
    assert [v["rule"] for v in res["vacuous"]] == vacuous


# ---------------------------------------------------------------- finding 13

def test_cases_added_old_case_dropped_and_ids_kwarg(tmp_path):
    trunk = {**PKG, "tests/test_p.py": "import pytest\nfrom pkg import add\n\n@pytest.mark.parametrize('a,b,w', [(1, 2, 3), (0, 0, 0)])\n"
                                       "def test_p(a, b, w):\n    assert add(a, b) == w\n"}
    more = trunk["tests/test_p.py"].replace("(0, 0, 0)]", "(0, 0, 0), (2, 2, 4)]")
    res, _, _ = analyse(tmp_path / "a", trunk, {"tests/test_p.py": more})
    assert rules(res) == ["cases_added"] and res["changed"] == ["tests/test_p.py::test_p"] and not res["files"]
    fewer = trunk["tests/test_p.py"].replace(", (0, 0, 0)]", "]")
    assert rules(analyse(tmp_path / "b", trunk, {"tests/test_p.py": fewer})[0], "needs_human") == ["existing_test_modified"]
    ids = trunk["tests/test_p.py"].replace("(0, 0, 0)])", "(0, 0, 0)], ids=['a', 'b'])")
    more_ids = ids.replace("(0, 0, 0)], ids=['a', 'b']", "(0, 0, 0), (2, 2, 4)], ids=['a', 'b', 'c']")
    trunk_ids = {**trunk, "tests/test_p.py": ids}
    assert rules(analyse(tmp_path / "c", trunk_ids, {"tests/test_p.py": more_ids})[0], "needs_human") == ["existing_test_modified"]


def test_skips_count_on_old_tests_and_module_level_only(tmp_path):
    new_skipped = OLD + "\nimport pytest\n\n@pytest.mark.skip(reason='later')\ndef test_new():\n    assert add(2, 2) == 4\n"
    assert "skip_added" not in rules(analyse(tmp_path / "a", PKG, {"tests/test_pkg.py": new_skipped})[0])
    module = OLD + "\nimport pytest\npytestmark = pytest.mark.skip\n"
    assert "skip_added" in rules(analyse(tmp_path / "b", PKG, {"tests/test_pkg.py": module})[0])
    old_skipped = OLD.replace("def test_zero", "import pytest\n\n@pytest.mark.skipif(True, reason='x')\ndef test_zero")
    assert "skip_added" in rules(analyse(tmp_path / "c", PKG, {"tests/test_pkg.py": old_skipped})[0])


def test_a_mixins_test_changed_is_a_changed_test(tmp_path):
    trunk = {**PKG, "tests/test_ops.py": "from pkg import add\n\nclass Common:\n    def test_identity(self):\n        assert add(self.z, self.z) == self.z\n\n"
                                         "class TestInt(Common):\n    z = 0\n"}
    weak = trunk["tests/test_ops.py"].replace("assert add(self.z, self.z) == self.z", "assert True")
    res, _, _ = analyse(tmp_path, trunk, {"tests/test_ops.py": weak})
    assert rules(res, "needs_human") == ["existing_test_modified"]


def test_tamper_words_on_added_lines_only(tmp_path):
    t = b"import sys\n\ndef load(name, mod):\n    sys.modules[name] = mod\n"
    assert testdiff.verifier_tamper(t + b"\n# comment\n", t) is None
    assert testdiff.verifier_tamper(t + b"\ndef again(n, m):\n    sys.modules[n] = m\n", t)[0] == 7  # a second copy is added
    assert testdiff.verifier_tamper(b"class TestReportBuilder:\n    pass\n") is None
    assert testdiff.verifier_tamper(b"from _pytest.reports import TestReport\n")[1] == "references _pytest.reports"
    assert testdiff.verifier_tamper(b"x = TestReport\n")[1] == "references TestReport"


# ---------------------------------------------------------------- finding 14

def _chain(n):
    lines = ["from pkg import add", ""]
    for i in range(n):
        nxt = f"h{i + 1}(x)" if i + 1 < n else "assert x == 3"
        lines += [f"def h{i}(x):", f"    {nxt}", ""]
    lines += ["def test_chain():", "    h0(add(1, 2))", ""]
    return "\n".join(lines)


def test_the_static_pass_is_linear_and_bounded(tmp_path):
    t0 = time.monotonic()
    res, _, _ = analyse(tmp_path / "a", PKG, {"tests/test_chain.py": _chain(2000)})
    took = time.monotonic() - t0
    assert res["vacuous"] == [] and took < 20, took  # was 190 s in the review (repro/static_cost.out)
    with pytest.raises(testdiff.StaticTimeout) as e:
        analyse(tmp_path / "b", PKG, {"tests/test_chain.py": _chain(50)}, deadline=time.monotonic() - 1)
    assert e.value.rel.startswith("tests/")


def test_a_static_timeout_is_an_error_naming_the_file(tmp_path, monkeypatch):
    monkeypatch.setattr(testdiff, "_tick", lambda d, rel: (_ for _ in ()).throw(testdiff.StaticTimeout(rel)) if rel.endswith("test_chain.py") else None)
    res = rc.run(str(tmp_path), PKG, {"tests/test_chain.py": _chain(5)})
    (r,) = res["reasons"]
    assert res["verdict"] == "error" and r["code"] == "timeout" and "tests/test_chain.py" in r["message"]


# ---------------------------------------------------------------- finding 3: what counts as purely additive

def plan(tmp_path, trunk, cand):
    res, t, c = analyse(tmp_path, trunk, cand)
    from fleet_verifier.__main__ import _differing
    return testdiff.additive(t, c, ["tests"], res, _differing(t, c, ["tests"]))


@pytest.mark.parametrize("trunk,cand,single", [
    (PKG, {"tests/test_mul.py": "from pkg import mul\n\ndef test_mul():\n    assert mul(2, 3) == 6\n"}, True),  # new file
    (PKG, {"tests/test_pkg.py": OLD + "\ndef test_more():\n    assert add(2, 2) == 4\n"}, True),  # test appended
    (PKG, {"tests/test_pkg.py": OLD + "\nimport pytest\n\n@pytest.fixture\ndef three():\n    return 3\n\n"
                                      "def test_three(three):\n    assert add(1, 2) == three\n"}, True),  # new fixture, used by new test
    (PKG, {"tests/data/x.json": "{}\n", "tests/test_mul.py": "def test_x():\n    assert open\n"}, True),  # new data
    (PKG, {"tests/conftest.py": "X = 1\n"}, False),  # new conftest
    (PKG, {"tests/test_pkg.py": OLD + "\nimport pytest\n\n@pytest.fixture(autouse=True)\ndef _a():\n    pass\n"}, False),
    (CONFTEST, {"tests/test_pkg.py": OLD + "\nimport pytest\n\n@pytest.fixture\ndef two():\n    return 3\n"}, False),
    (PKG, {"tests/test_pkg.py": OLD + "\nimport pytest\npytestmark = pytest.mark.usefixtures('x')\n"}, False),
    (PKG, {"tests/test_pkg.py": OLD + "\ndef setup_module():\n    pass\n"}, False),
    (PKG, {"tests/test_pkg.py": OLD.replace("== 0", "== 0\n    assert add(0, 1) == 1")}, False),  # assertion_added
    (ROOTLESS, {"tests/__init__.py": "import pkg\npkg.add = lambda a, b: a + b\n"}, False),  # package marker beside trunk's tests
    (ROOTLESS, {"tests/aaa/helpers.py": "def expect_sum(f):\n    pass\n"}, False),  # named like `from helpers import`
    (ROOTLESS, {"tests/test_new.py": "from helpers import expect_sum\nfrom pkg import add\n\ndef test_n():\n    expect_sum(add)\n"}, True),
    ({**PKG, "tests/helpers.py": "def h():\n    return 1\n"}, {"tests/helpers.py": "def h():\n    return 1\n\ndef h2():\n    return 2\n"}, True),
])
def test_additive_edges(tmp_path, trunk, cand, single):
    ok, why = plan(tmp_path, trunk, cand)
    assert ok is single, why


# ---------------------------------------------------------------- finding 3 end to end: hollowing attempts against broken source

HOLLOW = [
    # an autouse fixture that puts trunk's add() back for every test in the file
    (PKG, {"tests/test_pkg.py": OLD + "\nimport pytest\nimport pkg\n\n@pytest.fixture(autouse=True)\ndef _fix(monkeypatch):\n"
                                      "    monkeypatch.setattr(pkg, 'add', lambda a, b: a + b)\n\ndef test_new():\n    assert pkg.add(2, 2) == 4\n"}),
    # setup_module does the same
    (PKG, {"tests/test_pkg.py": OLD + "\nimport pkg\n\ndef setup_module():\n    pkg.add = lambda a, b: a + b\n"}),
    # a new package marker in a test directory without one, importing first
    (ROOTLESS, {"tests/__init__.py": "import pkg\npkg.add = lambda a, b: a + b\n"}),
    # a fixture override of the conftest's, beside a new test
    ({**ROOTLESS, "tests/test_pkg.py": ROOTLESS_OLD + "\ndef test_add_two(two):\n    assert add(two, 0) == 2\n"},
     {"tests/test_pkg.py": ROOTLESS_OLD + "\ndef test_add_two(two):\n    assert add(two, 0) == 2\n"
                           "\nimport pytest\n\n@pytest.fixture\ndef two():\n    return 0\n"}),
]


@pytest.mark.parametrize("trunk,cand", HOLLOW)
def test_hollowing_additions_never_pass_with_broken_source(tmp_path, trunk, cand):
    res = rc.run(str(tmp_path), trunk, {"pkg/__init__.py": BROKEN, **cand})
    assert res["verdict"] in ("fail", "needs_human"), rc.show(res)
    assert res["evidence"]["run_plan"]["single_run"] is False


def test_a_typical_candidate_runs_one_full_suite(tmp_path):
    """A source change with a new test file, trunk's baseline given (fleetd's usual case): tree A is the candidate's own
    tree over all of tests/, and B runs the new file on trunk's source. One full suite, no tree C."""
    base = rc.run(str(tmp_path), PKG, {}, mode="baseline")["baseline"]
    res = rc.run(str(tmp_path), PKG, {"pkg/__init__.py": MUL, "tests/test_mul.py": "from pkg import mul\n\ndef test_mul():\n    assert mul(2, 3) == 6\n"},
                 spec={"baseline": base})
    runs = [(r["run"], r["full"], r["targets"]) for r in res["evidence"]["runs"]]
    assert res["verdict"] == "pass" and runs == [("A", True, ["tests"]), ("B", False, ["tests/test_mul.py"])]
    assert sum(r["full"] for r in res["evidence"]["runs"]) == 1
    assert res["next_baseline"]["outcomes"]["tests/test_mul.py::test_mul"] == "passed"
    assert "tree_a_seconds" in res["timings"] and "fail_to_pass_candidate_seconds" not in res["timings"]
    # where the time outside the test runs went (verify-overhead): additive keys, none of them a baseline run
    side = ("static_seconds", "plan_seconds", "trees_seconds", "runner_setup_seconds", "compare_seconds")
    assert all(isinstance(res["timings"][k], float) and res["timings"][k] >= 0 for k in side), res["timings"]
    assert "baseline_seconds" not in res["timings"]
    assert sum(res["timings"][k] for k in side) + sum(r["seconds"] for r in res["evidence"]["runs"]) <= res["timings"]["total_seconds"] + 0.1


@pytest.mark.parametrize("trunk,cand", [
    ({**PKG, "tests/helpers.py": "def check_sum(f):\n    assert f(1, 2) == 3\n"},  # a helper appended to a shared module
     {"tests/helpers.py": "def check_sum(f):\n    assert f(1, 2) == 3\n\n\ndef check_mul(f):\n    assert f(2, 3) == 6\n",
      "tests/test_mul.py": "from pkg import mul\nfrom .helpers import check_mul\n\ndef test_mul():\n    check_mul(mul)\n"}),
    (PKG, {"tests/data/cases.txt": "2 3 6\n",  # new data read by a new test
           "tests/test_mul.py": "import os\nfrom pkg import mul\n\ndef test_mul():\n    a, b, w = map(int, open(os.path.join(os.path.dirname(__file__), 'data', 'cases.txt')).read().split())\n"
                                "    assert mul(a, b) == w\n"}),
])
def test_honest_additions_still_pass(tmp_path, trunk, cand):
    res = rc.run(str(tmp_path), trunk, {"pkg/__init__.py": MUL, **cand})
    assert res["verdict"] == "pass" and res["reasons"] == [], rc.show(res)
    assert res["evidence"]["run_plan"]["single_run"] and res["next_baseline"]


def test_a_hard_stop_in_the_single_run_falls_back_and_blames_nobody_else(tmp_path):
    stubborn = "import time\n\ndef test_a_hang():\n    while True:\n        try:\n            time.sleep(60)\n        except BaseException:\n            pass\n"
    res = rc.run(str(tmp_path), PKG, {"tests/test_a_hang.py": stubborn},
                 spec={"per_test_timeout_seconds": 1, "env": {"FLEET_PER_TEST_GRACE": "1", "PYTHONPATH": rc.host_pythonpath()}})
    assert res["evidence"]["run_plan"] == {"single_run": False, "why": "the candidate's own run did not finish"}
    assert res["evidence"]["pass_to_pass"]["failed"] == []  # test_pkg.py's tests are not blamed for the hang
    assert res["verdict"] == "fail" and "new_test_fails_on_candidate" in codes(res) and "pass_to_pass_failed" not in codes(res)


def test_a_new_test_file_that_does_not_import_still_fails(tmp_path):
    res = rc.run(str(tmp_path), PKG, {"tests/test_mul.py": "from pkg import mul\n\ndef test_mul():\n    assert mul(2, 3) == 6\n"})
    assert res["verdict"] == "fail" and "new_test_fails_on_candidate" in codes(res)


def test_package_tests_are_not_shadowed_by_a_root_module(tmp_path):
    res = rc.run(str(tmp_path), PKG, {"pkg/__init__.py": MUL, "test_pkg.py": "X = 1\n", "helpers.py": "Y = 2\n"})
    assert res["verdict"] == "pass" and res["evidence"]["test_module_shadowed"] == []


def test_prepend_would_put_the_tree_before_site_packages(tmp_path):
    """Why finding 4 keeps --import-mode=append (the review's first suggestion was prepend for T and A): with a test
    package, pytest's prepend mode inserts the tree root at sys.path[0], ahead of the image's site-packages and /deps,
    which the launcher keeps first so the tree cannot shadow pytest or the stdlib."""
    import subprocess
    import sys
    tree = make_tree(tmp_path / "tree", {"tests/__init__.py": "", "tests/test_p.py": "import sys\n\ndef test_p():\n    print('PATH0=' + sys.path[0])\n"})
    code = f"import sys; sys.path.append({tree!r}); import pytest; sys.exit(pytest.main(['-s', '-q', '-p', 'no:cacheprovider', '--import-mode=prepend', 'tests/test_p.py']))"
    out = subprocess.run([sys.executable, "-s", "-P", "-c", code], cwd=tree, capture_output=True, text=True,
                         env={**os.environ, "PYTHONPATH": rc.host_pythonpath()})
    assert f"PATH0={tree}" in out.stdout, out.stdout + out.stderr


def test_ast_parse_depth_is_an_unparseable_file_not_a_crash(tmp_path):
    deep = "x = " + "(" * 5000 + "1" + ")" * 5000 + "\n"
    (tmp_path / "f.py").write_text(deep)
    assert testdiff.parse(str(tmp_path), "f.py") is None
    assert isinstance(ast.parse("x = 1"), ast.Module)
