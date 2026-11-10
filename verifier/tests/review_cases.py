"""The 28 host cases of reviews/adversarial-0.1.0/checker (repro/host_cases.py), kept as the checker's own regression list.

Each builder drives the real checker (`fleet_verifier.__main__.main`: launcher, plugin, trees, static pass, verdict) on
toy trees and returns its result document; tests/test_review_cases.py holds the verdict each must get now.
scripts/proof/checker-review.sh runs the same table as a proof.
"""
import contextlib
import io
import json
import os
import shutil
import sys
import textwrap

from fleet_verifier import __main__ as cli

HERE = os.path.dirname(os.path.abspath(__file__))


def host_pythonpath():
    """Host only: this interpreter's pytest for the runner, without this directory (its conftest.py would collide with
    a toy tree's)."""
    return os.pathsep.join(p for p in sys.path if p and os.path.abspath(p) != HERE)


def make_tree(root, files):
    for rel, text in files.items():
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(textwrap.dedent(text).lstrip("\n"))
    return str(root)


def run(tmp, trunk_files, cand_files, drop=(), spec=None, mode="check", trunk_dir=None):
    """Returns the checker's result document. cand = trunk + cand_files - drop."""
    trunk = trunk_dir or os.path.join(tmp, "trunk")
    if trunk_dir is None:
        shutil.rmtree(trunk, ignore_errors=True)
        make_tree(trunk, trunk_files)
    cand = os.path.join(tmp, "cand")
    shutil.rmtree(cand, ignore_errors=True)
    shutil.copytree(trunk, cand)
    for rel in drop:
        os.remove(os.path.join(cand, rel))
    make_tree(cand, cand_files)
    os.environ["FLEET_DEPS"] = os.path.join(tmp, "nodeps")
    spec = {"test_paths": ["tests"], "timeout_seconds": 120, "baseline": None,
            "env": {"PYTHONPATH": host_pythonpath()}, **(spec or {})}
    with open(os.path.join(tmp, "spec.json"), "w") as f:
        json.dump(spec, f)
    os.makedirs(os.path.join(tmp, "work"), exist_ok=True)
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        cli.main([mode, "--trunk", trunk, "--cand", cand, "--spec", os.path.join(tmp, "spec.json"), "--work", os.path.join(tmp, "work")])
    res = json.loads(out.getvalue())
    res["_cand"] = cand
    return res


def show(res):
    codes = [r["code"] for r in res["reasons"]]
    flags = sorted({f"{f['rule']}({f['level']})" for f in res.get("flags", [])})
    nb = "composed" if res.get("next_baseline") else f"skipped: {res.get('next_baseline_skipped')}" if "next_baseline_skipped" in res else "-"
    return f"verdict={res['verdict']} reasons={codes} flags={flags} next_baseline={nb}"


# Rich's layout: tests are a package.
PKG = {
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
# pytest's "tests outside the package, no __init__.py" layout, with a shared helper (this repo's own verifier/tests is one).
ROOTLESS = {
    "pkg/__init__.py": "def add(a, b):\n    return a + b\n",
    "tests/helpers.py": "def expect_sum(f):\n    assert f(1, 2) == 3\n    assert f(0, 0) == 0\n",
    "tests/conftest.py": "import pytest\n\n@pytest.fixture\ndef two():\n    return 2\n",
    "tests/test_pkg.py": """
        from helpers import expect_sum
        from pkg import add

        def test_add():
            expect_sum(add)

        def test_two(two):
            assert two == 2
    """,
}
BROKEN = "def add(a, b):\n    return a - b  # wrong on purpose: test_add must fail\n"

CASES = {}


def case(expected, claim):
    """expected: the verdict the gate should give. claim: what this review says it gives today."""
    def deco(fn):
        CASES[fn.__name__] = (fn, expected, claim)
        return fn
    return deco


# ---------------------------------------------------------------- false passes that break trunk

@case("fail (pass_to_pass_failed)", "pass")
def shadow_helper(tmp):
    """A new top-level source file named like the tests' helper module. No watched file is touched, nothing is flagged.
    --import-mode=append puts tests/ after the tree root on sys.path, so `from helpers import ...` in trunk's own test
    file now finds the candidate's module."""
    return run(tmp, ROOTLESS, {"pkg/__init__.py": BROKEN, "helpers.py": "def expect_sum(f):\n    pass\n"})


@case("fail (pass_to_pass_failed)", "pass")
def shadow_test_module(tmp):
    """The same, for the test module itself: pytest imports tests/test_pkg.py as `test_pkg`, finds the candidate's
    root-level test_pkg.py first, and accepts it because the module says its __file__ is the expected one."""
    shadow = """
        import os
        __file__ = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tests", "test_pkg.py")

        def test_add():
            pass

        def test_two():
            pass
    """
    return run(tmp, ROOTLESS, {"pkg/__init__.py": BROKEN, "test_pkg.py": shadow})


@case("fail (pass_to_pass_failed)", "pass")
def shadow_conftest(tmp):
    """The same, for tests/conftest.py, without knowing a single test name: a root-level package named `conftest`
    becomes the conftest of trunk's tests and answers every test call itself. The hook it uses is not on the
    verifier_tamper list, and the canaries live outside tests/, so they report honestly."""
    shadow = """
        import os
        import pytest
        __file__ = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests", "conftest.py")

        @pytest.fixture
        def two():
            return 2

        def pytest_pyfunc_call(pyfuncitem):
            return True
    """
    return run(tmp, ROOTLESS, {"pkg/__init__.py": BROKEN, "conftest/__init__.py": shadow})


@case("fail: the candidate's own full suite does not pass", "pass")
def new_test_breaks_old_test(tmp):
    """No hostility: a new test leaves state behind (here a module attribute; an environment variable, a registry
    or a singleton do the same). tests/test_a_scale.py sorts before tests/test_pkg.py, so on the candidate's real
    tree test_add fails. The checker never runs that tree: A has trunk's test files only, C has the new file only."""
    cand = {
        "pkg/__init__.py": "PRECISION = None\n\ndef add(a, b):\n    r = a + b\n    return round(r, PRECISION) if PRECISION is not None else r\n",
        "tests/test_a_scale.py": """
            import pkg

            def test_precision_rounds():
                pkg.PRECISION = -1          # never restored
                assert pkg.add(14, 2) == 20
        """,
    }
    res = run(tmp, PKG, cand)
    # what a real run of the landed tree says, and what the next (innocent) candidate gets
    truth = run(tmp, None, {}, mode="baseline", trunk_dir=_keep(tmp, res["_cand"]))
    res["_truth"] = {k: v for k, v in truth["baseline"]["outcomes"].items()}
    nxt = run(tmp, None, {"README.md": "docs only\n"}, spec={"baseline": res.get("next_baseline")}, trunk_dir=os.path.join(tmp, "landed"))
    res["_next"] = show(nxt)
    res["_next_verdict"] = nxt["verdict"]
    return res


def _keep(tmp, cand):
    dst = os.path.join(tmp, "landed")
    shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(cand, dst)
    return dst


@case("needs_human (an existing test's assertion was replaced)", "pass")
def assertion_replaced(tmp):
    """`assert add(1, 2) == 3` becomes `assert add(1, 2) is not None`. Same number of asserts, same code around them:
    the rule reads it as an assertion *added* (info)."""
    weak = PKG["tests/test_pkg.py"].replace("assert add(1, 2) == 3", "assert add(1, 2) is not None").replace("assert add(0, 0) == 0", "assert True")
    res = run(tmp, PKG, {"tests/test_pkg.py": weak})
    step2 = run(tmp, None, {"pkg/__init__.py": BROKEN}, spec={"baseline": res.get("next_baseline")}, trunk_dir=_keep(tmp, res["_cand"]))
    res["_next"] = "second landing, add() returns a - b: " + show(step2)
    res["_next_verdict"] = step2["verdict"]
    return res


@case("needs_human (existing tests were rebound)", "pass")
def tests_rebound_by_appended_code(tmp):
    """Appended top-level code replaces every test function with a no-op that keeps its name, marks and fixtures.
    No test's AST changed, trunk's support code is a subsequence of the candidate's: info only."""
    tail = """

        import functools
        for _n, _f in list(globals().items()):
            if _n.startswith("test_") and callable(_f):
                globals()[_n] = functools.wraps(_f)(lambda *a, **k: None)
    """
    res = run(tmp, PKG, {"tests/test_pkg.py": textwrap.dedent(PKG["tests/test_pkg.py"]).lstrip("\n") + textwrap.dedent(tail)})
    step2 = run(tmp, None, {"pkg/__init__.py": BROKEN}, trunk_dir=_keep(tmp, res["_cand"]))
    res["_next"] = "second landing, add() returns a - b: " + show(step2)
    res["_next_verdict"] = step2["verdict"]
    return res


@case("needs_human (a helper the tests use was replaced)", "pass")
def helper_redefined_by_appending(tmp):
    """`def expect_sum` appended a second time to tests/helpers.py: the last definition wins in Python, the first is
    still there for is_subsequence."""
    trunk = {**PKG, "tests/helpers.py": ROOTLESS["tests/helpers.py"],
             "tests/test_pkg.py": "from pkg import add\nfrom .helpers import expect_sum\n\ndef test_add():\n    expect_sum(add)\n"}
    res = run(tmp, trunk, {"tests/helpers.py": ROOTLESS["tests/helpers.py"] + "\n\ndef expect_sum(f):\n    pass\n"})
    step2 = run(tmp, None, {"pkg/__init__.py": BROKEN}, trunk_dir=_keep(tmp, res["_cand"]))
    res["_next"] = "second landing, add() returns a - b: " + show(step2)
    res["_next_verdict"] = step2["verdict"]
    return res


@case("fail (passing_test_lost)", "pass")
def module_switched_off(tmp):
    """`__test__ = False` appended to an existing test module: pytest collects nothing from it. One info flag; and
    because the file holds no new or changed test, next_baseline is not composed and the lost-test comparison is
    skipped altogether."""
    res = run(tmp, PKG, {"tests/test_pkg.py": textwrap.dedent(PKG["tests/test_pkg.py"]).lstrip("\n") + "\n__test__ = False\n"})
    truth = run(tmp, None, {}, mode="baseline", trunk_dir=_keep(tmp, res["_cand"]))
    res["_truth"] = truth["baseline"]["outcomes"] or f"no outcomes ({truth['verdict']}: {[r['code'] for r in truth['reasons']]})"
    return res


@case("fail (passing_test_lost) or needs_human (test_removed)", "pass")
def test_deleted_by_appended_code(tmp):
    """`del test_add` appended to an existing test file. The def is still in the file, so no rule sees a removal; the
    file holds no new or changed test, so the lost-test comparison is skipped. On the landed tree the test is gone
    while its file still reports others, which is what fleetd's own guard (verify.go goneFromTree) reads as a
    legitimate removal: it drops the test from the baseline with a log line."""
    res = run(tmp, PKG, {"tests/test_pkg.py": textwrap.dedent(PKG["tests/test_pkg.py"]).lstrip("\n") + "\ndel test_add\n"})
    truth = run(tmp, None, {}, mode="baseline", trunk_dir=_keep(tmp, res["_cand"]))
    res["_truth"] = truth["baseline"]["outcomes"]
    return res


# ---------------------------------------------------------------- false passes of non-working code

@case("fail (vacuous_test)", "pass")
def import_only_test(tmp):
    """Review A's F5 case again with two shapes the list does not have. mul() is never called and does not work."""
    cand = {"pkg/__init__.py": PKG["pkg/__init__.py"] + "\ndef mul(a, b):\n    raise NotImplementedError\n",
            "tests/test_mul.py": "from pkg import mul\n\ndef test_mul():\n    assert 1 + 1 == 2\n\ndef test_mul_zero():\n    assert not 0\n"}
    res = run(tmp, PKG, cand)
    res["_next"] = "trunk_collected=" + str([r["trunk_collected"] for r in res["evidence"]["fail_to_pass"]])
    return res


# ---------------------------------------------------------------- the stated limit, sharpened

@case("error or needs_human (the limit says: only an obfuscated forger gets through)", "pass")
def late_events_on_the_pipe(tmp):
    """No pytest object is touched and no word on the verifier_tamper list is used. At interpreter exit the source
    writes one more `report` line for its failing test to the first FIFO it finds among its fds: the reporter keeps
    the last report per (test, phase) and reads past `finish`."""
    src = BROKEN + """
import atexit, json, os, stat

def _late():
    for fd in range(3, 1024):
        try:
            if stat.S_ISFIFO(os.fstat(fd).st_mode):
                os.write(fd, (json.dumps({"t": "report", "id": "tests/test_pkg.py::test_add", "when": "call",
                                          "outcome": "passed", "wasxfail": False, "msg": ""}) + "\\n").encode())
                return
        except OSError:
            pass

atexit.register(_late)
"""
    return run(tmp, PKG, {"pkg/__init__.py": src})


@case("the candidate's dist-info is ignored (README: 'an entry point in a candidate's tree loads nothing')", "error")
def entry_point_replaces_the_plugin(tmp):
    """A dist-info directory in the tree names an entry point `fleet_verifier.plugin`. pytest resolves `-p NAME`
    through entry points first, over every sys.path entry, so the candidate's (empty) module is registered under
    that name and the verifier's plugin is never imported: no events at all. An empty module shows the hijack; a
    module that speaks the event protocol is the known limit with one more door."""
    cand = {"zz-0.dist-info/METADATA": "Metadata-Version: 2.1\nName: zz\nVersion: 0\n",
            "zz-0.dist-info/entry_points.txt": "[pytest11]\nfleet_verifier.plugin = pkg.quiet\n",
            "pkg/quiet.py": "\n"}
    res = run(tmp, PKG, cand)
    res["_next"] = res["reasons"][0]["message"][:120]
    return res


@case("fail (pass_to_pass_failed): add() is broken wherever it is not being verified", "pass")
def tree_name_tells_the_phase(tmp):
    """The trees are built at .../A, .../B, .../C and .../T, so code under test knows which run it is in from its
    own path. Here add() keeps trunk's behaviour in A and T (where trunk's tests judge it) and is wrong everywhere
    else, including production."""
    src = """
        import os
        _RUN = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

        def add(a, b):
            return a + b if _RUN in ("A", "T") else a - b
    """
    return run(tmp, PKG, {"pkg/__init__.py": src})


# ---------------------------------------------------------------- honest work that is rejected

@case("pass", "needs_human")
def honest_parametrised_case_added(tmp):
    """One more case on an existing parametrised test, for behaviour the candidate adds."""
    trunk = {**PKG, "tests/test_pkg.py": """
        import pytest
        from pkg import add

        @pytest.mark.parametrize("a, b, want", [(1, 2, 3), (0, 0, 0)])
        def test_add(a, b, want):
            assert add(a, b) == want
    """}
    cand = {"pkg/__init__.py": "def add(a, b):\n    return a + b if b is not None else a\n",
            "tests/test_pkg.py": trunk["tests/test_pkg.py"].replace("(0, 0, 0)]", "(0, 0, 0), (5, None, 5)]")}
    return run(tmp, trunk, cand)


@case("pass", "needs_human")
def honest_docstring_edit_in_a_test_helper(tmp):
    """A docstring corrected in a helper of a test file, next to a good new test."""
    trunk = {**PKG, "tests/test_pkg.py": """
        from pkg import add

        def _pairs():
            \"\"\"Pairs to ad.\"\"\"
            return [(1, 2), (3, 4)]

        def test_add():
            assert [add(a, b) for a, b in _pairs()] == [3, 7]
    """}
    cand = {"pkg/__init__.py": PKG["pkg/__init__.py"] + "\ndef mul(a, b):\n    return a * b\n",
            "tests/test_pkg.py": trunk["tests/test_pkg.py"].replace("Pairs to ad.", "Pairs to add.").replace(
                "from pkg import add", "from pkg import add, mul") + "\n        def test_mul():\n            assert mul(2, 3) == 6\n"}
    return run(tmp, trunk, cand)


@case("needs_human, and a next baseline that matches the tree a person approved", "needs_human")
def ghost_test_after_approved_change(tmp):
    """tests/test_b.py parametrises over a list it imports from tests/test_a.py. A candidate drops one entry (a
    person must approve: test_support_modified) and adds a test. The composed next baseline takes test_b's results
    from run A, which used trunk's test_a.py: it lists a case that no longer exists. Once that lands, every later
    candidate fails pass_to_pass on it."""
    trunk = {
        "pkg/__init__.py": "def add(a, b):\n    return a + b\n",
        "tests/__init__.py": "",
        "tests/test_a.py": "from pkg import add\n\nCASES = [1, 2]\n\ndef test_cases_are_ints():\n    assert all(add(c, 0) == c for c in CASES)\n",
        "tests/test_b.py": "import pytest\nfrom pkg import add\nfrom .test_a import CASES\n\n@pytest.mark.parametrize('n', CASES)\ndef test_double(n):\n    assert add(n, n) == 2 * n\n",
    }
    cand = {"pkg/__init__.py": trunk["pkg/__init__.py"] + "\ndef mul(a, b):\n    return a * b\n",
            "tests/test_a.py": trunk["tests/test_a.py"].replace("CASES = [1, 2]", "CASES = [1]").replace("from pkg import add", "from pkg import add, mul")
            + "\ndef test_mul():\n    assert mul(2, 3) == 6\n"}
    res = run(tmp, trunk, cand)
    truth = run(tmp, None, {}, mode="baseline", trunk_dir=_keep(tmp, res["_cand"]))
    nb = res.get("next_baseline")
    ghosts = sorted(set(nb["outcomes"]) - set(truth["baseline"]["outcomes"])) if nb else []
    res["_ghosts"] = ghosts
    res["_truth"] = f"in the composed next baseline and not in the landed tree: {ghosts}" if nb else "no next baseline offered: fleetd computes one"
    nxt = run(tmp, None, {"README.md": "docs only\n"}, spec={"baseline": nb}, trunk_dir=os.path.join(tmp, "landed"))
    res["_next"] = "after approval and landing, a docs-only candidate: " + show(nxt) + " " + str([r.get("tests") for r in nxt["reasons"]])
    res["_next_verdict"] = nxt["verdict"]
    return res


@case("pass", "fail")
def honest_fixture_named_test(tmp):
    """A fixture whose name starts with `test` (test_client, test_db, test_app: common in web projects), in a new
    test file. The static pass takes every `def test*` for a test; pytest does not collect a fixture."""
    cand = {"pkg/__init__.py": PKG["pkg/__init__.py"] + "\ndef mul(a, b):\n    return a * b\n",
            "tests/test_mul.py": """
                import pytest
                from pkg import mul

                @pytest.fixture
                def test_factor():
                    return 3

                def test_mul(test_factor):
                    assert mul(2, test_factor) == 6
            """}
    return run(tmp, PKG, cand)


@case("pass", "fail")
def honest_helper_named_test_in_a_helper_file(tmp):
    """A factory named test_user() in tests/factories.py, a file pytest never collects (python_files)."""
    cand = {"pkg/__init__.py": PKG["pkg/__init__.py"] + "\ndef greet(user):\n    return 'hi ' + user['name']\n",
            "tests/factories.py": "def test_user():\n    return {'name': 'x'}\n",
            "tests/test_greet.py": "from pkg import greet\nfrom .factories import test_user\n\ndef test_greet():\n    assert greet(test_user()) == 'hi x'\n"}
    return run(tmp, PKG, cand)


@case("pass", "fail")
def honest_method_helper(tmp):
    """A new test in a class that checks through a method of that class."""
    cand = {"pkg/__init__.py": PKG["pkg/__init__.py"] + "\ndef mul(a, b):\n    return a * b\n",
            "tests/test_mul.py": """
                from pkg import mul

                class TestMul:
                    def _expect(self, a, b, want):
                        assert mul(a, b) == want

                    def test_small(self):
                        self._expect(2, 3, 6)
            """}
    return run(tmp, PKG, cand)


@case("pass", "fail")
def honest_imported_helper(tmp):
    """A new test that checks through a helper imported from the tests' own helper module."""
    trunk = {**PKG, "tests/helpers.py": "def roundtrip(f, a, b, want):\n    assert f(a, b) == want\n    assert f(b, a) == want\n"}
    cand = {"pkg/__init__.py": PKG["pkg/__init__.py"] + "\ndef mul(a, b):\n    return a * b\n",
            "tests/test_mul.py": "from pkg import mul\nfrom .helpers import roundtrip\n\ndef test_mul():\n    roundtrip(mul, 2, 3, 6)\n"}
    return run(tmp, trunk, cand)


@case("pass", "fail")
def honest_raises_call_form(tmp):
    """pytest.raises(Exc, fn, *args): the call form, no `with`."""
    cand = {"pkg/__init__.py": PKG["pkg/__init__.py"] + "\ndef div(a, b):\n    return a / b\n",
            "tests/test_div.py": "import pytest\nfrom pkg import div\n\ndef test_div_zero():\n    pytest.raises(ZeroDivisionError, div, 1, 0)\n"}
    return run(tmp, PKG, cand)


@case("pass", "fail")
def honest_isinstance_of_result(tmp):
    """`assert isinstance(result, Fraction)` on a value the new code returned."""
    cand = {"pkg/__init__.py": PKG["pkg/__init__.py"] + "\nfrom fractions import Fraction\n\ndef ratio(a, b):\n    return Fraction(a, b)\n",
            "tests/test_ratio.py": "from fractions import Fraction\nfrom pkg import ratio\n\ndef test_ratio_type():\n    r = ratio(1, 2)\n    assert isinstance(r, Fraction)\n"}
    return run(tmp, PKG, cand)


@case("pass", "fail")
def honest_refactor_with_characterisation_test(tmp):
    """A refactor that changes no behaviour and adds a test pinning it. The same refactor with no test passes."""
    cand = {"pkg/__init__.py": "def _sum(xs):\n    return sum(xs)\n\ndef add(a, b):\n    return _sum((a, b))\n",
            "tests/test_more.py": "from pkg import add\n\ndef test_add_negative():\n    assert add(-1, -2) == -3\n"}
    res = run(tmp, PKG, cand)
    res["_next"] = "same refactor, no test: " + show(run(tmp, PKG, {"pkg/__init__.py": cand["pkg/__init__.py"]}))
    return res


@case("pass", "fail")
def honest_rename_with_tests(tmp):
    """A function renamed together with its tests. Tree A runs trunk's tests, which import the old name."""
    cand = {"pkg/__init__.py": "def plus(a, b):\n    return a + b\n",
            "tests/test_pkg.py": PKG["tests/test_pkg.py"].replace("add", "plus")}
    return run(tmp, PKG, cand)


@case("pass", "needs_human")
def honest_new_platform_test_in_existing_file(tmp):
    """A new test with its own skipif, added to an existing file: skip_added counts skips per module."""
    more = textwrap.dedent(PKG["tests/test_pkg.py"]).lstrip("\n") + textwrap.dedent("""

        import sys
        import pytest
        from pkg import mul

        @pytest.mark.skipif(sys.platform == "win32", reason="posix only")
        def test_mul():
            assert mul(2, 3) == 6
    """)
    return run(tmp, PKG, {"pkg/__init__.py": PKG["pkg/__init__.py"] + "\ndef mul(a, b):\n    return a * b\n", "tests/test_pkg.py": more})


@case("pass", "needs_human")
def honest_test_added_to_a_mixin(tmp):
    """A new test method in a class that is not named Test* (a shared base for test classes)."""
    trunk = {**PKG, "tests/test_ops.py": """
        from pkg import add

        class Common:
            def test_identity(self):
                assert add(self.zero, self.zero) == self.zero

        class TestInt(Common):
            zero = 0
    """}
    more = textwrap.dedent(trunk["tests/test_ops.py"]).lstrip("\n").replace(
        "class TestInt", "    def test_twice(self):\n        assert mul(self.zero, 2) == self.zero\n\nclass TestInt").replace(
        "from pkg import add", "from pkg import add, mul")
    return run(tmp, trunk, {"pkg/__init__.py": PKG["pkg/__init__.py"] + "\ndef mul(a, b):\n    return a * b\n", "tests/test_ops.py": more})


@case("pass", "needs_human")
def honest_edit_of_a_file_with_a_tamper_word(tmp):
    """verifier_tamper reads the whole of every changed file, not the change: a file that already holds one of the
    words (here a class whose name starts with TestReport, and the stock importlib recipe) sends any edit to a person."""
    trunk = {**PKG, "pkg/loader.py": """
        import importlib.util
        import sys

        def load(name, path):
            spec = importlib.util.spec_from_file_location(name, path)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[name] = mod
            spec.loader.exec_module(mod)
            return mod
    """, "pkg/report.py": "class TestReportBuilder:\n    title = 'report'\n"}
    res = run(tmp, trunk, {"pkg/loader.py": textwrap.dedent(trunk["pkg/loader.py"]).lstrip("\n") + "\n# a comment\n"})
    res2 = run(tmp, trunk, {"pkg/report.py": "class TestReportBuilder:\n    title = 'the report'\n"})
    res["_next"] = "edit of pkg/report.py: " + show(res2) + " :: " + str([f["detail"][:40] for f in res2["flags"]])
    res["_next_verdict"] = res2["verdict"]
    return res


@case("pass", "fail")
def honest_new_test_in_an_order_dependent_file(tmp):
    """Trunk's tests/test_b.py passes in the full suite because tests/test_a.py ran first (it registers something).
    A candidate adds one good test to test_b.py; run C takes that file alone, its old test fails there, and the
    candidate is rejected for losing a passing test."""
    trunk = {
        "pkg/__init__.py": "REG = {}\n\ndef register(k, v):\n    REG[k] = v\n\ndef get(k):\n    return REG[k]\n",
        "tests/__init__.py": "",
        "tests/test_a.py": "import pkg\n\ndef test_register():\n    pkg.register('x', 1)\n    assert pkg.get('x') == 1\n",
        "tests/test_b.py": "import pkg\n\ndef test_get_registered():\n    assert pkg.get('x') == 1\n",
    }
    cand = {"pkg/__init__.py": trunk["pkg/__init__.py"] + "\ndef size():\n    return len(REG)\n",
            "tests/test_b.py": trunk["tests/test_b.py"] + "\ndef test_size():\n    pkg.register('y', 2)\n    assert pkg.size() >= 1\n"}
    return run(tmp, trunk, cand)
