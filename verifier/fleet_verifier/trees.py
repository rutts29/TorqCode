"""Build the working trees under /work. Sources are plain exported trees mounted read-only."""
import os
import shutil
import stat

SKIP = shutil.ignore_patterns(".git", "__pycache__", "node_modules", ".venv")


def rm(path):
    def fix(func, p, _exc):
        os.chmod(os.path.dirname(p), 0o755)
        os.chmod(p, stat.S_IRWXU)
        func(p)

    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path, onexc=fix)
    elif os.path.lexists(path):
        os.remove(path)


def copy(src, dst):
    if os.path.isdir(src):
        shutil.copytree(src, dst, ignore=SKIP, symlinks=True, dirs_exist_ok=True)
    elif os.path.isfile(src):
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)


def conftests(root):
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in (".git", "__pycache__", "node_modules", ".venv")]
        if "conftest.py" in files:
            yield os.path.relpath(os.path.join(d, "conftest.py"), root)


def tree_a(trunk, cand, dst, test_paths):
    """Candidate source; every test-path file and conftest.py is trunk's, candidate-only ones are gone."""
    copy(cand, dst)
    for rel in list(conftests(dst)) + list(test_paths):
        rm(os.path.join(dst, rel))
    for rel in [*test_paths, *conftests(trunk)]:
        copy(os.path.join(trunk, rel), os.path.join(dst, rel))
    return dst


def tree_b(trunk, cand, dst, test_paths):
    """Trunk source with the candidate's tests (and conftests) laid over it."""
    copy(trunk, dst)
    for rel in [*test_paths, *conftests(cand)]:
        # Trunk's copy goes first: laying a tree over one that holds the same symlink fails ("File exists"), which made
        # every verification of a change with new tests an error on a repo with a link under its tests (pydantic-ai's
        # tests/CLAUDE.md -> AGENTS.md, measured run of 2026-11-11). A test the candidate removed is gone here too.
        rm(os.path.join(dst, rel))
        copy(os.path.join(cand, rel), os.path.join(dst, rel))
    return dst


def tree_c(cand, dst):
    copy(cand, dst)
    return dst
