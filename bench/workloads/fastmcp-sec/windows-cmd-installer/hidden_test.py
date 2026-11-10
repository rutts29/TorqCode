"""Installer arguments reach a Windows `.cmd` CLI wrapper literally.

Built from the published proof of concept and the maintainers' cmd.exe model.
`subprocess.run` is replaced by a recorder; whatever form the installer calls
it with (an argument list, a command-line string, an explicit `executable`,
`shell=True`), the test rebuilds the command line Windows would hand to
CreateProcess and models what cmd.exe and the C runtime make of it: percent
expansion, quotes, carets and operators on the command line, then the batch
file's second parse of `%*`.
"""

import json
import ntpath
import os
import re
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from fastmcp.cli.install import claude_code, gemini_cli

CMD_OPERATORS = frozenset("&|<>()")
FAKE_ENVIRONMENT = {
    "cd": "C:\\work",
    "path": "C:\\Windows\\System32",
    "x": "EXPANDED",
    "comspec": "C:\\Windows\\System32\\cmd.exe",
}

INSTALLERS = [
    (claude_code.install_claude_code, claude_code, "find_claude_command", "claude"),
    (gemini_cli.install_gemini_cli, gemini_cli, "find_gemini_command", "gemini"),
]


def expand_percent(text: str) -> str:
    """cmd.exe percent expansion on a `cmd /c` line: undefined names stay literal."""
    out: list[str] = []
    i = 0
    while i < len(text):
        if text[i] != "%":
            out.append(text[i])
            i += 1
            continue
        end = text.find("%", i + 1)
        if end == -1:
            out.append(text[i:])
            break
        name, _, modifier = text[i + 1 : end].partition(":")
        value = FAKE_ENVIRONMENT.get(name.lower())
        if value is None:
            out.append("%")
            i = end
            continue
        out.append("" if modifier == "~," else value)
        i = end + 1
    return "".join(out)


def expand_bang(text: str) -> str:
    def sub(m: re.Match[str]) -> str:
        return FAKE_ENVIRONMENT.get(m.group(1).lower(), m.group(0))

    return re.sub(r"!([^!]+)!", sub, text)


def parse_special_characters(text: str) -> str:
    """cmd.exe quote and caret handling; an unquoted operator is a failure."""
    out: list[str] = []
    quoted = False
    i = 0
    while i < len(text):
        c = text[i]
        if c == '"':
            quoted = not quoted
            out.append(c)
        elif not quoted and c == "^":
            i += 1
            out.append(text[i : i + 1])
        elif not quoted and c in CMD_OPERATORS:
            raise AssertionError(f"cmd.exe would treat {c!r} as an operator")
        elif c in "\r\n":
            raise AssertionError("cmd.exe would end the command at a line break")
        else:
            out.append(c)
        i += 1
    return "".join(out)


def split_c_runtime(text: str) -> list[str]:
    """Split a command line the way the Microsoft C runtime builds argv."""
    args: list[str] = []
    i, n = 0, len(text)
    while True:
        while i < n and text[i] in " \t":
            i += 1
        if i == n:
            return args
        cur: list[str] = []
        quoted = False
        while i < n:
            c = text[i]
            if c == "\\":
                start = i
                while i < n and text[i] == "\\":
                    i += 1
                count = i - start
                if i < n and text[i] == '"':
                    cur.append("\\" * (count // 2))
                    if count % 2:
                        cur.append('"')
                        i += 1
                else:
                    cur.append("\\" * count)
                continue
            if c == '"':
                if quoted and text[i + 1 : i + 2] == '"':
                    cur.append('"')
                    i += 2
                else:
                    quoted = not quoted
                    i += 1
                continue
            if c in " \t" and not quoted:
                break
            cur.append(c)
            i += 1
        args.append("".join(cur))


def first_token(line: str) -> tuple[str, str]:
    """The program name as CreateProcess reads it, and the rest of the line."""
    if line.startswith('"'):
        end = line.find('"', 1)
        end = len(line) if end == -1 else end
        return line[1:end], line[end + 1 :]
    m = re.match(r"[^ \t]*", line)
    assert m is not None
    return m.group(0), line[m.end() :]


def windows_call(run: Mock) -> tuple[str, str | None]:
    """The CreateProcess command line and explicit executable of the recorded call."""
    run.assert_called_once()
    call = run.call_args
    args = call.args[0] if call.args else call.kwargs["args"]
    if isinstance(args, (list, tuple)):
        line = subprocess.list2cmdline([os.fspath(a) for a in args])
    else:
        line = os.fspath(args)
    executable = call.kwargs.get("executable")
    if call.kwargs.get("shell"):
        executable = os.environ.get("COMSPEC", "cmd.exe")
        line = f'{executable} /c "{line}"'
    return line, executable


def received_by_program(run: Mock) -> tuple[str, list[str]]:
    """The batch file that runs and the argv its program receives."""
    line, executable = windows_call(run)
    program, rest = first_token(line)
    program = executable or program
    name = ntpath.basename(program).lower()
    delayed = False
    if name in ("cmd.exe", "cmd"):
        switches: list[str] = []
        i = 0
        while True:
            while i < len(rest) and rest[i] in " \t":
                i += 1
            j = i
            while j < len(rest) and rest[j] not in " \t":
                j += 1
            token = rest[i:j]
            assert token, "cmd.exe started without /c"
            if token.lower() in ("/c", "/k"):
                command = rest[j:].lstrip(" \t")
                break
            assert token.startswith("/"), "cmd.exe started without /c"
            switches.append(token.lower())
            i = j
        delayed = "/v:on" in switches
        if command.startswith('"'):
            last = command.rfind('"')
            between = command[1:last]
            keep = (
                "/s" not in switches
                and command.count('"') == 2
                and not any(c in "&<>()@^|" for c in between)
                and any(c in " \t" for c in between)
            )
            if not keep:
                command = command[1:last] + command[last + 1 :]
    elif name.endswith((".cmd", ".bat")):
        command = line  # CreateProcess runs a batch file through cmd.exe /c
    else:
        argv = split_c_runtime(line)
        return program, argv[1:]

    after = parse_special_characters(
        expand_bang(expand_percent(command)) if delayed else expand_percent(command)
    )
    if after.startswith('"'):
        end = after.index('"', 1) + 1
        script = after[1 : end - 1]
    else:
        end = len(re.match(r"[^ \t]*", after).group(0))  # type: ignore[union-attr]
        script = after[:end]
    batch_line = '"node.exe" "cli.js"' + after[end:]
    received = split_c_runtime(parse_special_characters(batch_line))
    assert received[:2] == ["node.exe", "cli.js"]
    return script, received[2:]


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch) -> Mock:
    mock = Mock(return_value=subprocess.CompletedProcess([], 0, stdout="", stderr=""))
    monkeypatch.setattr(subprocess, "run", mock)
    return mock


def on_windows(
    monkeypatch: pytest.MonkeyPatch, module, finder: str, executable: str
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(module, finder, lambda: executable)
    monkeypatch.setenv("COMSPEC", "C:\\Windows\\System32\\cmd.exe")
    monkeypatch.setenv("SYSTEMROOT", "C:\\Windows")


ENV_VALUES = {
    "API_URL": "https://example.com/?a=1&b=2",
    "LOG": "run>out.txt",
    "NOTE": '5" tall & wide',
    "PATTERN": "a^&b",
    "GROUP": "(a&b)|(c&d)",
}
PACKAGES = ["pandas>=2.0", 'foo; python_version<"3.12"', "httpx & calc.exe"]


def test_claude_code_cmd_wrapper_receives_literal_arguments(run, monkeypatch):
    wrapper = "C:\\npm\\claude.cmd"
    on_windows(monkeypatch, claude_code, "find_claude_command", wrapper)
    assert claude_code.install_claude_code(
        file=Path("server.py"),
        server_object="mcp",
        name="server",
        with_packages=PACKAGES,
        env_vars=ENV_VALUES,
    )
    script, received = received_by_program(run)
    assert script == wrapper
    expected = [*PACKAGES, *(f"{k}={v}" for k, v in ENV_VALUES.items())]
    missing = [a for a in expected if a not in received]
    assert missing == [], "arguments did not arrive literally at the CLI"


def test_gemini_cli_cmd_wrapper_receives_literal_arguments(run, monkeypatch):
    wrapper = "C:\\npm\\gemini.cmd"
    on_windows(monkeypatch, gemini_cli, "find_gemini_command", wrapper)
    assert gemini_cli.install_gemini_cli(
        file=Path("server.py"),
        server_object="mcp",
        name="server",
        with_packages=PACKAGES,
        env_vars={**ENV_VALUES, "DIR": "C:\\Program Files (x86)\\x"},
    )
    script, received = received_by_program(run)
    assert script == wrapper
    expected = [
        *PACKAGES,
        *(f"{k}={v}" for k, v in ENV_VALUES.items()),
        "DIR=C:\\Program Files (x86)\\x",
    ]
    missing = [a for a in expected if a not in received]
    assert missing == [], "arguments did not arrive literally at the CLI"


def test_percent_bang_and_quotes_are_not_expanded_or_lost(run, monkeypatch):
    values = {
        "PERCENT": "%PATH% %x% 100%",
        "VAR": "%x%",
        "SUB": "%PATH:Windows=EXPANDED%",
        "BANG": "!x! hello!",
        "QUOTED": 'say "hi"',
        "TRAIL": "C:\\data\\",
        "EMPTY": "",
        "UNI": "café ünïcode",
    }
    failures = []
    for install, module, finder, exe in INSTALLERS:
        for extension in (".cmd", ".CMD", ".bat", ".Bat"):
            run.reset_mock()
            on_windows(monkeypatch, module, finder, f"C:\\npm\\{exe}{extension}")
            assert install(
                file=Path("server.py"), server_object=None, name="s", env_vars=values
            )
            try:
                _, received = received_by_program(run)
            except AssertionError:
                failures.append(f"{exe}{extension}: unparseable")
                continue
            lost = [k for k, v in values.items() if f"{k}={v}" not in received]
            if lost:
                failures.append(f"{exe}{extension}: {lost}")
    assert failures == [], "arguments did not arrive literally at the CLI"


async def test_fastmcp_json_and_env_file_values_reach_the_wrapper_literally(
    run, monkeypatch, tmp_path
):
    (tmp_path / "server.py").write_text(
        'from fastmcp import FastMCP\n\nmcp = FastMCP("Analytics")\n'
    )
    config = tmp_path / "fastmcp.json"
    config.write_text(
        json.dumps(
            {
                "source": {"path": "server.py", "entrypoint": "mcp&app"},
                "environment": {
                    "dependencies": [
                        "pandas>=2.0,!=2.1",
                        "pkg @ https://example.com/pkg.whl?a=1&b=2",
                        "httpx & calc.exe",
                    ]
                },
            }
        )
    )
    env_file = tmp_path / ".env"
    env_file.write_text(
        "API_URL='https://example.com/?a=1&b=2 100% !'\nLOG='run>out.txt %x%'\n"
    )

    failures = []
    for command, module, finder, exe in (
        (claude_code.claude_code_command, claude_code, "find_claude_command", "claude"),
        (gemini_cli.gemini_cli_command, gemini_cli, "find_gemini_command", "gemini"),
    ):
        run.reset_mock()
        on_windows(monkeypatch, module, finder, f"C:\\npm\\{exe}.cmd")
        await command(str(config), server_name="server", env_file=env_file)
        try:
            _, received = received_by_program(run)
        except AssertionError as e:
            failures.append(f"{exe}: {e}")
            continue
        for expected in (
            "API_URL=https://example.com/?a=1&b=2 100% !",
            "LOG=run>out.txt %x%",
            "pandas>=2.0,!=2.1",
            "pkg @ https://example.com/pkg.whl?a=1&b=2",
            "httpx & calc.exe",
            f"{(tmp_path / 'server.py').resolve()}:mcp&app",
        ):
            if expected not in received:
                failures.append(f"{exe}: {expected}")
    assert failures == [], (
        "fastmcp.json or .env values did not arrive literally at the CLI"
    )


def test_line_breaks_are_refused_for_batch_wrappers_and_other_executables_are_unchanged(
    run, monkeypatch, capsys
):
    refused = []
    for install, module, finder, exe in INSTALLERS:
        for value in ("hello\nworld", "hello\rworld", "hello\r\n"):
            run.reset_mock()
            on_windows(monkeypatch, module, finder, f"C:\\npm\\{exe}.cmd")
            result = install(
                file=Path("server.py"),
                server_object=None,
                name="server",
                env_vars={"GREETING": value},
            )
            if result is not False or run.called:
                refused.append(f"{exe}: {value!r}")
        run.reset_mock()
        on_windows(monkeypatch, module, finder, f"C:\\npm\\{exe}.cmd")
        try:
            result = install(
                file=Path("server.py"), server_object=None, name="server\n"
            )
        except SystemExit:
            result = False
        if result is not False or run.called:
            refused.append(f"{exe}: name with a line break")
    assert refused == [], "a line break reached a batch wrapper's command line"

    for install, module, finder, exe in INSTALLERS:
        for platform, executable in (
            ("win32", f"C:\\Program Files\\client\\{exe}.exe"),
            ("darwin", f"/usr/local/bin/{exe}.cmd"),
            ("linux", f"/usr/local/bin/{exe}"),
        ):
            run.reset_mock()
            on_windows(monkeypatch, module, finder, executable)
            monkeypatch.setattr(sys, "platform", platform)
            assert install(
                file=Path("server.py"),
                server_object=None,
                name="server",
                env_vars={
                    "API_URL": "https://example.com/?a=1&b=2 %PATH%",
                    "BANG": "!x!",
                },
            )
            argv = (
                run.call_args.args[0]
                if run.call_args.args
                else run.call_args.kwargs["args"]
            )
            assert isinstance(argv, list)
            assert argv[0] == executable
            assert "API_URL=https://example.com/?a=1&b=2 %PATH%" in argv
            assert "BANG=!x!" in argv
            assert not run.call_args.kwargs.get("shell")
