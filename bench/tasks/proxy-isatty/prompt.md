# `FileProxy.isatty()` must ask the wrapped file

`rich.file_proxy.FileProxy` is what `Live` installs as `sys.stdout` / `sys.stderr` when `redirect_stdout` / `redirect_stderr` is on. It already forwards `fileno()` and, through `__getattr__`, any attribute it does not define. But `isatty()` is inherited from `io.TextIOBase`, which always returns `False`, so the `__getattr__` fallback is never reached for it. Code that checks `sys.stdout.isatty()` inside a `Live` context gets the wrong answer.

Reproduction (run in a terminal):

```python
import sys
from rich.console import Console
from rich.live import Live

console = Console()
print("Before Live:", sys.stdout.isatty())  # True
with Live("hello", console=console, redirect_stdout=True):
    print("Inside Live:", sys.stdout.isatty())  # False, should be True
```

## Behaviour wanted

`FileProxy.isatty()` returns whatever the wrapped file's `isatty()` returns.

## Interface the acceptance tests rely on

`FileProxy(console, file).isatty() -> bool`. The wrapped `file` may be any object with an `isatty()` method; it need not be a real file or an `io` object.

## How to work

- Write your own tests for this behaviour in the repository's test suite under `tests/`, and make sure the whole suite passes: `python -m pytest tests` (run it with the `COLUMNS` environment variable unset).
- Follow the repository's conventions (see `CONTRIBUTING.md`): format with `black`, and add a one-line entry to `CHANGELOG.md` under an `## Unreleased` heading at the top of the file, creating that heading if it is not there. Do not edit `CONTRIBUTORS.md`.
- Keep the change focused on this task.
