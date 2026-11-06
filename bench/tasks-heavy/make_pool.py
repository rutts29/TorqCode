#!/usr/bin/env python3
"""Generate pool.json: the candidates considered for the heavy workload, measured at the pin.

Selected candidates take their sizes from the task directories. The others are estimates of what a
removal would take, measured on the pin's source (never built): the lines of the named functions
and classes (ast), plus every other line naming the feature in the same files (grep), and test
lines are the top-level test functions whose text matches the feature's regex.

A candidate that names upstream PRs also gets their raw sizes from history-scan.tsv (what the PR
changed when it merged), which is often larger than what is left of it at the pin.

usage: make_pool.py <pin-checkout>
"""
from __future__ import annotations

import ast
import importlib.util
import itertools
import json
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
PIN = "9d8f9a372cc5916fd4781fec207ced7ddac2f08f"

spec = importlib.util.spec_from_file_location("amdahl", HERE.parent / "tasks" / "amdahl.py")
amdahl = importlib.util.module_from_spec(spec)
sys.modules["amdahl"] = amdahl
spec.loader.exec_module(amdahl)

# id: approach, PRs, files, symbols to measure, regex for other lines and for tests, verdict.
# Approach: a = old PR removed by hand at the pin; b = older pin with a clean revert;
# c = a feature that came from several PRs or from direct commits, cut at the pin.
OTHERS = [
    dict(id="window-title", approach="a", prs=[2200], src=["rich/console.py", "rich/control.py", "rich/segment.py", "rich/_windows_renderer.py"],
         symbols={"rich/console.py": ["Console.set_window_title"], "rich/control.py": ["Control.title"]},
         token=r"set_window_title|SET_WINDOW_TITLE|Control\.title|\.title\(",
         clean="clean: name-does-not-exist cut", status="alternate",
         why="At the bottom of the band, and it adds a segment.py lease conflict with table-vertical that the overlap design does not want."),
    dict(id="pretty-max-depth", approach="a", prs=[1805], src=["rich/pretty.py", "rich/scope.py", "rich/traceback.py"],
         symbols={}, token=r"max_depth",
         clean="clean for the parameter; hand-removal threads through 3 files", status="alternate",
         why="Strong multi-file task. Left out because editing traceback.py adds an import edge to logging-handler, one of the two independent tasks."),
    dict(id="pretty-attrs", approach="a", prs=[1217], src=["rich/pretty.py"],
         symbols={"rich/pretty.py": ["_is_attr_object", "_get_attr_fields"]}, token=r"_attr_module|_has_attrs|_is_attr_object|attr_fields|iter_attrs|fake_attributes|\battr\b",
         clean="clean; one test (max_depth + attrs) needs max_depth too", status="alternate",
         why="Single file, modest size. Pair candidate for pretty-max-depth."),
    dict(id="pretty-namedtuple", approach="a", prs=[2031], src=["rich/pretty.py"],
         symbols={"rich/pretty.py": ["_is_namedtuple", "_has_default_namedtuple_repr"]}, token=r"namedtuple",
         clean="clean", status="alternate", why="Single file, modest size."),
    dict(id="traceback-suppress", approach="a", prs=[1519], src=["rich/traceback.py", "rich/console.py", "rich/logging.py"],
         symbols={}, token=r"suppress|max_frames",
         clean="clean", status="excluded",
         why="Touches console.py and logging.py: a 4th hub task, and logging-handler's upstream code would not stand alone without it."),
    dict(id="traceback-fine-grained", approach="a", prs=[3486], src=["rich/traceback.py", "rich/syntax.py", "rich/default_styles.py"],
         symbols={"rich/syntax.py": ["Syntax.stylize_range", "Syntax._apply_stylized_ranges", "_get_code_index_for_syntax_position", "_SyntaxHighlightRange"]},
         token=r"last_instruction|co_positions|error_range|stylize_range|_stylized_ranges|SyntaxPosition",
         clean="clean; reverts textually at v13.9.4", status="alternate",
         why="Good size and three files. Left out only because the eight slots went to a cleaner overlap structure."),
    dict(id="progress-track", approach="c", prs=[], src=["rich/progress.py"],
         symbols={"rich/progress.py": ["_TrackThread", "track", "Progress.track"]}, token=r"_TrackThread", test_token=r"\btrack\(|_TrackThread",
         clean="clean", status="alternate", why="Third progress.py candidate, if the hub moves to progress.py."),
    dict(id="progress-pulse", approach="c", prs=[2166], src=["rich/progress.py", "rich/progress_bar.py"],
         symbols={"rich/progress_bar.py": ["ProgressBar._get_pulse_segments", "ProgressBar._render_pulse"]}, token=r"pulse",
         clean="NOT clean: total=None must render something, so trunk would need invented behaviour", status="excluded",
         why="Absence is not 'the name does not exist': the cut defines new trunk rendering, and hidden tests compare an exact colour gradient."),
    dict(id="iso8601-highlighter", approach="b", prs=[2301], src=["rich/highlighter.py", "rich/default_styles.py"],
         symbols={"rich/highlighter.py": ["ISO8601Highlighter"]}, token=r"iso8601|ISO8601", test_files=[],
         clean="clean; reverts textually at v12.5.1 and v12.6.0", status="alternate",
         why="Small source (mostly one regex), large tests. An agent writes it in few turns."),
    dict(id="markdown-tables", approach="a", prs=[2977], src=["rich/markdown.py"],
         symbols={"rich/markdown.py": ["TableElement", "TableHeaderElement", "TableBodyElement", "TableRowElement", "TableDataElement"]}, token=r"TableElement|TableHeaderElement|TableBodyElement|TableRowElement|TableDataElement", test_token=r"test_markdown_table|table",
         clean="clean at the pin; later style PRs (#3942, #4079) are entangled", status="alternate",
         why="markdown.py imports table.py and syntax.py, so it cannot be an independent task, and it adds nothing the set lacks."),
    dict(id="text-expand-tabs", approach="a", prs=[3061], src=["rich/text.py"],
         symbols={"rich/text.py": ["Text.expand_tabs"]}, token=r"expand_tabs",
         clean="NOT clean: wrapping and rendering call it on every print path", status="excluded",
         why="Removing it changes how tabs render for every other feature."),
    dict(id="syntax-stylize-range", approach="a", prs=[2341], src=["rich/syntax.py"],
         symbols={"rich/syntax.py": ["Syntax.stylize_range", "Syntax._apply_stylized_ranges", "_get_code_index_for_syntax_position"]}, token=r"stylize_range|_stylized_ranges",
         clean="NOT clean alone: traceback.py calls it (traceback-fine-grained)", status="excluded",
         why="Only removable together with traceback-fine-grained."),
    dict(id="layout-module", approach="c", prs=[1275], src=["rich/layout.py"],
         symbols={"rich/layout.py": ["Layout", "Splitter", "RowSplitter", "ColumnSplitter", "LayoutRender", "_Placeholder", "NoSplitter", "LayoutError"]}, token=r"from rich\.layout|rich\.layout", test_files=["tests/test_layout.py"],
         clean="clean", status="alternate",
         why="Near the top of the band, but it imports pretty, tree and segment, so it is not independent, and its render tests depend on layout arithmetic that is hard to state exactly."),
    dict(id="tree-module", approach="c", prs=[873], src=["rich/tree.py", "rich/layout.py"],
         symbols={"rich/tree.py": ["Tree"]}, token=r"from rich\.tree|rich\.tree", test_files=["tests/test_tree.py"],
         clean="Layout.tree must be cut with it", status="alternate",
         why="Good size, but tests compare exact guide characters and styles at length."),
    dict(id="nested-live", approach="a", prs=[3768], src=["rich/console.py", "rich/live.py"],
         symbols={}, token=r"_live_stack|_nested",
         clean="NOT clean: the trunk would need LiveError behaviour back, and #3783 builds on it", status="excluded",
         why="Excluded from the first workload for the same reason; hand-removal does not fix that it needs invented behaviour."),
    dict(id="export-svg", approach="a", prs=[2101, 2170], src=["rich/console.py", "rich/terminal_theme.py", "rich/_export_format.py"],
         symbols={"rich/console.py": ["Console.export_svg", "Console.save_svg"]}, token=r"export_svg|save_svg|CONSOLE_SVG_FORMAT",
         clean="clean", status="excluded",
         why="Hidden test compares a 400-line SVG byte for byte. No prompt can state that fairly without pasting the output."),
    dict(id="ansi-decoder", approach="a", prs=[431], src=["rich/ansi.py", "rich/text.py", "rich/file_proxy.py"],
         symbols={"rich/ansi.py": ["AnsiDecoder"]}, token=r"AnsiDecoder|from_ansi",
         clean="NOT clean: file_proxy.py decodes through it on every redirected write", status="excluded",
         why="Cutting it breaks stdout redirection in Live and Progress."),
]


def symbol_lines(repo: pathlib.Path, path: str, name: str) -> int:
    tree = ast.parse((repo / path).read_text())
    parts = name.split(".")
    body = tree.body
    node = None
    for part in parts:
        node = next(
            (n for n in body if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name == part), None
        )
        if node is None:
            sys.exit(f"{path}: no symbol {name}")
        body = node.body
    return node.end_lineno - min([node.lineno] + [d.lineno for d in node.decorator_list]) + 1


def test_lines(repo: pathlib.Path, token: str) -> int:
    total = 0
    pattern = re.compile(token)
    for path in sorted((repo / "tests").glob("test_*.py")):
        source = path.read_text()
        lines = source.splitlines()
        for node in ast.parse(source).body:
            if isinstance(node, ast.FunctionDef):
                text = "\n".join(lines[node.lineno - 1 : node.end_lineno])
                if pattern.search(text):
                    total += node.end_lineno - node.lineno + 1
    return total


def pr_sizes() -> dict[int, dict]:
    sizes: dict[int, dict] = {}
    for line in (HERE / "history-scan.tsv").read_text().splitlines():
        cols = line.split("\t")
        match = re.search(r"#(\d+)", cols[9])
        if match:
            sizes[int(match.group(1))] = {
                "merged": cols[0],
                "source_lines": int(cols[2]),
                "source_files": int(cols[5]),
                "test_lines_added": int(cols[6]),
            }
    return sizes


def measure(repo: pathlib.Path, c: dict) -> dict:
    covered = 0
    for path, names in c["symbols"].items():
        covered += sum(symbol_lines(repo, path, n) for n in names)
    pattern = re.compile(c["token"])
    other = sum(
        1 for path in c["src"] for line in (repo / path).read_text().splitlines() if pattern.search(line)
    )
    tests = test_lines(repo, c.get("test_token", c["token"]))
    for path in c.get("test_files", []):
        tests += len((repo / path).read_text().splitlines())
    return {"source_lines_estimate": covered + other, "source_files": len(c["src"]), "test_lines_estimate": tests}


def main() -> None:
    repo = pathlib.Path(sys.argv[1]).resolve()
    candidates = []
    for tj in sorted(HERE.glob("*/task.json")):
        t = json.loads(tj.read_text())
        candidates.append(
            dict(
                id=t["id"],
                approach=t["upstream"]["approach"],
                prs=t["upstream"]["prs"],
                src=t["upstream_files"]["source"],
                tests=t["upstream_files"]["tests"],
                lines=t["size"]["behavioural_source_lines"],
                source_lines=t["size"]["behavioural_source_lines"],
                source_files=len(t["upstream_files"]["source"]),
                test_lines=t["size"]["hidden_test_lines"],
                size_basis="measured: solution.patch and the hidden test file",
                clean="clean; verified by validate.sh",
                status="selected",
                why=t["upstream"]["note"],
            )
        )
    for c in OTHERS:
        m = measure(repo, c)
        candidates.append(
            dict(
                id=c["id"],
                approach=c["approach"],
                prs=c["prs"],
                src=c["src"],
                tests=[],
                lines=m["source_lines_estimate"],
                source_lines=m["source_lines_estimate"],
                source_files=m["source_files"],
                test_lines=m["test_lines_estimate"],
                size_basis="estimate: ast lines of the named symbols plus grep lines naming the feature; never cut",
                clean=c["clean"],
                status=c["status"],
                why=c["why"],
            )
        )

    prs = pr_sizes()
    for c in candidates:
        found = {str(n): prs[n] for n in c["prs"] if n in prs}
        if found:
            c["upstream_pr_sizes"] = found

    # overlap, on the pin's tree, where every candidate's files exist
    def existing(c: dict) -> list[str]:
        return [f for f in c["src"] if (repo / f).exists()]

    for a, b in itertools.permutations(candidates, 2):
        shared = sorted(set(a["src"]) & set(b["src"]))
        if shared:
            a.setdefault("overlap_files", {})[b["id"]] = shared
        imports = amdahl.import_adjacency(repo, {"src": existing(a)}, {"src": existing(b)})
        if imports:
            a.setdefault("overlap_imports", {})[b["id"]] = imports

    (HERE / "pool.json").write_text(
        json.dumps(
            {
                "_comment": "Candidates for the heavy workload, generated by make_pool.py. 'approach': a = old PR hand-removed at the pin, b = older pin with a clean revert, c = feature from several PRs or direct commits cut at the pin. Selected sizes are measured; the others are estimates, see size_basis. Approach (b) as a method is ruled out by revert-scan.txt: no release tag has more than 3 band-sized PRs that revert textually.",
                "pin": PIN,
                "candidates": candidates,
            },
            indent=2,
        )
        + "\n"
    )
    for c in candidates:
        print(
            f"{c['id']:<24} {c['approach']} {c['status']:<9} src={c['source_lines']:>4} files={c['source_files']} tests={c['test_lines']:>4}"
        )


if __name__ == "__main__":
    main()
