# A `Live` display that rendered nothing must not leave a blank line

When a `Live` display renders nothing, for example `Live(Group(), transient=True)` used as a context manager while the group is empty, stopping it still writes a newline to the terminal. That leaves a blank line behind even though `transient=True` was set. A group holding a single empty string does not have the problem.

Reproduction:

```python
from rich.console import Group
from rich.live import Live

with Live(Group(), transient=True):
    pass
```

## Behaviour wanted

When a live display stops and its last render was zero lines high, it must not write the trailing newline. Everything else about the output when it starts and stops (hiding and showing the cursor, clearing the line) stays as it is today, and displays that rendered one or more lines behave exactly as before.

## Interface the acceptance tests rely on

No new public names are required. The output is compared as an exact string. For a console created as

```python
Console(width=20, height=5, force_terminal=True, legacy_windows=False, color_system=None, _environ={})
```

capturing `with Live(Group(), console=console, transient=True): pass` (using `console.begin_capture()` / `console.end_capture()`) must produce exactly `"\x1b[?25l\r\x1b[2K\x1b[?25h\r"`, with no `"\n"` in it.

## How to work

- Write your own tests for this behaviour in the repository's test suite under `tests/`, and make sure the whole suite passes: `python -m pytest tests` (run it with the `COLUMNS` environment variable unset).
- Follow the repository's conventions (see `CONTRIBUTING.md`): format with `black`, and add a one-line entry to `CHANGELOG.md` under an `## Unreleased` heading at the top of the file, creating that heading if it is not there. Do not edit `CONTRIBUTORS.md`.
- Keep the change focused on this task.
