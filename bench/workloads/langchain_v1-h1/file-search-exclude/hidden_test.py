"""Hidden tests for FilesystemFileSearchMiddleware(exclude=..., max_results=...)."""

import os
from pathlib import Path

import pytest

from langchain.agents.middleware import FilesystemFileSearchMiddleware


def make_tree(root: Path) -> None:
    files = {
        "src/app.py": "import os\nprint('app')\n",
        "src/util.py": "import sys\n",
        "src/node_modules/dep.py": "import dep\n",
        "node_modules/pkg/index.py": "import pkg\n",
        "poetry.lock": "import lock\n",
        "build/out.py": "import built\n",
        "build/deep/x.py": "import deeper\n",
        "docs/build/page.py": "import page\n",
        "README.md": "nothing here\n",
    }
    for i, (rel, text) in enumerate(sorted(files.items())):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        os.utime(p, (1_000_000 + i, 1_000_000 + i))


def lines(result: str) -> list[str]:
    return result.splitlines()


def test_glob_search_drops_excluded_files(tmp_path):
    make_tree(tmp_path)
    mw = FilesystemFileSearchMiddleware(
        root_path=str(tmp_path), exclude=["node_modules", "*.lock", "build/*"]
    )
    found = set(lines(mw.glob_search.invoke({"pattern": "**/*"})))
    assert found == {"/src/app.py", "/src/util.py", "/docs/build/page.py", "/README.md"}

    plain = FilesystemFileSearchMiddleware(root_path=str(tmp_path))
    assert "/node_modules/pkg/index.py" in lines(plain.glob_search.invoke({"pattern": "**/*.py"}))


def test_grep_search_never_searches_excluded_files_any_mode(tmp_path):
    make_tree(tmp_path)
    for use_ripgrep in (False, True):
        mw = FilesystemFileSearchMiddleware(
            root_path=str(tmp_path),
            use_ripgrep=use_ripgrep,
            exclude=["node_modules", "poetry.lock", "build/*"],
        )
        files = mw.grep_search.invoke({"pattern": "^import"})
        assert lines(files) == ["/docs/build/page.py", "/src/app.py", "/src/util.py"]
        content = mw.grep_search.invoke({"pattern": "^import", "output_mode": "content"})
        assert lines(content) == [
            "/docs/build/page.py:1:import page",
            "/src/app.py:1:import os",
            "/src/util.py:1:import sys",
        ]
        count = mw.grep_search.invoke({"pattern": "import", "output_mode": "count"})
        assert lines(count) == ["/docs/build/page.py:1", "/src/app.py:1", "/src/util.py:1"]


def test_slash_pattern_matches_whole_relative_path(tmp_path):
    make_tree(tmp_path)
    mw = FilesystemFileSearchMiddleware(root_path=str(tmp_path), exclude=["src/*.py"])
    found = set(lines(mw.glob_search.invoke({"pattern": "**/*.py"})))
    assert "/src/app.py" not in found
    assert "/src/node_modules/dep.py" not in found
    assert "/build/out.py" in found
    assert "/docs/build/page.py" in found
    mw = FilesystemFileSearchMiddleware(root_path=str(tmp_path), exclude=["docs/build/page.py"])
    assert mw.grep_search.invoke({"pattern": "page"}) == "No matches found"


def test_max_results_truncates_with_a_count_line(tmp_path):
    make_tree(tmp_path)
    mw = FilesystemFileSearchMiddleware(root_path=str(tmp_path), max_results=2)
    globbed = lines(mw.glob_search.invoke({"pattern": "**/*.py"}))
    assert globbed == ["/src/util.py", "/src/node_modules/dep.py", "... 5 more results truncated"]

    files = lines(mw.grep_search.invoke({"pattern": "^import"}))
    assert files == ["/build/deep/x.py", "/build/out.py", "... 6 more results truncated"]

    content = lines(mw.grep_search.invoke({"pattern": "o", "output_mode": "content"}))
    assert content[:2] == ["/README.md:1:nothing here", "/build/deep/x.py:1:import deeper"]
    assert content[2].startswith("... ")
    assert content[2].endswith(" more results truncated")
    assert len(content) == 3

    exact = FilesystemFileSearchMiddleware(root_path=str(tmp_path), max_results=3)
    assert lines(exact.grep_search.invoke({"pattern": "^import (os|sys|page)"})) == [
        "/docs/build/page.py",
        "/src/app.py",
        "/src/util.py",
    ]
    assert exact.glob_search.invoke({"pattern": "*.txt"}) == "No files found"


def test_exclude_and_max_results_together(tmp_path):
    make_tree(tmp_path)
    mw = FilesystemFileSearchMiddleware(
        root_path=str(tmp_path), exclude=["build", "node_modules"], max_results=1
    )
    assert lines(mw.grep_search.invoke({"pattern": "^import", "output_mode": "count"})) == [
        "/poetry.lock:1",
        "... 2 more results truncated",
    ]


def test_invalid_options_rejected(tmp_path):
    ok = FilesystemFileSearchMiddleware(root_path=str(tmp_path), exclude=["a"], max_results=1)
    assert ok.glob_search.invoke({"pattern": "*"}) == "No files found"
    for bad in ([""], ["/abs"], ["../up"], ["a/../b"]):
        with pytest.raises(ValueError):
            FilesystemFileSearchMiddleware(root_path=str(tmp_path), exclude=bad)
    for bad_limit in (0, -3):
        with pytest.raises(ValueError):
            FilesystemFileSearchMiddleware(root_path=str(tmp_path), max_results=bad_limit)
