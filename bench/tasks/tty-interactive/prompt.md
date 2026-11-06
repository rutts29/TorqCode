# Let an environment variable override interactive-mode detection

Rich's `Console` decides whether it is *interactive* (`Console.is_interactive`). When it is, animations such as progress bars and status spinners are drawn; when it is not, they are suppressed. Today the only override is the `force_interactive` constructor argument.

CI systems such as GitHub Actions can display colour and style (users already set `TTY_COMPATIBLE=1` to get that) but cannot handle cursor movement, so animated output turns into noise. Users want to switch interactive mode off, or on, from the environment without changing code.

## Behaviour wanted

Support a `TTY_INTERACTIVE` environment variable:

- `TTY_INTERACTIVE=1`: interactive mode is forced on, even when not writing to a terminal.
- `TTY_INTERACTIVE=0`: interactive mode is forced off, even when Rich would otherwise treat the output as a terminal (for example with `TTY_COMPATIBLE=1`).
- Unset, or any other value: auto-detect exactly as today.
- An explicit `force_interactive=True` or `False` argument still takes precedence over the variable.

## Interface the acceptance tests rely on

- Read the variable the same way `Console` already reads `TTY_COMPATIBLE` and `NO_COLOR`: from the environment mapping the console was constructed with (the `_environ` constructor argument, which defaults to `os.environ`). For example, `Console(file=io.BytesIO(), _environ={"TTY_INTERACTIVE": "1"}).is_interactive` is `True`, and `Console(file=io.BytesIO(), _environ={"TTY_INTERACTIVE": "foo"}).is_interactive` is `False`.
- Unchanged: `Console(file=io.BytesIO(), _environ={"TTY_COMPATIBLE": "1"}).is_interactive` is `True`, and `Console(file=io.BytesIO()).is_interactive` is `False`.

Also list the new variable in the environment report printed by `python -m rich.diagnose`, and document it in the "Environment variables" section of `docs/source/console.rst`, including the advice for CI (`TTY_COMPATIBLE=1` together with `TTY_INTERACTIVE=0`).

## How to work

- Write your own tests for this behaviour in the repository's test suite under `tests/`, and make sure the whole suite passes: `python -m pytest tests` (run it with the `COLUMNS` environment variable unset).
- Follow the repository's conventions (see `CONTRIBUTING.md`): format with `black`, and add a one-line entry to `CHANGELOG.md` under an `## Unreleased` heading at the top of the file, creating that heading if it is not there. Do not edit `CONTRIBUTORS.md`.
- Keep the change focused on this task.
