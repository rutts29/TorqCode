# A disabled `Progress` must print nothing on a non-interactive console

A `Progress` created with `disable=True` is meant to produce no output at all. On a non-interactive console (output redirected to a file, or `force_interactive=False`), it still prints a blank line when the progress display stops, for example at the end of a `with Progress(...)` block. Interactive consoles are not affected.

## Behaviour wanted

A disabled `Progress` writes nothing when it starts or stops, on interactive and non-interactive consoles alike. An enabled `Progress` behaves exactly as today, including the line it prints on stop when the console is non-interactive.

## Interface the acceptance tests rely on

No new public names are required. Reproduction:

```python
import io
from rich.console import Console
from rich.progress import Progress

console = Console(file=io.StringIO(), force_interactive=False)
with Progress(console=console, disable=True) as progress:
    for _ in progress.track(range(3)):
        pass
print(repr(console.file.getvalue()))
```

Today this prints `'\n'`. The output is compared as an exact string, and it must be `''`, empty.

## How to work

- Write your own tests for this behaviour in the repository's test suite under `tests/`, and make sure the whole suite passes: `python -m pytest tests` (run it with the `COLUMNS` environment variable unset).
- Follow the repository's conventions (see `CONTRIBUTING.md`): format with `black`, and add a one-line entry to `CHANGELOG.md` under an `## Unreleased` heading at the top of the file, creating that heading if it is not there. Do not edit `CONTRIBUTORS.md`.
- Keep the change focused on this task.
