#!/usr/bin/env python3
"""Generate the heavy workload's patches from upstream Rich (run once, output committed).

Each task is a feature cut out of Rich at the pin by hand: the functions below are the removal,
written as exact-match edits that fail loudly if the pin does not look as expected. For every
cut, this script moves the tests that exercise the feature to tests/test_hidden_<id>.py.

  patches/00-common.patch      edits every tree gets, trunk and solutions alike
  patches/NN-<id>.patch        the removal of one feature (source, docs, examples, tests)
  patches/99-changelog.patch   removes the CHANGELOG entries of the removed features
  <id>/solution.patch          the feature restored on trunk: rich/ only
  <id>/hidden_tests.patch      creates tests/test_hidden_<id>.py on trunk

A solution is computed from whole trees, not by reversing a removal patch: trunk versus "all cuts
except this one". So a solution is exact against trunk whatever else was cut near it.

usage: make_patches.py <rich-clone-containing-pin> <work-dir>
"""
from __future__ import annotations

import ast
import json
import pathlib
import re
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
PIN = "9d8f9a372cc5916fd4781fec207ced7ddac2f08f"


class Tree:
    """Exact-match edits on a checkout. Every edit asserts what it expects to find."""

    def __init__(self, root: pathlib.Path) -> None:
        self.root = root

    def read(self, path: str) -> str:
        # newline="": keep CRLF files (README.de.md) byte for byte
        with open(self.root / path, newline="", encoding="utf-8") as f:
            return f.read()

    def write(self, path: str, text: str) -> None:
        with open(self.root / path, "w", newline="", encoding="utf-8") as f:
            f.write(text)

    def rm(self, *paths: str) -> None:
        for path in paths:
            (self.root / path).unlink()

    def sub(self, path: str, old: str, new: str = "") -> None:
        text = self.read(path)
        if text.count(old) != 1:
            sys.exit(f"{path}: expected exactly one match, found {text.count(old)}: {old!r}")
        self.write(path, text.replace(old, new))

    def cut(self, path: str, start: str, end: str) -> None:
        """Remove from the line starting with `start` up to the line starting with `end`."""
        lines = self.read(path).splitlines(keepends=True)
        begin = [i for i, l in enumerate(lines) if l.startswith(start)]
        if len(begin) != 1:
            sys.exit(f"{path}: start {start!r} matched {len(begin)} lines")
        stop = next((i for i in range(begin[0] + 1, len(lines)) if lines[i].startswith(end)), None)
        if stop is None:
            sys.exit(f"{path}: end {end!r} not found after {start!r}")
        self.write(path, "".join(lines[: begin[0]] + lines[stop:]))

    def regex(self, path: str, pattern: str, new: str = "", count: int = 1) -> None:
        text, n = re.subn(pattern, new, self.read(path), flags=re.S | re.M)
        if n != count:
            sys.exit(f"{path}: pattern matched {n} times, expected {count}: {pattern!r}")
        self.write(path, text)

    def cut_test(self, path: str, name: str) -> None:
        """Remove one top-level test function, with its decorators and the blank lines after it."""
        source = self.read(path)
        lines = source.splitlines(keepends=True)
        node = next(
            (n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == name),
            None,
        )
        if node is None:
            sys.exit(f"{path}: no test named {name}")
        first = min([node.lineno] + [d.lineno for d in node.decorator_list]) - 1
        last = node.end_lineno
        while last < len(lines) and not lines[last].strip():
            last += 1
        self.write(path, "".join(lines[:first] + lines[last:]))


def test_source(upstream: Tree, path: str, name: str, local_import: str | None) -> str:
    """A test function verbatim from the pin, with the feature import moved inside the function.

    The import has to be local: an import at module level would stop the whole hidden file from
    being collected, and pytest aborts a whole run on a collection error."""
    source = upstream.read(path)
    lines = source.splitlines(keepends=True)
    node = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == name)
    first = min([node.lineno] + [d.lineno for d in node.decorator_list]) - 1
    body_first = node.body[0].lineno - 1
    chunk = lines[first : node.end_lineno]
    if local_import:
        chunk.insert(body_first - first, f"    {local_import}\n")
    return "".join(chunk)


# ---------------------------------------------------------------------- the cuts


def common(t: Tree) -> None:
    """Edits that belong to trunk and to every solution: uses of a removed feature in places that
    are not part of the feature (demo code, examples of other features, broken links)."""
    t.sub(
        "rich/highlighter.py",
        '    import json\n\n    console.print_json(json.dumps(obj={"name": "apple", "count": 1}), indent=None)\n',
    )
    t.sub("examples/tree.py", "from rich.filesize import decimal\n")
    t.sub("examples/tree.py", 'f" ({decimal(file_size)})"', 'f" ({file_size} bytes)"')
    t.rm("examples/downloader.py", "examples/cp_progress.py", "examples/file_progress.py", "examples/status.py")
    t.rm("questions/logging_color.question.md")
    t.sub(
        "questions/log_renderables.question.md",
        '  - "Log a Panel or Table to a RichHandler"\n',
    )
    t.regex("FAQ.md", r"^- \[How do I render console markup in RichHandler\?\].*?\n")
    t.regex(
        "FAQ.md",
        r'<a name="how-do-i-render-console-markup-in-richhandler"></a>.*?(?=<a name="incorrect-highlights)',
    )
    t.regex("docs/source/progress.rst", r"^See `downloader\.py .*?\n")
    t.regex("docs/source/progress.rst", r"^Example\n-------\n\n", count=1)


def cut_print_json(t: Tree) -> None:
    t.rm("rich/json.py", "docs/source/reference/json.rst")
    t.cut("rich/console.py", "    def print_json(", "    def update_screen(")
    t.sub(
        "rich/__init__.py",
        '__all__ = ["get_console", "reconfigure", "print", "inspect", "print_json"]',
        '__all__ = ["get_console", "reconfigure", "print", "inspect"]',
    )
    t.cut("rich/__init__.py", "def print_json(", "def inspect(")
    t.sub(
        "rich/__init__.py",
        "from typing import IO, TYPE_CHECKING, Any, Callable, Optional, Union",
        "from typing import IO, TYPE_CHECKING, Any, Optional",
    )
    t.cut("docs/source/console.rst", "Printing JSON", "Low level output")
    t.sub("docs/source/reference.rst", "   reference/json.rst\n")
    t.rm("tests/test_json.py")
    for name in JSON_CONSOLE_TESTS:
        t.cut_test("tests/test_console.py", name)
    for name in JSON_PRINT_TESTS:
        t.cut_test("tests/test_rich_print.py", name)
    t.sub("tests/test_rich_print.py", "import json\n")


def cut_pager(t: Tree) -> None:
    t.rm("rich/pager.py")
    t.sub("rich/console.py", "from .pager import Pager, SystemPager\n")
    t.cut("rich/console.py", "class PagerContext:", "class ScreenContext:")
    t.cut("rich/console.py", "    def pager(", "    def line(")
    t.cut("docs/source/console.rst", "Paging\n", "Alternate screen\n")
    t.cut_test("tests/test_console.py", "test_pager")
    t.sub("tests/test_console.py", "from rich.pager import SystemPager\n")
    t.sub("tests/test_console.py", "from typing import Optional, Tuple, Type, Union", "from typing import Tuple, Type, Union")


def cut_status(t: Tree) -> None:
    t.rm("rich/status.py", "docs/source/reference/status.rst", "tests/test_status.py")
    t.cut("rich/console.py", "    def status(", "    def show_cursor(")
    t.sub("rich/console.py", "    from .status import Status\n")
    t.cut("docs/source/console.rst", "Status\n", "Justify / Alignment\n")
    t.sub("docs/source/reference.rst", "   reference/status.rst\n")
    t.cut_test("tests/test_console.py", "test_status")
    t.sub("tests/test_console.py", "from rich.status import Status\n")
    for readme in sorted(p.name for p in t.root.glob("README*.md")):
        # the block of the README that demonstrates the feature, in every translation
        if readme == "README.ja.md":  # no <details> blocks in this translation
            t.regex(readme, r"^## ステータス\n.*?(?=^## )")
        else:
            t.regex(
                readme,
                r"<details>\r?\n<summary>(?:(?!</details>|<details>).)*?console\.status\((?:(?!</details>).)*?</details>\r?\n\r?\n",
            )


def cut_file_io(t: Tree) -> None:
    t.sub("rich/progress.py", '_I = typing.TypeVar("_I", TextIO, BinaryIO)\n\n\n')
    t.cut("rich/progress.py", "class _Reader(RawIOBase, BinaryIO):", "class ProgressColumn(ABC):")
    t.cut("rich/progress.py", "    def wrap_file(", "    def start_task(")
    t.sub("rich/progress.py", "import io\nimport typing\nimport warnings\n")
    t.sub("rich/progress.py", "from io import RawIOBase, UnsupportedOperation\n")
    t.sub("rich/progress.py", "from mmap import mmap\n")
    t.sub("rich/progress.py", "from os import PathLike, stat\n")
    t.sub("rich/progress.py", "    BinaryIO,\n")
    t.sub("rich/progress.py", "    ContextManager,\n")
    t.sub("rich/progress.py", "    Generic,\n")
    t.sub("rich/progress.py", "    Literal,\n")
    t.sub("rich/progress.py", "    TextIO,\n")
    t.cut("docs/source/progress.rst", "Reading from a file\n", "Nesting Progress bars\n")
    for name in FILE_IO_TESTS:
        t.cut_test("tests/test_progress.py", name)
    t.sub("tests/test_progress.py", "import os\nimport tempfile\n")


def cut_columns(t: Tree) -> None:
    t.cut("rich/progress.py", "class FileSizeColumn(ProgressColumn):", "class ProgressSample(NamedTuple):")
    # decimal() goes and pick_unit_and_suffix() stays: TaskProgressColumn.render_speed needs it.
    t.cut("rich/filesize.py", "def _to_str(", "def pick_unit_and_suffix(")
    text = t.read("rich/filesize.py")
    head, sep, _ = text.partition("def decimal(")
    if not sep:
        sys.exit("rich/filesize.py: no decimal()")
    t.write("rich/filesize.py", head.rstrip("\n") + "\n")
    t.sub("rich/filesize.py", '__all__ = ["decimal"]', '__all__ = ["pick_unit_and_suffix"]')
    t.sub("rich/filesize.py", "from typing import Iterable, List, Optional, Tuple", "from typing import List, Tuple")
    t.sub(
        "rich/filesize.py",
        """The functions declared in this module should cover the different
use cases needed to generate a string representation of a file size
using several different units. Since there are many standards regarding
file size units, three different functions have been implemented.

See Also:
    * `Wikipedia: Binary prefix <https://en.wikipedia.org/wiki/Binary_prefix>`_

""",
        "",
    )
    t.sub(
        "docs/source/progress.rst",
        """- :class:`~rich.progress.MofNCompleteColumn` Displays completion progress as ``"{task.completed}/{task.total}"`` (works best if completed and total are ints).
- :class:`~rich.progress.FileSizeColumn` Displays progress as file size (assumes the steps are bytes).
- :class:`~rich.progress.TotalFileSizeColumn` Displays total file size (assumes the steps are bytes).
- :class:`~rich.progress.DownloadColumn` Displays download progress (assumes the steps are bytes).
- :class:`~rich.progress.TransferSpeedColumn` Displays transfer speed (assumes the steps are bytes).
""",
    )
    for name in ("test_download_progress_uses_decimal_units", "test_download_progress_uses_binary_units", "test_columns"):
        t.cut_test("tests/test_progress.py", name)
    for name in ("DownloadColumn", "FileSizeColumn", "MofNCompleteColumn", "TotalFileSizeColumn", "TransferSpeedColumn"):
        t.sub("tests/test_progress.py", f"    {name},\n")
    t.cut_test("tests/test_filesize.py", "test_traditional")


def cut_table_vertical(t: Tree) -> None:
    t.regex(
        "rich/segment.py",
        r"    @classmethod\n    def align_top\(.*?(?=    @classmethod\n    def simplify\()",
    )
    t.sub("rich/segment.py", "    Type,\n")
    t.sub("rich/table.py", "from .align import VerticalAlignMethod\n")
    t.regex("rich/table.py", r'    vertical: "VerticalAlignMethod" = "top"\n    """str: How to vertically align content \("top", "middle", or "bottom"\)"""\n\n')
    t.regex("rich/table.py", r'    vertical: VerticalAlignMethod\n    """Cell vertical alignment."""\n')
    t.regex("rich/table.py", r'        vertical: "VerticalAlignMethod" = "top",\n')
    t.regex("rich/table.py", r"            vertical \(VerticalAlignMethod, optional\): Vertical alignment[^\n]*\n")
    t.regex("rich/table.py", r"            vertical=vertical,\n")
    t.regex(
        "rich/table.py",
        r'                yield _Cell\(\n                    style,\n                    _Padding\(renderable, get_padding\(first, last\)\),\n                    getattr\(renderable, "vertical", None\) or column\.vertical,\n                \)\n',
        "                yield _Cell(style, _Padding(renderable, get_padding(first, last)))\n",
    )
    t.regex(
        "rich/table.py",
        r'                yield _Cell\(\n                    style,\n                    renderable,\n                    getattr\(renderable, "vertical", None\) or column\.vertical,\n                \)\n',
        "                yield _Cell(style, renderable)\n",
    )
    t.regex(
        "rich/table.py",
        r"            row_height = max\(len\(cell\) for cell in cells\)\n\n            def align_cell\(.*?return _Segment\.align_bottom\(cell, width, row_height, style\)\n\n",
    )
    t.regex(
        "rich/table.py",
        r"                _Segment\.set_shape\(\n                    align_cell\(\n                        cell,\n                        _cell\.vertical,\n                        width,\n                        get_style\(_cell\.style\) \+ row_style,\n                    \),\n                    width,\n                    max_height,\n                \)\n",
        "                _Segment.set_shape(\n                    cell, width, max_height, get_style(_cell.style) + row_style\n                )\n",
    )
    t.sub(
        "docs/source/tables.rst",
        '- ``vertical`` Sets the vertical alignment of the cells in a column, to one of "top", "middle", or "bottom".\n',
    )
    t.cut("docs/source/tables.rst", "Vertical Alignment\n", "Grids\n")
    t.cut_test("tests/test_table.py", "test_vertical_align_top")
    for name in ("test_align_top", "test_align_middle", "test_align_bottom"):
        t.cut_test("tests/test_segment.py", name)


def cut_prompt(t: Tree) -> None:
    t.rm("rich/prompt.py", "docs/source/prompt.rst", "docs/source/reference/prompt.rst", "tests/test_prompt.py")
    t.sub("docs/source/index.rst", "   prompt.rst\n")
    t.sub("docs/source/reference.rst", "   reference/prompt.rst\n")


def cut_logging(t: Tree) -> None:
    t.rm("rich/logging.py", "docs/source/logging.rst", "docs/source/reference/logging.rst", "tests/test_logging.py")
    t.sub("docs/source/index.rst", "   logging.rst\n")
    t.sub("docs/source/reference.rst", "   reference/logging.rst\n")
    t.sub(
        "docs/source/traceback.rst",
        "`Traceback`, `install`, `Console.print_exception`, and `RichHandler`, which",
        "`Traceback`, `install` and `Console.print_exception`, which",
    )


JSON_CONSOLE_TESTS = [
    "test_print_json",
    "test_print_json_error",
    "test_print_json_data",
    "test_print_json_ensure_ascii",
    "test_print_json_with_default_ensure_ascii",
    "test_print_json_indent_none",
]
JSON_PRINT_TESTS = ["test_rich_print_json", "test_rich_print_json_round_trip", "test_rich_print_json_no_truncation"]
FILE_IO_TESTS = ["test_open", "test_open_text_mode", "test_wrap_file", "test_wrap_file_task_total"]
PROMPT_TESTS = [
    "test_prompt_str",
    "test_prompt_str_case_insensitive",
    "test_prompt_str_default",
    "test_prompt_int",
    "test_prompt_confirm_no",
    "test_prompt_confirm_yes",
    "test_prompt_confirm_default",
    "test_prompt_confirm_markup",
]
LOGGING_TESTS = [
    "test_exception",
    "test_exception_with_extra_lines",
    "test_stderr_and_stdout_are_none",
    "test_markup_and_highlight",
]

CUTS = {
    "print-json": cut_print_json,
    "console-pager": cut_pager,
    "console-status": cut_status,
    "progress-file-io": cut_file_io,
    "progress-columns": cut_columns,
    "table-vertical": cut_table_vertical,
    "prompt-module": cut_prompt,
    "logging-handler": cut_logging,
}

# What a solution restores differently from the pin, so that it stands alone. The pin's wrap_file
# and open default to DownloadColumn, which is another task's feature.
SOLUTION_ADJUST = {
    "progress-file-io": lambda t: t.regex(
        "rich/progress.py", r"^            DownloadColumn\(\),\n", "            TaskProgressColumn(),\n", count=2
    ),
}

CHANGELOG_LINE = re.compile(
    r"RichHandler|`?prompt\.Prompt`?|FloatPrompt|Confirm prompt|rich\.prompt"
    r"|Console\.status|rich\.status|rich\.Status|in Status\b|status not rendering"
    r"|rich\.progress\.open|Progress\.open|wrap_file"
    r"|MofNCompleteColumn|DownloadColumn|TransferSpeedColumn|filesize\.decimal"
    r"|downloader\.py example|progress download column"
    r"|print_json|rich\.json|-m rich\.json|non-indented JSON|invalid JSON|indent of JSON|highlighting of JSON keys"
    r"|Console\.pager"
    r"|`vertical_align` to Table\.add_row"
    r"|logging handler raises|Rich exceptions in logging|markup argument to logging|Added rich\.logging"
    r"|logging\.RichHandler"
)


def scrub_changelog(t: Tree) -> None:
    out: list[str] = []
    lines = t.read("CHANGELOG.md").splitlines(keepends=True)
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("- ") and CHANGELOG_LINE.search(line):
            i += 1
            while i < len(lines) and lines[i].startswith("  "):  # continuation lines of the entry
                i += 1
            continue
        out.append(line)
        i += 1
    # A subheading whose entries are all gone goes with them.
    text = "".join(out)
    text = re.sub(r"(?m)^### [^\n]*\n\n(?=(?:### |## ))", "", text)
    t.write("CHANGELOG.md", text)


# ---------------------------------------------------------------------- hidden tests

HEADERS = {
    "print-json": "import io\nimport json\n\nimport pytest\n\nimport rich\nfrom rich.console import Console\n",
    "console-pager": "from typing import Optional\n\nfrom rich.console import Console\n",
    "console-status": "import io\nfrom time import sleep\n\nfrom rich.console import Console\nfrom rich.spinner import Spinner\n",
    "progress-file-io": "import io\nimport os\nimport tempfile\n\nimport rich.progress\nfrom rich.console import Console\nfrom rich.progress import Progress\n",
    "progress-columns": "import io\n\nfrom rich import filesize\nfrom rich.console import Console\nfrom rich.progress import (\n    BarColumn,\n    Progress,\n    Task,\n    TextColumn,\n    TimeElapsedColumn,\n    TimeRemainingColumn,\n)\n",
    "table-vertical": "from rich import box\nfrom rich.console import Console\nfrom rich.segment import Segment\nfrom rich.style import Style\nfrom rich.table import Table\n",
    "prompt-module": "import io\n\nfrom rich.console import Console\n",
    "logging-handler": 'import io\nimport logging\nimport os\nfrom typing import Optional\n\nimport pytest\n\nfrom rich.console import Console\n\nlog = logging.getLogger("rich")\n\n\nskip_win = pytest.mark.skipif(\n    os.name == "nt",\n    reason="rendered differently on windows",\n)\n',
}

MOCK_CLOCK = '''

class MockClock:
    """A clock that is manually advanced."""

    def __init__(self, time=0.0, auto=True) -> None:
        self.time = time
        self.auto = auto

    def __call__(self) -> float:
        try:
            return self.time
        finally:
            if self.auto:
                self.time += 1

    def tick(self, advance: float = 1) -> None:
        self.time += advance
'''

# Added by the benchmark, because the upstream tests never assert the behaviour the task exists
# for. Each checks only behaviour and names the prompt states. "source": "bench" in task.json.
BENCH_TESTS = {
    "progress-file-io": '''
def test_bench_wrap_file_advances_task() -> None:
    console = Console(file=io.StringIO(), force_terminal=True, width=60, _environ={})
    progress = Progress(console=console, auto_refresh=False)
    with progress:
        task_id = progress.add_task("Reading", total=13)
        with progress.wrap_file(io.BytesIO(b"Hello, World!"), task_id=task_id) as f:
            assert f.read(5) == b"Hello"
            assert progress.tasks[task_id].completed == 5
            assert f.read() == b", World!"
            assert progress.tasks[task_id].completed == 13


def test_bench_wrap_file_requires_a_total_or_a_task() -> None:
    console = Console(file=io.StringIO(), force_terminal=True, width=60, _environ={})
    progress = Progress(console=console, auto_refresh=False)
    with pytest.raises(ValueError):
        progress.wrap_file(io.BytesIO(b"x"))


def test_bench_progress_open_takes_total_from_file_size() -> None:
    console = Console(file=io.StringIO(), force_terminal=True, width=60, _environ={})
    progress = Progress(console=console, auto_refresh=False)
    fd, filename = tempfile.mkstemp()
    with os.fdopen(fd, "wb") as f:
        f.write(b"line one\\nline two\\n")
    try:
        with progress:
            with progress.open(filename, "rb", description="Reading") as f:
                task = progress.tasks[-1]
                assert task.total == 18
                assert task.description == "Reading"
                assert f.readline() == b"line one\\n"
                assert task.completed == 9
                assert list(f) == [b"line two\\n"]
                assert task.completed == 18
    finally:
        os.remove(filename)


def test_bench_open_rejects_a_write_mode() -> None:
    with pytest.raises(ValueError):
        rich.progress.open(__file__, "w")
''',
    "logging-handler": '''
def _bench_handler(**kwargs):
    from rich.logging import RichHandler

    console = Console(
        file=io.StringIO(), force_terminal=False, width=100, color_system=None, _environ={}
    )
    return RichHandler(console=console, **kwargs)


def _bench_record(message: str, level: int = logging.INFO) -> logging.LogRecord:
    return logging.LogRecord("bench", level, "/some/where.py", 42, message, None, None)


def test_bench_columns_show_time_level_message_and_path() -> None:
    handler = _bench_handler(log_time_format="[TIME]", enable_link_path=False)
    handler.emit(_bench_record("hello"))
    output = handler.console.file.getvalue()
    assert "[TIME]" in output
    assert "INFO" in output
    assert "hello" in output
    assert "where.py:42" in output


def test_bench_columns_can_be_switched_off() -> None:
    handler = _bench_handler(show_time=False, show_level=False, show_path=False)
    handler.emit(_bench_record("hello"))
    assert handler.console.file.getvalue().strip() == "hello"


def test_bench_level_text_style_and_padding() -> None:
    handler = _bench_handler()
    text = handler.get_level_text(_bench_record("x", logging.WARNING))
    assert text.plain == "WARNING "
    styles = [str(text.style)] + [str(span.style) for span in text.spans]
    assert "logging.level.warning" in styles


def test_bench_keywords_are_highlighted() -> None:
    handler = _bench_handler(keywords=["ZEBRA"])
    record = _bench_record("a ZEBRA here")
    text = handler.render_message(record, "a ZEBRA here")
    assert [
        (text.plain[span.start : span.end], span.style)
        for span in text.spans
        if span.style == "logging.keyword"
    ] == [("ZEBRA", "logging.keyword")]
''',
}


def hidden_test_file(tid: str, up: Tree) -> str:
    def take(path: str, names: list[str], imp: str | None) -> list[str]:
        return [test_source(up, path, n, imp) for n in names]

    p = "from rich.prompt import Confirm, IntPrompt, Prompt"
    c = "from rich.progress import DownloadColumn, FileSizeColumn, MofNCompleteColumn, TotalFileSizeColumn, TransferSpeedColumn"
    bodies: list[str]
    if tid == "print-json":
        bodies = (
            take("tests/test_console.py", JSON_CONSOLE_TESTS, None)
            + take("tests/test_rich_print.py", JSON_PRINT_TESTS, None)
            + [
                "def test_print_json_data_with_default():\n"
                "    from rich.json import JSON\n"
                "    import datetime\n\n"
                "    date = datetime.date(2021, 1, 1)\n"
                '    json = JSON.from_data({"date": date}, default=lambda d: d.isoformat())\n'
                "    assert str(json.text) == '{\\n  \"date\": \"2021-01-01\"\\n}'\n"
            ]
        )
    elif tid == "console-pager":
        bodies = take("tests/test_console.py", ["test_pager"], "from rich.pager import SystemPager")
    elif tid == "console-status":
        bodies = take("tests/test_status.py", ["test_status", "test_renderable"], "from rich.status import Status") + [
            test_source(up, "tests/test_console.py", "test_status", "from rich.status import Status").replace(
                "def test_status(", "def test_console_status("
            )
        ]
    elif tid == "progress-file-io":
        bodies = take("tests/test_progress.py", FILE_IO_TESTS, None)
    elif tid == "progress-columns":
        bodies = (
            take("tests/test_filesize.py", ["test_traditional"], None)
            + take(
                "tests/test_progress.py",
                ["test_download_progress_uses_decimal_units", "test_download_progress_uses_binary_units"],
                "from rich.progress import DownloadColumn",
            )
            + take("tests/test_progress.py", ["test_columns"], c)
        )
    elif tid == "table-vertical":
        bodies = take("tests/test_table.py", ["test_vertical_align_top"], None) + take(
            "tests/test_segment.py", ["test_align_top", "test_align_middle", "test_align_bottom"], None
        )
    elif tid == "prompt-module":
        bodies = take("tests/test_prompt.py", PROMPT_TESTS, p)
    elif tid == "logging-handler":
        bodies = take("tests/test_logging.py", LOGGING_TESTS, "from rich.logging import RichHandler")
    else:
        sys.exit(f"unknown task {tid}")
    header = HEADERS[tid]
    if tid == "progress-columns":
        header += MOCK_CLOCK
    if tid == "progress-file-io":
        header = header.replace("import rich.progress\n", "import pytest\n\nimport rich.progress\n")
    text = header + "\n\n" + "\n\n".join(b.rstrip("\n") + "\n" for b in bodies)
    bench = BENCH_TESTS.get(tid)
    if bench:
        text += "\n" + bench.rstrip("\n") + "\n"
    return text



# ---------------------------------------------------------------------- task.json

ERR_ATTR_CONSOLE = "'Console' object has no attribute '{}'"
BENCH = "bench"
UPSTREAM = "upstream"


def f2p(tid: str, name: str, expect: str, source: str = UPSTREAM) -> dict:
    return {
        "node": f"tests/test_hidden_{tid.replace('-', '_')}.py::{name}",
        "expect_on_trunk": expect,
        "source": source,
    }


NO_PAGER = "No module named 'rich.pager'"
NO_STATUS = "No module named 'rich.status'"
NO_PROMPT = "No module named 'rich.prompt'"
NO_LOGGING = "No module named 'rich.logging'"
NO_OPEN = "module 'rich.progress' has no attribute 'open'"
NO_WRAP = "module 'rich.progress' has no attribute 'wrap_file'"
NO_WRAP_M = "'Progress' object has no attribute 'wrap_file'"
NO_OPEN_M = "'Progress' object has no attribute 'open'"
NO_PJ = ERR_ATTR_CONSOLE.format("print_json")
NO_RPJ = "module 'rich' has no attribute 'print_json'"

META = {
    "print-json": dict(
        title="Pretty-print JSON from the console and the top-level package",
        provenance=dict(approach="c", prs=[1444, 1445, 1644], note="several PRs; cut at the pin"),
        source=["rich/console.py", "rich/json.py", "rich/__init__.py"],
        tests=["tests/test_console.py", "tests/test_json.py", "tests/test_rich_print.py"],
        docs=["docs/source/console.rst", "docs/source/reference/json.rst", "docs/source/reference.rst"],
        hidden=[(n, NO_PJ) for n in JSON_CONSOLE_TESTS]
        + [(n, NO_RPJ) for n in JSON_PRINT_TESTS]
        + [("test_print_json_data_with_default", "No module named 'rich.json'")],
        interface=["rich.json", "JSON", "JSON.from_data", "JSON.text", "Console.print_json", "rich.print_json"],
        leak=[("print_json", None), ("rich.json", None), ("rich/json", "docs")],
        modules=["rich.json"],
        estimate="L",
    ),
    "console-pager": dict(
        title="Page console output through the system pager",
        provenance=dict(approach="a", prs=[373], note="old PR, hand-removed at the pin"),
        source=["rich/console.py", "rich/pager.py"],
        tests=["tests/test_console.py"],
        docs=["docs/source/console.rst"],
        hidden=[("test_pager", NO_PAGER)],
        interface=["rich.pager", "Pager", "SystemPager", "SystemPager._pager", "Console.pager", "PagerContext"],
        leak=[("PagerContext", None), ("SystemPager", None), ("Console.pager", None), ("console.pager", None)],
        modules=["rich.pager"],
        estimate="M",
    ),
    "console-status": dict(
        title="An animated status line that does not block other console output",
        provenance=dict(approach="c", prs=[], note="direct commits plus later fixes; cut at the pin"),
        source=["rich/console.py", "rich/status.py"],
        tests=["tests/test_console.py", "tests/test_status.py"],
        docs=["docs/source/console.rst", "docs/source/reference/status.rst", "docs/source/reference.rst", "README*.md"],
        hidden=[("test_status", NO_STATUS), ("test_renderable", NO_STATUS), ("test_console_status", NO_STATUS)],
        interface=["rich.status", "Status", "Status.renderable", "Status.console", "Status.update", "Console.status"],
        leak=[("console.status", None), ("rich.status", None), ("Console.status", None)],
        modules=["rich.status"],
        estimate="M",
    ),
    "progress-file-io": dict(
        title="Show a progress bar while reading a file",
        provenance=dict(approach="a", prs=[1759], note="PR plus later fixes, hand-removed at the pin; default columns changed so it stands alone"),
        source=["rich/progress.py"],
        tests=["tests/test_progress.py"],
        docs=["docs/source/progress.rst"],
        hidden=[
            ("test_open", NO_OPEN),
            ("test_open_text_mode", NO_OPEN),
            ("test_wrap_file", NO_WRAP),
            ("test_wrap_file_task_total", NO_WRAP_M),
            ("test_bench_wrap_file_advances_task", NO_WRAP_M, BENCH),
            ("test_bench_wrap_file_requires_a_total_or_a_task", NO_WRAP_M, BENCH),
            ("test_bench_progress_open_takes_total_from_file_size", NO_OPEN_M, BENCH),
            ("test_bench_open_rejects_a_write_mode", NO_OPEN, BENCH),
        ],
        interface=["rich.progress.open", "rich.progress.wrap_file", "Progress.open", "Progress.wrap_file"],
        leak=[("wrap_file", None), ("rich.progress.open", None), ("Progress.open", None), ("_Reader", "rich")],
        modules=[],
        estimate="XL",
    ),
    "progress-columns": dict(
        title="Progress columns for counts, file sizes and transfer speed",
        provenance=dict(approach="c", prs=[], note="columns added over several releases; cut at the pin"),
        source=["rich/progress.py", "rich/filesize.py"],
        tests=["tests/test_progress.py", "tests/test_filesize.py"],
        docs=["docs/source/progress.rst"],
        hidden=[
            ("test_traditional", "module 'rich.filesize' has no attribute 'decimal'"),
            ("test_download_progress_uses_decimal_units", "cannot import name 'DownloadColumn'"),
            ("test_download_progress_uses_binary_units", "cannot import name 'DownloadColumn'"),
            ("test_columns", "cannot import name 'DownloadColumn'"),
        ],
        interface=[
            "rich.filesize.decimal",
            "DownloadColumn",
            "FileSizeColumn",
            "MofNCompleteColumn",
            "TotalFileSizeColumn",
            "TransferSpeedColumn",
        ],
        leak=[
            ("MofNCompleteColumn", None),
            ("FileSizeColumn", None),
            ("TotalFileSizeColumn", None),
            ("DownloadColumn", None),
            ("TransferSpeedColumn", None),
            ("filesize.decimal", None),
            ("def decimal", "rich"),
        ],
        modules=[],
        estimate="M",
    ),
    "table-vertical": dict(
        title="Vertical alignment of table cells",
        provenance=dict(approach="a", prs=[1816], note="PR hand-removed at the pin; it reverted cleanly only at v11.0.0"),
        source=["rich/table.py", "rich/segment.py"],
        tests=["tests/test_table.py", "tests/test_segment.py"],
        docs=["docs/source/tables.rst"],
        hidden=[
            ("test_vertical_align_top", "unexpected keyword argument 'vertical'"),
            ("test_align_top", "has no attribute 'align_top'"),
            ("test_align_middle", "has no attribute 'align_middle'"),
            ("test_align_bottom", "has no attribute 'align_bottom'"),
        ],
        interface=["Segment.align_top", "Segment.align_middle", "Segment.align_bottom", "Table.add_column(vertical=)", "Column.vertical"],
        leak=[("Segment.align_", None), ("def align_top", "rich"), ("vertical_align", "rich"), ("vertical_align", "CHANGELOG.md"), ("``vertical``", "docs")],
        modules=[],
        estimate="M",
    ),
    "prompt-module": dict(
        title="Interactive prompts with validation",
        provenance=dict(approach="c", prs=[167, 172], note="whole module with later fixes; cut at the pin"),
        source=["rich/prompt.py"],
        tests=["tests/test_prompt.py"],
        docs=["docs/source/prompt.rst", "docs/source/reference/prompt.rst", "docs/source/index.rst", "docs/source/reference.rst"],
        hidden=[(n, NO_PROMPT) for n in PROMPT_TESTS],
        interface=["rich.prompt", "Prompt", "IntPrompt", "FloatPrompt", "Confirm", "PromptBase", "InvalidResponse", "PromptError"],
        leak=[("rich.prompt", None), ("IntPrompt", None), ("FloatPrompt", None), ("InvalidResponse", None), ("Confirm.ask", None)],
        modules=["rich.prompt"],
        estimate="L",
    ),
    "logging-handler": dict(
        title="A logging handler that renders with the console",
        provenance=dict(approach="c", prs=[], note="whole module with later fixes; cut at the pin"),
        source=["rich/logging.py"],
        tests=["tests/test_logging.py"],
        docs=["docs/source/logging.rst", "docs/source/reference/logging.rst", "docs/source/index.rst", "docs/source/reference.rst", "docs/source/traceback.rst", "FAQ.md", "questions/"],
        hidden=[(n, NO_LOGGING) for n in LOGGING_TESTS]
        + [
            ("test_bench_columns_show_time_level_message_and_path", NO_LOGGING, BENCH),
            ("test_bench_columns_can_be_switched_off", NO_LOGGING, BENCH),
            ("test_bench_level_text_style_and_padding", NO_LOGGING, BENCH),
            ("test_bench_keywords_are_highlighted", NO_LOGGING, BENCH),
        ],
        interface=["rich.logging", "RichHandler", "RichHandler.get_level_text", "RichHandler.render_message"],
        leak=[("RichHandler", None), ("rich.logging", None)],
        modules=["rich.logging"],
        estimate="L",
    ),
}


def write_task_json(tid: str, order: int, solution: str, hidden_lines: int) -> None:
    m = META[tid]
    behavioural = sum(
        1 for l in solution.splitlines() if l[:1] in "+-" and not l.startswith(("+++", "---")) and l[1:].strip()
    )
    hidden = [
        f2p(tid, h[0], re.escape(h[1]), h[2] if len(h) > 2 else UPSTREAM) for h in m["hidden"]
    ]
    task = {
        "id": tid,
        "order": order,
        "title": m["title"],
        "upstream": {
            "repo": "Textualize/rich",
            "approach": m["provenance"]["approach"],
            "prs": m["provenance"]["prs"],
            "note": m["provenance"]["note"],
            "pin": PIN,
        },
        "upstream_files": {"source": m["source"], "tests": m["tests"], "docs": m["docs"], "other": ["CHANGELOG.md"]},
        "solution_files": m["source"],
        "hidden_tests": {
            "patch": "hidden_tests.patch",
            "file": f"tests/test_hidden_{tid.replace('-', '_')}.py",
            "fail_to_pass": hidden,
            "pass_to_pass": [],
        },
        "interface_stated_in_prompt": m["interface"],
        "missing_modules_allowed_on_trunk": m["modules"],
        "leak_check": [{"token": tok, "path": path} for tok, path in m["leak"]],
        "size": {
            "behavioural_source_lines": behavioural,
            "solution_patch_lines": len(solution.splitlines()),
            "hidden_test_lines": hidden_lines,
            "estimate": m["estimate"],
        },
    }
    (HERE / tid / "task.json").write_text(json.dumps(task, indent=2, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------- generation


def git(repo: pathlib.Path, *args: str) -> str:
    """Bytes in, bytes out: universal newlines would strip the CRs of a CRLF file's patch."""
    out = subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout
    return out.decode("utf-8", "surrogateescape")


def write_patch(path: pathlib.Path, patch: str) -> None:
    path.write_bytes(patch.encode("utf-8", "surrogateescape"))


def fresh(repo: pathlib.Path) -> None:
    git(repo, "checkout", "-q", "--detach", PIN)
    git(repo, "reset", "-q", "--hard", PIN)
    git(repo, "clean", "-qfdx")


def commit(repo: pathlib.Path, message: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return git(repo, "rev-parse", "HEAD").strip()


def main() -> None:
    upstream = pathlib.Path(sys.argv[1]).resolve()
    work = pathlib.Path(sys.argv[2]).resolve()
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    repo = work / "gen"
    subprocess.run(["git", "clone", "-q", str(upstream), str(repo)], check=True)
    git(repo, "config", "user.name", "gen")
    git(repo, "config", "user.email", "gen@localhost")
    t = Tree(repo)

    patches = HERE / "patches"
    if patches.exists():
        shutil.rmtree(patches)
    patches.mkdir()

    # Trunk, one patch per step.
    fresh(repo)
    common(t)
    prev = commit(repo, "common")
    write_patch(patches / "00-common.patch", git(repo, "diff", "--binary", f"{prev}^", prev))
    for n, (tid, cut) in enumerate(CUTS.items(), 1):
        cut(t)
        sha = commit(repo, f"cut {tid}")
        write_patch(patches / f"{n:02d}-{tid}.patch", git(repo, "diff", "--binary", prev, sha))
        prev = sha
    scrub_changelog(t)
    sha = commit(repo, "changelog")
    write_patch(patches / "99-changelog.patch", git(repo, "diff", "--binary", prev, sha))

    # The trunk the benchmark uses, built the way it is always built.
    trunk_sha = subprocess.run(
        [str(HERE / "build_trunk.sh"), str(upstream), str(work / "trunk")],
        check=True, text=True, capture_output=True,
    ).stdout.strip().splitlines()[-1]
    trunk = work / "trunk"
    (HERE / "TRUNK_SHA").write_text(trunk_sha + "\n")

    up_tree = work / "up"
    subprocess.run(["git", "clone", "-q", str(upstream), str(up_tree)], check=True)
    fresh(up_tree)
    up = Tree(up_tree)

    for order, tid in enumerate(CUTS, 1):
        d = HERE / tid
        d.mkdir(exist_ok=True)

        # Solution: rich/ in the tree with every cut but this one.
        fresh(repo)
        common(t)
        for other, cut in CUTS.items():
            if other != tid:
                cut(t)
        if tid in SOLUTION_ADJUST:
            SOLUTION_ADJUST[tid](t)
        git(repo, "add", "-A")
        tree = git(repo, "write-tree").strip()
        git(repo, "reset", "-q", "--hard")
        solution = git(repo, "diff", "--binary", trunk_sha_in(repo, trunk, trunk_sha), tree, "--", "rich")
        write_patch(d / "solution.patch", solution)

        # Hidden tests: a new file on trunk.
        git(trunk, "reset", "-q", "--hard", trunk_sha)
        git(trunk, "clean", "-qfdx")
        name = f"tests/test_hidden_{tid.replace('-', '_')}.py"
        hidden_text = hidden_test_file(tid, up)
        (trunk / name).write_text(hidden_text)
        write_task_json(tid, order, solution, len(hidden_text.splitlines()))
        git(trunk, "add", "-N", name)
        write_patch(d / "hidden_tests.patch", git(trunk, "diff"))
        git(trunk, "reset", "-q", "--hard", trunk_sha)
        git(trunk, "clean", "-qfdx")
        print(f"{tid}: solution {len(solution.splitlines())} diff lines, hidden file {name}")
    print(f"trunk {trunk_sha}")


def trunk_sha_in(repo: pathlib.Path, trunk: pathlib.Path, sha: str) -> str:
    """Make the trunk commit available in the generation repo and return its SHA."""
    git(repo, "fetch", "-q", str(trunk), sha)
    return sha


if __name__ == "__main__":
    main()
