"""Hidden tests for the sandboxed file tools, written from the task's prompt."""

import os
import time

import pytest

import dspy


def module():
    from dspy.utils import file_tools

    return file_tools


def tools(root, **kwargs):
    return {tool.name: tool for tool in module().make_file_tools(root, **kwargs)}


def errors():
    return module().FileToolError


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "workspace"
    (root / "pkg" / "deep").mkdir(parents=True)
    (root / "README.md").write_text("# Title\nhello world\n")
    (root / "pkg" / "a.py").write_text("import os\nvalue = 1\nprint(value)\n")
    (root / "pkg" / "deep" / "b.py").write_text("value = 2\n")
    (root / "pkg" / "blob.bin").write_bytes(b"\xff\xfe value \x00")
    (tmp_path / "secret.txt").write_text("top secret\n")
    return root


def test_only_the_tools_that_were_asked_for_are_returned(workspace):
    assert set(tools(workspace)) == {"glob_search", "grep_search", "read_file"}
    assert set(tools(workspace, allow_write=True)) == {"glob_search", "grep_search", "read_file", "write_to_file"}
    assert "run_command" in tools(workspace, commands=["ls"])
    for tool in tools(workspace, allow_write=True, commands=["ls"]).values():
        assert isinstance(tool, dspy.Tool)
        assert tool.desc
        assert tool.args
    assert module().make_file_tools is dspy.utils.make_file_tools


def test_root_must_be_an_existing_directory(workspace):
    with pytest.raises(errors()):
        tools(workspace / "missing")
    with pytest.raises(errors()):
        tools(workspace / "README.md")
    assert issubclass(errors(), ValueError)


def test_glob_finds_files_newest_first(workspace):
    glob_search = tools(workspace)["glob_search"]
    now = time.time()
    os.utime(workspace / "pkg" / "a.py", (now - 100, now - 100))
    os.utime(workspace / "pkg" / "deep" / "b.py", (now - 10, now - 10))
    assert glob_search(pattern="**/*.py") == ["pkg/deep/b.py", "pkg/a.py"]
    assert glob_search(pattern="*.py", path="pkg") == ["pkg/a.py"]
    assert "pkg" not in glob_search(pattern="*")


def test_glob_breaks_ties_by_path(workspace):
    glob_search = tools(workspace)["glob_search"]
    stamp = time.time() - 50
    os.utime(workspace / "pkg" / "a.py", (stamp, stamp))
    os.utime(workspace / "pkg" / "deep" / "b.py", (stamp, stamp))
    assert glob_search(pattern="**/*.py") == ["pkg/a.py", "pkg/deep/b.py"]


def test_grep_output_modes(workspace):
    grep_search = tools(workspace)["grep_search"]
    assert grep_search(pattern=r"^value") == ["pkg/a.py:2:value = 1", "pkg/deep/b.py:1:value = 2"]
    assert grep_search(pattern=r"value", output_mode="files") == ["pkg/a.py", "pkg/deep/b.py"]
    assert grep_search(pattern=r"value", output_mode="count") == {"pkg/a.py": 2, "pkg/deep/b.py": 1}


def test_grep_filters_and_skips_binary_files(workspace):
    grep_search = tools(workspace)["grep_search"]
    assert grep_search(pattern="hello", include="*.py") == []
    assert grep_search(pattern="hello", include="*.md") == ["README.md:2:hello world"]
    assert grep_search(pattern="value", path="pkg/deep/b.py") == ["pkg/deep/b.py:1:value = 2"]
    assert not any("blob" in line for line in grep_search(pattern="value"))


def test_grep_reports_bad_input(workspace):
    grep_search = tools(workspace)["grep_search"]
    with pytest.raises(errors()):
        grep_search(pattern="(")
    with pytest.raises(errors()):
        grep_search(pattern="x", output_mode="nonsense")


def test_read_file_slices_by_line(workspace):
    read_file = tools(workspace)["read_file"]
    assert read_file(path="pkg/a.py") == "import os\nvalue = 1\nprint(value)\n"
    assert read_file(path="pkg/a.py", offset=2) == "value = 1\nprint(value)\n"
    assert read_file(path="pkg/a.py", offset=2, limit=1) == "value = 1\n"
    assert read_file(path=str(workspace / "README.md"), limit=1) == "# Title\n"


def test_read_file_errors(workspace):
    read_file = tools(workspace)["read_file"]
    for path in ("missing.txt", "pkg", "pkg/blob.bin"):
        with pytest.raises(errors()):
            read_file(path=path)
    with pytest.raises(errors()):
        read_file(path="README.md", offset=0)


def test_read_file_truncates_long_output(workspace):
    read_file = tools(workspace, max_output_chars=10)["read_file"]
    (workspace / "long.txt").write_text("x" * 50)
    assert read_file(path="long.txt") == "x" * 10 + "\n[truncated]"
    (workspace / "short.txt").write_text("x" * 10)
    assert read_file(path="short.txt") == "x" * 10


def test_sandbox_refuses_relative_escapes(workspace):
    available = tools(workspace, allow_write=True)
    assert available["read_file"](path="README.md").startswith("# Title")
    for escape in ("../secret.txt", "pkg/../../secret.txt"):
        with pytest.raises(errors()):
            available["read_file"](path=escape)
        with pytest.raises(errors()):
            available["grep_search"](pattern="secret", path=escape)
        with pytest.raises(errors()):
            available["write_to_file"](path=escape, content="pwned")
    assert (workspace.parent / "secret.txt").read_text() == "top secret\n"


def test_sandbox_refuses_absolute_paths_outside(workspace):
    available = tools(workspace)
    assert available["read_file"](path=str(workspace / "README.md")).startswith("# Title")
    with pytest.raises(errors()):
        available["read_file"](path=str(workspace.parent / "secret.txt"))
    with pytest.raises(errors()):
        available["glob_search"](pattern="*", path=str(workspace.parent))


def test_symlinks_are_followed_only_inside_the_root(workspace):
    os.symlink(workspace.parent / "secret.txt", workspace / "leak.txt")
    os.symlink(workspace.parent, workspace / "up")
    os.symlink(workspace / "README.md", workspace / "alias.md")
    available = tools(workspace, allow_write=True)

    assert available["read_file"](path="alias.md").startswith("# Title")
    with pytest.raises(errors()):
        available["read_file"](path="leak.txt")
    with pytest.raises(errors()):
        available["read_file"](path="up/secret.txt")
    with pytest.raises(errors()):
        available["write_to_file"](path="leak.txt", content="pwned")
    assert "leak.txt" not in available["glob_search"](pattern="*")
    assert not any("top secret" in line for line in available["grep_search"](pattern="secret"))
    assert (workspace.parent / "secret.txt").read_text() == "top secret\n"


def test_write_creates_parents_and_replaces(workspace):
    write_to_file = tools(workspace, allow_write=True)["write_to_file"]
    assert write_to_file(path="new/dir/out.txt", content="héllo") == "Wrote 5 characters to new/dir/out.txt"
    assert (workspace / "new" / "dir" / "out.txt").read_text(encoding="utf-8") == "héllo"
    write_to_file(path="new/dir/out.txt", content="x")
    assert (workspace / "new" / "dir" / "out.txt").read_text() == "x"
    with pytest.raises(errors()):
        write_to_file(path="pkg", content="x")


def test_run_command_runs_allowed_commands_in_the_root(workspace):
    run_command = tools(workspace, commands=["ls", "cat", "sh"])["run_command"]
    assert "README.md" in run_command(command="ls")
    assert run_command(command="cat 'pkg/deep/b.py'") == "value = 2\n"
    with pytest.raises(errors()):
        run_command(command="rm README.md")
    assert (workspace / "README.md").exists()


def test_run_command_refuses_shell_operators(workspace):
    run_command = tools(workspace, commands=["cat"])["run_command"]
    assert run_command(command="cat README.md").startswith("# Title")
    for operator in ("|", "||", "&", "&&", ";", ">", ">>", "<"):
        with pytest.raises(errors()):
            run_command(command=f"cat README.md {operator} out.txt")
    assert not (workspace / "out.txt").exists()


def test_run_command_applies_the_sandbox_to_path_arguments(workspace):
    run_command = tools(workspace, commands=["cat", "ls"])["run_command"]
    assert run_command(command="cat ./README.md").startswith("# Title")
    os.symlink(workspace.parent / "secret.txt", workspace / "leak.txt")
    for command in ("cat ../secret.txt", f"cat {workspace.parent / 'secret.txt'}", "ls ..", "cat leak.txt"):
        with pytest.raises(errors()):
            run_command(command=command)


def test_run_command_reports_status_and_truncates(workspace):
    run_command = tools(workspace, commands=["sh", "cat"], max_output_chars=8)["run_command"]
    output = run_command(command="cat missing-file")
    assert output.endswith("exit status 1")
    (workspace / "long.txt").write_text("y" * 30)
    assert run_command(command="cat long.txt") == "y" * 8 + "\n[truncated]"


def test_run_command_times_out(workspace):
    run_command = tools(workspace, commands=["sleep"], timeout=0.3)["run_command"]
    begin = time.monotonic()
    with pytest.raises(errors()):
        run_command(command="sleep 30")
    assert time.monotonic() - begin < 10


def test_grep_times_out(workspace):
    (workspace / "many").mkdir()
    for i in range(300):
        (workspace / "many" / f"f{i}.txt").write_text("needle\n" * 2000)
    grep_search = tools(workspace, timeout=0.0001)["grep_search"]
    with pytest.raises(errors()):
        grep_search(pattern="(needle)+$")


def test_a_react_agent_can_use_the_tools_and_sees_sandbox_errors(workspace):
    def turn(name, args):
        return {"next_thought": "t", "tool_calls": dspy.ToolCalls.from_dict_list([{"name": name, "args": args}])}

    lm = dspy.utils.DummyLM(
        [
            turn("read_file", {"path": "README.md", "limit": 1}),
            turn("read_file", {"path": "../secret.txt"}),
            turn("submit", {"answer": "done"}),
        ]
    )
    with dspy.context(lm=lm):
        result = dspy.ReAct("question -> answer", tools=module().make_file_tools(workspace))(question="q")

    assert result.answer == "done"
    first = result.history.messages[0]["tool_calls"].tool_call_results.tool_call_results[0]
    second = result.history.messages[1]["tool_calls"].tool_call_results.tool_call_results[0]
    assert first.value == "# Title\n"
    assert second.is_error is True
    assert "top secret" not in str(second.value)
