"""The cost of one check outside its test runs: the runner's git setup (one per run) and the run plan's import scan.

Measured on pydantic-ai-long's real job J5 (pilot of 2026-11-12) in the checker container: `git add` of the 296 MB tree
took 13.1 s per run, 10 s of it zlib (docs/proof/check-cost/); the plan's test_imports parsed all 840 of trunk's test
files again after the static pass had parsed them (10.5 s of 13). Both must give exactly what they gave before."""
import ast
import os
import subprocess
import sys

import pytest

from fleet_verifier import runner, testdiff
from fleet_verifier.isolation import Isolation
from helpers import make_tree

BIG = "a" * (2 << 20)  # compresses about 1000 to 1: a compressed object would be a few KB


def git(tree, *args):
    return subprocess.run(["git", *args], cwd=tree, capture_output=True, text=True, check=True).stdout


def test_the_tree_commit_stores_objects_uncompressed_and_is_the_same_repo(tmp_path):
    tree = make_tree(tmp_path / "tree", {"pkg/__init__.py": "X = 1\n", "data/big.txt": BIG, "tests/test_x.py": "def test_x():\n    pass\n"})
    home = tmp_path / "home"
    home.mkdir()
    env = runner.env_for(str(tmp_path), {"HOME": str(home)})
    with open(tmp_path / "log", "w") as log:
        runner._commit_tree(tree, env, Isolation(False), log)
    blob = git(tree, "rev-parse", "HEAD:data/big.txt").strip()
    loose = os.path.join(tree, ".git", "objects", blob[:2], blob[2:])
    assert os.path.getsize(loose) >= len(BIG), os.path.getsize(loose)  # stored, not deflated (before: ~2 KB)
    assert git(tree, "cat-file", "-p", "HEAD:data/big.txt") == BIG  # the same object, readable as ever
    assert sorted(git(tree, "ls-files").split()) == ["data/big.txt", "pkg/__init__.py", "tests/test_x.py"]
    assert git(tree, "status", "--porcelain") == "" and git(tree, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"
    assert not os.listdir(os.path.join(tree, ".git", "objects", "pack")) and not os.path.exists(os.path.join(tree, ".git", "hooks"))
    assert "looseCompression" not in open(os.path.join(tree, ".git", "config")).read()  # a test's own git gets git's defaults


SOURCE = '''
import a.b, c as d
from e.f import g
from . import rel
from .h import i
if x:
    import j
else:
    from k import l
try:
    import m
except ImportError:
    import n
else:
    import o
finally:
    import p
with q:
    import r
for s in t:
    import u
while v:
    import w
class X:
    import y
    def f(self):
        import z
        async def g():
            import aa
            async with b:
                import bb
            async for c in d:
                import cc
        return lambda: __import__("not_an_import")
match q:
    case 1:
        import dd
    case _:
        from ee import ff
try:
    pass
except* ValueError:
    import gg
@decorator(import_me := 1)
def h():
    global zz
    import hh.ii
'''


def walk_roots(tree):  # the plan's scan before: every node, by ast.walk
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom) and not n.level and n.module:
            out.add(n.module.split(".")[0])
    return out


def test_import_roots_is_ast_walks_answer():
    tree = ast.parse(SOURCE)
    assert testdiff.import_roots(tree) == walk_roots(tree) == {"a", "c", "e", "j", "k", "m", "n", "o", "p", "r", "u", "w", "y", "z",
                                                                "aa", "bb", "cc", "dd", "ee", "gg", "hh"}
    assert testdiff.import_roots(None) == frozenset()
    # and on real code: this checker, its tests and the standard library's own modules
    roots = [os.path.dirname(testdiff.__file__), os.path.dirname(__file__), os.path.dirname(ast.__file__)]
    n = 0
    for root in roots:
        for d, _, fs in os.walk(root):
            for f in fs:
                if f.endswith(".py"):
                    t = testdiff.parse(d, f)
                    if t is not None:
                        assert testdiff.import_roots(t) == walk_roots(t), os.path.join(d, f)
                        n += 1
    assert n > 500, n


def plan_case(tmp_path, n=30):
    trunk_files = {f"tests/test_old{i}.py": f"import helpers\nfrom pkg import add\n\ndef test_{i}():\n    assert add({i}, 0) == {i}\n" for i in range(n)}
    trunk_files["pkg/__init__.py"] = "def add(a, b):\n    return a + b\n"
    trunk_files["tests/conftest.py"] = "import shared_fixture_lib\n"
    trunk = make_tree(tmp_path / "trunk", trunk_files)
    return trunk, trunk_files


def test_the_plan_reads_imports_from_the_static_pass_and_parses_no_trunk_test_file_again(tmp_path, monkeypatch):
    trunk, files = plan_case(tmp_path)
    cand = make_tree(tmp_path / "cand", {**files, "tests/test_new.py": "from pkg import add\n\ndef test_new():\n    assert add(1, 1) == 2\n"})
    analysis = testdiff.analyse(trunk, cand, ["tests"])
    differing = {"tests/test_new.py"}
    parsed = []
    real = testdiff.parse
    monkeypatch.setattr(testdiff, "parse", lambda root, rel: parsed.append(rel) or real(root, rel))
    assert testdiff.additive(trunk, cand, ["tests"], analysis, differing) == (True, "")
    assert parsed == ["tests/conftest.py"], parsed  # before: all 31 of trunk's test files, parsed a second time
    # the same answer without the static pass's imports (the scan as it was), also where the imports decide it
    parsed.clear()
    assert testdiff.test_imports(trunk, ["tests"], analysis["trunk_imports"]) == testdiff.test_imports(trunk, ["tests"]) == {"helpers", "pkg", "shared_fixture_lib"}
    assert len(parsed) == 32
    for new in ("tests/helpers/test_h.py", "tests/shared_fixture_lib/test_s.py"):
        cand2 = make_tree(tmp_path / ("cand-" + new.split("/")[1]), {**files, new: "def test_h():\n    assert 1 + 1 == 2\n"})
        a2 = testdiff.analyse(trunk, cand2, ["tests"])
        got = testdiff.additive(trunk, cand2, ["tests"], a2, {new})
        assert got == testdiff.additive(trunk, cand2, ["tests"], {**a2, "trunk_imports": {}}, {new}) and got[0] is False, got


def test_trunk_imports_hold_trunks_bytes_for_changed_and_removed_files(tmp_path):
    trunk, files = plan_case(tmp_path, 3)
    cand_files = {k: v for k, v in files.items() if k != "tests/test_old2.py"}
    cand_files["tests/test_old1.py"] = "import other\n" + files["tests/test_old1.py"]
    cand = make_tree(tmp_path / "cand", cand_files)
    imports = testdiff.analyse(trunk, cand, ["tests"])["trunk_imports"]
    assert imports == {f"tests/test_old{i}.py": frozenset({"helpers", "pkg"}) for i in range(3)}  # trunk's, not the candidate's
    assert "tests/conftest.py" not in imports  # a harness file the static pass does not parse: the plan parses it




# ---------------------------------------------------------------- tree A's repo made while the static pass runs

GIT_TEST = ("import subprocess\n\n\ndef test_the_tree_is_a_repo():\n"
            "    files = subprocess.check_output(['git', 'ls-files'], text=True).split()\n"
            "    assert 'tests/test_git.py' in files and 'pkg/__init__.py' in files\n"
            "    assert len(subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()) == 40\n"
            "    assert subprocess.check_output(['git', 'status', '--porcelain'], text=True) == ''\n")
GTRUNK = {"pkg/__init__.py": "def add(a, b):\n    return a + b\n", "tests/__init__.py": "",
          "tests/test_git.py": GIT_TEST, "tests/test_a.py": "from pkg import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"}
GIDS = ["tests/test_git.py::test_the_tree_is_a_repo", "tests/test_a.py::test_add"]


@pytest.fixture
def gcheck(tmp_path, monkeypatch):
    import contextlib, io, json, shutil  # noqa: E401
    from fleet_verifier import __main__ as cli
    monkeypatch.setenv("FLEET_DEPS", str(tmp_path / "nodeps"))
    made = []
    real = cli.prepare
    share = Isolation.share

    def strict(self, root):  # as in the container: a tree's .git is the runner's, and the reporter cannot chmod it
        if os.path.exists(os.path.join(root, ".git")):
            raise PermissionError(f"[Errno 1] Operation not permitted: '{root}/.git'")
        return share(self, root)
    monkeypatch.setattr(Isolation, "share", strict)
    monkeypatch.setattr(cli, "prepare", lambda tree, *a: made.append(tree) or real(tree, *a))
    trunk = make_tree(tmp_path / "trunk", GTRUNK)

    def run(files, base=True):
        cand = tmp_path / "cand"
        shutil.rmtree(cand, ignore_errors=True)
        shutil.copytree(trunk, cand)
        make_tree(cand, files)
        spec = {"test_paths": ["tests"], "timeout_seconds": 60, "git_trees": True, "env": {"PYTHONPATH": os.pathsep.join(p for p in sys.path if p)},
                "baseline": {"outcomes": {i: "passed" for i in GIDS}, "finished": True} if base else None}
        (tmp_path / "spec.json").write_text(json.dumps(spec))
        (tmp_path / "work").mkdir(exist_ok=True)
        made.clear()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["check", "--trunk", trunk, "--cand", str(cand), "--spec", str(tmp_path / "spec.json"), "--work", str(tmp_path / "work")])
        assert code == 0 and not os.listdir(tmp_path / "work")  # nothing left behind, the prepared tree included
        return json.loads(out.getvalue()), list(made)

    return run


def test_the_one_run_plan_runs_in_the_tree_prepared_during_the_static_pass(gcheck):
    res, made = gcheck({"pkg/mul.py": "def mul(a, b):\n    return a * b\n",
                        "tests/test_mul.py": "from pkg.mul import mul\n\n\ndef test_mul():\n    assert mul(2, 3) == 6\n"})
    assert res["verdict"] == "pass", res["reasons"]
    assert res["evidence"]["run_plan"]["single_run"] and [os.path.basename(t) for t in made] == ["A"]
    assert res["next_baseline"]["outcomes"]["tests/test_git.py::test_the_tree_is_a_repo"] == "passed"  # git works in it


def test_the_two_run_plan_drops_the_prepared_tree_and_builds_its_own(gcheck):
    res, made = gcheck({"pkg/__init__.py": "def add(a, b):\n    return b + a\n",
                        "tests/test_a.py": GTRUNK["tests/test_a.py"] + "\n\ndef test_add_zero():\n    assert add(0, 0) == 0\n",
                        "tests/conftest.py": "import pytest\n"})  # a conftest added: two runs
    assert res["evidence"]["run_plan"]["single_run"] is False and [os.path.basename(t) for t in made] == ["A"]
    assert res["evidence"]["pass_to_pass"]["failed"] == [] and res["evidence"]["pass_to_pass"]["counts"].get("passed") == 2, res["evidence"]["pass_to_pass"]


def test_with_trunks_baseline_to_run_first_nothing_is_prepared(gcheck):
    res, made = gcheck({"pkg/mul.py": "def mul(a, b):\n    return a * b\n"}, base=False)
    assert res["verdict"] == "pass" and made == [] and res["baseline"]["outcomes"]["tests/test_git.py::test_the_tree_is_a_repo"] == "passed"
