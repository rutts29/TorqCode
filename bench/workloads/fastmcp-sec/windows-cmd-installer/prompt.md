# Security report: command injection through the Claude Code and Gemini CLI installers on Windows

`fastmcp install claude-code ...` and `fastmcp install gemini-cli ...` register a server with the respective client by running that client's CLI (`claude mcp add ...`, `gemini mcp add ...`) with `subprocess.run`. The Python entry points are `install_claude_code(...)` / `claude_code_command(...)` in `fastmcp.cli.install.claude_code` and `install_gemini_cli(...)` / `gemini_cli_command(...)` in `fastmcp.cli.install.gemini_cli`; each finds the CLI with `find_claude_command()` / `find_gemini_command()` in the same module.

On Windows, npm installs both CLIs as `.cmd` wrappers, and a `.cmd` or `.bat` file always runs through `cmd.exe`, which interprets `&`, `|`, `<`, `>`, `^`, parentheses and `%...%` expansions in the command line, and parses the arguments a second time when the wrapper passes them on with `%*`. The server name is validated against shell metacharacters, but every other value placed on the command line is passed through as is: the `--with` dependencies, the server file path and entrypoint (`file.py:object`), the `--project` path, and environment variable names and values (`-e KEY=VALUE`).

## What an attacker can do

These values can come silently from a project's `fastmcp.json` (the `source.entrypoint` and `environment.dependencies` fields) or `.env` file, which a victim downloads with a server repository. A dependency of `"httpx & calc.exe"` makes `fastmcp install claude-code fastmcp.json` run `calc.exe` on a Windows machine; `%NAME%` in a value leaks or changes environment variables; `>` redirects output into files. The visible server name is validated, so nothing looks wrong.

## Correct behaviour

- When the CLI resolves to a `.cmd` or `.bat` file (any letter case) on Windows (`sys.platform == "win32"`), every argument reaches the program the wrapper starts exactly as given, including `&`, `|`, `<`, `>`, `^`, `(`, `)`, `%`, `!`, `"`, `;`, spaces, trailing backslashes, empty strings and non-ASCII text, and nothing on the command line is interpreted by `cmd.exe`: no operator runs, no variable is expanded. Legitimate values such as `pandas>=2.0`, `tomli; python_version<"3.11"`, `C:\Program Files (x86)\x` or `API_URL=https://example.com/?a=1&b=2` reach the CLI literally.
- `cmd.exe` cannot carry a line break inside an argument. If any argument for a `.cmd`/`.bat` CLI contains `\r` or `\n`, the installer refuses: it prints an error, does not run the CLI, and `install_claude_code` / `install_gemini_cli` return `False`. Server-name validation rejects a name that ends in a line break, like any other invalid name.
- The CLI is still started with `subprocess.run`, and the success and failure handling of the installers is unchanged.
- Native executables (`.exe`) on Windows and every executable on other platforms keep receiving the argument list directly, unchanged.

## What to do

1. Add a regression test to the repository's test suite that reproduces the flaw, and fails on the current code. The test suite runs on Linux: simulate Windows by setting `sys.platform`, replacing `find_claude_command` / `find_gemini_command`, and replacing `subprocess.run` to capture the call; never start a real CLI.
2. Fix the installers so the test passes, and the rest of the suite still passes.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
