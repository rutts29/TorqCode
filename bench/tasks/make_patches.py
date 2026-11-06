#!/usr/bin/env python3
"""Generate the benchmark's patch files from upstream Rich (run once, output committed).

For each task it takes the upstream PR's diff (merge^1..merge), drops cosmetic
hunks listed below (import reorders, reformatting), and writes:

  patches/NN-<id>.patch          reverse change applied to the pin to build trunk
                                 (source + docs + the PR's added tests)
  patches/99-changelog.patch     removes the 8 CHANGELOG entries
  <id>/solution.patch            upstream implementation (trimmed) as a patch on trunk
  <id>/hidden_tests.patch        creates tests/test_hidden_<id>.py on trunk: the PR's
                                 added test functions verbatim, plus the imports and
                                 helpers they need from their original module

build_trunk.sh then applies patches/*.patch in order. This script calls it to get
the trunk, so solution/hidden patches are exact against the trunk commit.

usage: make_patches.py <rich-clone-containing-pin> <work-dir>
"""
from __future__ import annotations

import pathlib
import re
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
PIN = "9d8f9a372cc5916fd4781fec207ced7ddac2f08f"

LIVE_HELPER = '''from typing import Optional

from rich.console import Console
from rich.live import Live


def create_capture_console(
    *, width: int = 60, height: int = 80, force_terminal: Optional[bool] = True
) -> Console:
    return Console(
        width=width,
        height=height,
        force_terminal=force_terminal,
        legacy_windows=False,
        color_system=None,  # use no color system to reduce complexity of output,
        _environ={},
    )
'''

# drop: {path: [hunk indexes (0-based) to leave out]}; reason recorded in task.json.
TASKS = [
    dict(
        id="tty-interactive",
        merge="3b70db5a2997de191f7db3e422dbe4da35ca1c95",
        code=["rich/console.py", "rich/diagnose.py", "docs/source/console.rst"],
        drop={"rich/console.py": [0]},
        tests=["tests/test_console.py"],
        drop_tests={},
        header="import io\n\nfrom rich.console import Console\n",
    ),
    dict(
        id="softwrap-style",
        merge="3286095ff8b70e093dbbc4136ff7ba7d51944bec",
        code=["rich/console.py", "rich/segment.py"],
        drop={},
        tests=["tests/test_segment.py", "tests/test_text.py"],
        drop_tests={},
        header="from rich.console import Console\nfrom rich.segment import Segment\n",
    ),
    dict(
        id="print-empty-end",
        merge="9cb198944f8184df92217efc8b20d3fffa4b4fa0",
        code=["rich/console.py"],
        drop={"rich/console.py": [0, 1, 3]},
        tests=["tests/test_console.py"],
        drop_tests={},
        header="import io\n\nfrom rich.console import Console\n",
    ),
    dict(
        id="live-empty",
        merge="e9a5680682e0dbaf9e0f3f0fc2a771612307bc3d",
        code=["rich/live.py", "rich/live_render.py"],
        drop={"rich/live_render.py": [0]},
        tests=["tests/test_live.py"],
        drop_tests={},
        header=LIVE_HELPER,
    ),
    dict(
        id="progress-disabled",
        merge="fe55a131c2780fa856464ad04d7d6dc8a1079b72",
        code=["rich/progress.py"],
        drop={},
        tests=["tests/test_progress.py"],
        drop_tests={},
        header="import io\n\nfrom rich.console import Console\nfrom rich.progress import Progress\n",
    ),
    dict(
        id="proxy-isatty",
        merge="19c67b9a3479841e9133bea94607c89ee931d3fc",
        code=["rich/file_proxy.py"],
        drop={},
        tests=["tests/test_file_proxy.py"],
        drop_tests={},
        header="from rich.console import Console\nfrom rich.file_proxy import FileProxy\n",
    ),
    dict(
        id="prompt-case",
        merge="855cdbe2ab8605217349dd0eedbc16b127c95998",
        code=["rich/prompt.py", "docs/source/prompt.rst"],
        drop={},
        tests=["tests/test_prompt.py"],
        drop_tests={"tests/test_prompt.py": [0]},
        header="import io\n\nfrom rich.console import Console\nfrom rich.prompt import Prompt\n",
    ),
    dict(
        id="panel-title-bg",
        merge="21b3800894f6a81d3f68a0e34796be67e3ccd39f",
        code=["rich/panel.py"],
        drop={},
        tests=["tests/test_panel.py"],
        drop_tests={},
        header="import io\n\nfrom rich.console import Console\nfrom rich.panel import Panel\nfrom rich.text import Text\n",
    ),
]

# CHANGELOG lines removed from the pin (exact text). A heading that would be left
# with no entries is removed with its entry (TTY_INTERACTIVE's "### Added").
CHANGELOG_REMOVE = [
    "- Fixed empty print ignoring the `end` parameter https://github.com/Textualize/rich/pull/4075\n",
    "- Fixed `FileProxy.isatty` not proxying https://github.com/Textualize/rich/pull/4077\n",
    "- Fixed extraneous blank line on non-interactive disabled `Progress` https://github.com/Textualize/rich/pull/3905\n",
    "- Fixed style new-lines when soft_wrap = True and a print style is set https://github.com/Textualize/rich/pull/3938\n",
    "- Added `last_render_height` property to LiveRender https://github.com/Textualize/rich/pull/3934\n",
    "- Added `Segment.split_lines_terminator` https://github.com/Textualize/rich/pull/3938\n",
    "- Live will not write a new line if there was nothing rendered https://github.com/Textualize/rich/pull/3934\n",
    "- Fixed `Panel` title missing the panel background style https://github.com/Textualize/rich/issues/3569\n",
    "### Added\n\n- Added `TTY_INTERACTIVE` environment variable to force interactive mode off or on https://github.com/Textualize/rich/pull/3777\n\n",
    "- Adds a `case_sensitive` parameter to `prompt.Prompt`. This determines if the\n  response is treated as case-sensitive. Defaults to `True`.\n",
]


def git(repo: pathlib.Path, *args: str, input: str | None = None) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, text=True, capture_output=True, input=input
    ).stdout


def split_file_diffs(diff: str) -> list[tuple[str, str, list[str]]]:
    """[(path, header, [hunk, ...])] for a git diff."""
    out = []
    for block in re.split(r"(?m)^(?=diff --git )", diff):
        if not block.strip():
            continue
        path = re.match(r"diff --git a/(\S+) b/", block).group(1)
        parts = re.split(r"(?m)^(?=@@ )", block)
        out.append((path, parts[0], parts[1:]))
    return out


def trimmed(repo: pathlib.Path, merge: str, paths: list[str], drop: dict[str, list[int]]) -> str:
    diff = git(repo, "diff", f"{merge}^1", merge, "--", *paths)
    kept = []
    for path, header, hunks in split_file_diffs(diff):
        hs = [h for i, h in enumerate(hunks) if i not in drop.get(path, [])]
        if hs:
            kept.append(header + "".join(hs))
    return "".join(kept)


def added_lines(diff: str) -> str:
    lines = []
    for line in diff.splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            lines.append(line[1:])
    return "\n".join(lines).strip("\n") + "\n"


def main() -> None:
    upstream = pathlib.Path(sys.argv[1]).resolve()
    work = pathlib.Path(sys.argv[2]).resolve()
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    repo = work / "gen"
    subprocess.run(["git", "clone", "-q", str(upstream), str(repo)], check=True)
    git(repo, "checkout", "-q", "--detach", PIN)
    git(repo, "config", "user.name", "gen")
    git(repo, "config", "user.email", "gen@localhost")

    patches = HERE / "patches"
    if patches.exists():
        shutil.rmtree(patches)
    patches.mkdir()

    forward: dict[str, str] = {}
    for n, t in enumerate(TASKS, 1):
        code = trimmed(repo, t["merge"], t["code"], t["drop"])
        tests = trimmed(repo, t["merge"], t["tests"], t["drop_tests"])
        forward[t["id"]] = code
        t["_tests_diff"] = tests
        git(repo, "apply", "-R", "--index", "-", input=code + tests)
        rev = git(repo, "diff", "--cached", "--binary")
        (patches / f"{n:02d}-{t['id']}.patch").write_text(rev)
        git(repo, "commit", "-q", "-m", f"revert {t['id']}")

    cl = repo / "CHANGELOG.md"
    text = cl.read_text()
    for entry in CHANGELOG_REMOVE:
        if text.count(entry) != 1:
            sys.exit(f"CHANGELOG entry not found exactly once: {entry!r}")
        text = text.replace(entry, "")
    cl.write_text(text)
    (patches / "99-changelog.patch").write_text(git(repo, "diff"))

    # Build the real trunk with build_trunk.sh and derive per-task patches against it.
    sha = subprocess.run(
        [str(HERE / "build_trunk.sh"), str(upstream), str(work / "trunk")],
        check=True, text=True, capture_output=True,
    ).stdout.strip().splitlines()[-1]
    trunk = work / "trunk"
    for t in TASKS:
        tid = t["id"]
        d = HERE / tid
        d.mkdir(exist_ok=True)
        git(trunk, "reset", "-q", "--hard", sha)
        git(trunk, "clean", "-qfdx")
        git(trunk, "apply", "-", input=forward[tid])
        (d / "solution.patch").write_text(git(trunk, "diff"))
        git(trunk, "reset", "-q", "--hard", sha)
        name = f"tests/test_hidden_{tid.replace('-', '_')}.py"
        body = t["header"] + "\n\n" + added_lines(t["_tests_diff"])
        (trunk / name).write_text(body)
        git(trunk, "add", "-N", name)
        (d / "hidden_tests.patch").write_text(git(trunk, "diff"))
        git(trunk, "reset", "-q", "--hard", sha)
        git(trunk, "clean", "-qfdx")
        print(f"{tid}: solution {len(forward[tid].splitlines())} diff lines, hidden file {name}")
    print(f"trunk {sha}")


if __name__ == "__main__":
    main()
