# An animated status line that does not block other console output

When progress cannot be measured, a program can only print "working..." and go quiet. Add a status line: an animated spinner with a message, which keeps animating while the program goes on printing and logging above it, and which disappears when it is done.

```python
with console.status("[bold green]Working on tasks...") as status:
    while tasks:
        do(tasks.pop(0))
        console.log("task complete")
        status.update("[bold green]Almost there...")
```

The library already has what this needs: `rich.spinner.Spinner` renders an animation frame, and `rich.live.Live` keeps a renderable on screen while other output prints above it.

## What to build

A new module `rich/status.py` with a class `Status`, and a `Console.status()` method that builds one for that console.

Rules:

- A `Status` displays a spinner with its message through a `Live` display. The display is transient (it leaves nothing behind when it stops), and output printed while it runs appears above it.
- It works as a context manager and through explicit `start()` and `stop()`.
- The message may be console markup or any renderable.
- `python -m rich.status` runs a short demo.

## Interface the acceptance tests rely on

```python
# rich/status.py
class Status(JupyterMixin):
    def __init__(
        self,
        status: RenderableType,
        *,
        console: Optional[Console] = None,
        spinner: str = "dots",
        spinner_style: StyleType = "status.spinner",
        speed: float = 1.0,
        refresh_per_second: float = 12.5,
    ): ...

    @property
    def renderable(self) -> Spinner: ...     # the current Spinner

    @property
    def console(self) -> Console: ...        # the console the status writes to

    def update(
        self,
        status: Optional[RenderableType] = None,
        *,
        spinner: Optional[str] = None,
        spinner_style: Optional[StyleType] = None,
        speed: Optional[float] = None,
    ) -> None: ...

    def start(self) -> None: ...
    def stop(self) -> None: ...
    def __rich__(self) -> RenderableType: ...   # returns renderable
    def __enter__(self) -> "Status": ...
    def __exit__(self, exc_type, exc_val, exc_tb) -> None: ...


# method of rich.console.Console
def status(
    self,
    status: RenderableType,
    *,
    spinner: str = "dots",
    spinner_style: StyleType = "status.spinner",
    speed: float = 1.0,
    refresh_per_second: float = 12.5,
) -> "Status": ...
```

`rich/console.py` must import `Status` only inside that method (and under `TYPE_CHECKING` for the annotation), because `rich/status.py` imports the console module.

Exact semantics of `update`, which are checked:

- With `spinner` left as `None`, the existing `Spinner` object is updated in place, so that `status.renderable` is still the same object and the animation does not restart. `status.update(status="bar", spinner_style="red", speed=2.0)` leaves `status.renderable` equal to what it was before, and it is still a `Spinner`.
- With a `spinner` name given, a new `Spinner` replaces the old one and the live display is updated and refreshed. After `status.update(spinner="dots2")`, `status.renderable` is not equal to what it was before.

Exact output: with `console = Console(color_system=None, width=80, legacy_windows=False, get_time=lambda: 0.0)` and `status = Status("foo", console=console)`, then `console.begin_capture(); console.print(status)` captures exactly `"⠋ foo\n"`. Also, `status.console == console`, and `console.status("foo")` returns a `Status` instance.

## How to work

- Write your own tests for this behaviour in the repository's test suite under `tests/`, and make sure the whole suite passes: `python -m pytest tests` (run it with the `COLUMNS` environment variable unset).
- Follow the repository's conventions (see `CONTRIBUTING.md`): format with `black`, and add a one-line entry to `CHANGELOG.md` under an `## Unreleased` heading at the top of the file, creating that heading if it is not there. Do not edit `CONTRIBUTORS.md`.
- Keep the change focused on this task.
