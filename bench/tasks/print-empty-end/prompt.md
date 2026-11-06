# `Console.print()` with no objects must honour `end`

Calling `Console.print` with no positional objects ignores the `end` argument: `console.print(end="!")` writes a newline instead of `"!"`.

## Behaviour wanted

- With no objects and a non-default `end`, `print` writes just `end`. `console.print(end="!")` writes exactly `"!"`, and `console.print(end="")` writes nothing.
- `console.print()` with the default `end="\n"` still writes a single newline, as today.
- Printing one or more objects is unchanged.

## Interface the acceptance tests rely on

The signature of `Console.print` does not change. Reproduction:

```python
import io
from rich.console import Console

console = Console(file=io.StringIO())
console.print(end="!")
print(repr(console.file.getvalue()))
```

Today this prints `'\n'`; it must print `'!'`.

## How to work

- Write your own tests for this behaviour in the repository's test suite under `tests/`, and make sure the whole suite passes: `python -m pytest tests` (run it with the `COLUMNS` environment variable unset).
- Follow the repository's conventions (see `CONTRIBUTING.md`): format with `black`, and add a one-line entry to `CHANGELOG.md` under an `## Unreleased` heading at the top of the file, creating that heading if it is not there. Do not edit `CONTRIBUTORS.md`.
- Keep the change focused on this task.
