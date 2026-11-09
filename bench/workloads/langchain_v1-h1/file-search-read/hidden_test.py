"""Hidden tests for FilesystemFileSearchMiddleware's read_file tool."""

import os

from langchain.agents.middleware import FilesystemFileSearchMiddleware


def tool_of(mw):
    names = [t.name for t in mw.tools]
    assert names == ["glob_search", "grep_search", "read_file"]
    assert mw.read_file is mw.tools[2]
    return mw.read_file


def numbered(start: int, texts: list[str]) -> str:
    return "\n".join(f"{n:>6}\t{t}" for n, t in enumerate(texts, start))


def test_reads_whole_small_file_with_line_numbers(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("import os\n\nprint('hi')\n")
    read = tool_of(FilesystemFileSearchMiddleware(root_path=str(tmp_path)))
    expected = numbered(1, ["import os", "", "print('hi')"])
    assert read.invoke({"path": "/src/app.py"}) == expected
    assert read.invoke({"path": "src/app.py"}) == expected


def test_window_and_continuation_line(tmp_path):
    texts = [f"line {i}" for i in range(1, 321)]
    (tmp_path / "long.txt").write_text("\n".join(texts) + "\n")
    read = tool_of(FilesystemFileSearchMiddleware(root_path=str(tmp_path)))

    first = read.invoke({"path": "/long.txt"})
    assert first == numbered(1, texts[:200]) + "\n... 120 more lines (use offset=201)"

    middle = read.invoke({"path": "/long.txt", "offset": 101, "limit": 10})
    assert middle == numbered(101, texts[100:110]) + "\n... 210 more lines (use offset=111)"

    tail = read.invoke({"path": "/long.txt", "offset": 301, "limit": 50})
    assert tail == numbered(301, texts[300:])
    assert "more lines" not in tail

    big_number = read.invoke({"path": "/long.txt", "offset": 320, "limit": 1})
    assert big_number == "   320\tline 320"


def test_long_lines_are_cut(tmp_path):
    (tmp_path / "wide.txt").write_text("a" * 2000 + "\n" + "b" * 2001 + "\nshort\n")
    read = tool_of(FilesystemFileSearchMiddleware(root_path=str(tmp_path)))
    out = read.invoke({"path": "/wide.txt"}).split("\n")
    assert out[0] == "     1\t" + "a" * 2000
    assert out[1] == "     2\t" + "b" * 2000 + " ... [line truncated]"
    assert out[2] == "     3\tshort"
    assert len(out) == 3


def test_range_and_end_errors(tmp_path):
    (tmp_path / "a.txt").write_text("x\ny\n")
    (tmp_path / "empty.txt").write_text("")
    read = tool_of(FilesystemFileSearchMiddleware(root_path=str(tmp_path)))
    assert read.invoke({"path": "/a.txt", "offset": 2}) == "     2\ty"
    msg = "Invalid range: offset and limit must be at least 1"
    assert read.invoke({"path": "/a.txt", "offset": 0}) == msg
    assert read.invoke({"path": "/a.txt", "limit": 0}) == msg
    assert read.invoke({"path": "/a.txt", "offset": 3}) == "Offset 3 is past the end of /a.txt (2 lines)"
    assert read.invoke({"path": "/empty.txt"}) == ""


def test_paths_that_are_not_readable_files(tmp_path):
    root = tmp_path / "root"
    (root / "dir").mkdir(parents=True)
    (root / "ok.txt").write_text("fine\n")
    outside = tmp_path / "secret.txt"
    outside.write_text("secret\n")
    os.symlink(outside, root / "link.txt")
    read = tool_of(FilesystemFileSearchMiddleware(root_path=str(root)))
    assert read.invoke({"path": "/ok.txt"}) == "     1\tfine"
    for path in ["/missing.txt", "/../secret.txt", "~/x", "/link.txt", "/dir/../ok.txt"]:
        assert read.invoke({"path": path}) == f"File not found: {path}"
    assert read.invoke({"path": "/dir"}) == "Is a directory: /dir"
    assert read.invoke({"path": "dir"}) == "Is a directory: dir"


def test_large_and_binary_files(tmp_path):
    (tmp_path / "blob.bin").write_bytes(b"\xff\xfe\x00\x81binary")
    (tmp_path / "huge.txt").write_text("a" * (1024 * 1024 + 10))
    (tmp_path / "small.txt").write_text("small\n")
    read = tool_of(FilesystemFileSearchMiddleware(root_path=str(tmp_path), max_file_size_mb=1))
    assert read.invoke({"path": "/blob.bin"}) == "Cannot read binary file: /blob.bin"
    assert read.invoke({"path": "/huge.txt"}) == "File too large: /huge.txt"
    assert read.invoke({"path": "/small.txt"}) == "     1\tsmall"


def test_agent_can_call_read_file(tmp_path):
    from langchain_core.messages import HumanMessage, ToolMessage

    from langchain.agents import create_agent
    from tests.unit_tests.agents.model import FakeToolCallingModel

    (tmp_path / "notes.md").write_text("alpha\nbeta\n")
    mw = FilesystemFileSearchMiddleware(root_path=str(tmp_path))
    model = FakeToolCallingModel(
        tool_calls=[
            [{"name": "read_file", "args": {"path": "/notes.md", "limit": 1}, "id": "r1"}],
            [],
        ]
    )
    agent = create_agent(model, [], middleware=[mw])
    result = agent.invoke({"messages": [HumanMessage("read notes")]})
    tool_messages = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert len(tool_messages) == 1
    assert tool_messages[0].content == "     1\talpha\n... 1 more lines (use offset=2)"
