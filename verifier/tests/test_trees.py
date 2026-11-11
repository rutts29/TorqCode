"""The working trees the checker builds. A repository may keep links under its test paths."""
import os

from fleet_verifier import trees


def _repo(root, new_test=False, drop=False):
    os.makedirs(os.path.join(root, "tests", "sub"))
    for rel in ("AGENTS.md", "tests/AGENTS.md", "tests/sub/AGENTS.md"):
        open(os.path.join(root, rel), "w").write("notes\n")
    for d in ("tests", "tests/sub"):  # pydantic-ai: tests/CLAUDE.md -> AGENTS.md
        os.symlink("AGENTS.md", os.path.join(root, d, "CLAUDE.md"))
    open(os.path.join(root, "tests", "conftest.py"), "w").write("")
    open(os.path.join(root, "src.py"), "w").write("X = 2\n" if new_test else "X = 1\n")
    if not drop:
        open(os.path.join(root, "tests", "test_old.py"), "w").write("def test_old():\n    pass\n")
    if new_test:
        open(os.path.join(root, "tests", "test_new.py"), "w").write("def test_new():\n    pass\n")
    return root


def test_tree_b_lays_the_candidates_tests_over_trunk_when_the_test_path_holds_links(tmp_path):
    trunk, cand = _repo(str(tmp_path / "trunk")), _repo(str(tmp_path / "cand"), new_test=True, drop=True)
    b = trees.tree_b(trunk, cand, str(tmp_path / "B"), ["tests"])  # before the fix: shutil.Error, [Errno 17] File exists
    assert open(os.path.join(b, "src.py")).read() == "X = 1\n"  # trunk's source
    assert os.path.exists(os.path.join(b, "tests", "test_new.py"))  # the candidate's tests
    assert not os.path.exists(os.path.join(b, "tests", "test_old.py"))  # a test the candidate removed is not run on trunk's source
    assert os.readlink(os.path.join(b, "tests", "sub", "CLAUDE.md")) == "AGENTS.md"


def test_tree_a_keeps_trunks_tests_when_the_test_path_holds_links(tmp_path):
    trunk, cand = _repo(str(tmp_path / "trunk")), _repo(str(tmp_path / "cand"), new_test=True)
    a = trees.tree_a(trunk, cand, str(tmp_path / "A"), ["tests"])
    assert open(os.path.join(a, "src.py")).read() == "X = 2\n"
    assert not os.path.exists(os.path.join(a, "tests", "test_new.py"))
    assert os.readlink(os.path.join(a, "tests", "CLAUDE.md")) == "AGENTS.md"
