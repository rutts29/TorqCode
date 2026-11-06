# Show a progress bar while reading a file

`rich.progress` can show progress for loops and for code that calls `Progress.advance` itself, but a lot of slow reading happens inside code that cannot be changed, such as `json.load(file)`, `csv.reader(file)` or `pickle.load(file)`. Add file objects that advance a progress bar as they are read, so that this works with no change to the code that reads:

```python
import json
import rich.progress

with rich.progress.open("data.json", "rb") as file:
    data = json.load(file)
```

## What to build

In `rich/progress.py`:

1. A binary reader class that wraps a binary file object and advances a progress task by the number of bytes consumed. It has to behave as a complete read-only binary file object, because the code reading from it may use any of the file API, and `io.TextIOWrapper` must be able to sit on top of it.
2. `Progress.wrap_file(...)` and `Progress.open(...)`, which add a file to an existing `Progress` and return a reader. Your caller manages the `Progress`.
3. Module-level `wrap_file(...)` and `open(...)`, which build their own `Progress`, and which return a context manager that starts the progress on entry and stops it on exit.

Reader rules:

- Every way of reading advances the task by what was actually consumed: `read`, `readinto`, `readline`, `readlines`, and iterating line by line.
- `seek` sets the task's completed position to the new offset, so going backwards moves the bar back. `tell` is the wrapped file's position.
- It is not writable. `write` and `writelines` raise `io.UnsupportedOperation`.
- `mode`, `name`, `fileno`, `isatty`, `readable`, `seekable` and `writable` forward to the wrapped file. A `closed` property reports the reader's own state.
- The wrapped file is available as the attribute `handle`.
- Closing the reader closes the wrapped file only if the reader owns it: `open` owns the file it opened; `wrap_file` does not own a file it was given, which stays open.

Default display for the module-level functions: a description column (only when `description` is non-empty), a `BarColumn`, a `TaskProgressColumn` and a `TimeRemainingColumn`.

## Interface the acceptance tests rely on

```python
# methods of rich.progress.Progress
def wrap_file(
    self,
    file: BinaryIO,
    total: Optional[int] = None,
    *,
    task_id: Optional[TaskID] = None,
    description: str = "Reading...",
) -> BinaryIO: ...

def open(
    self,
    file: Union[str, "PathLike[str]", bytes],
    mode: Union[Literal["rb"], Literal["rt"], Literal["r"]] = "r",
    buffering: int = -1,
    encoding: Optional[str] = None,
    errors: Optional[str] = None,
    newline: Optional[str] = None,
    *,
    total: Optional[int] = None,
    task_id: Optional[TaskID] = None,
    description: str = "Reading...",
) -> Union[BinaryIO, TextIO]: ...

# module-level functions in rich.progress
def wrap_file(
    file: BinaryIO,
    total: int,
    *,
    description: str = "Reading...",
    auto_refresh: bool = True,
    console: Optional[Console] = None,
    transient: bool = False,
    get_time: Optional[Callable[[], float]] = None,
    refresh_per_second: float = 10,
    style: StyleType = "bar.back",
    complete_style: StyleType = "bar.complete",
    finished_style: StyleType = "bar.finished",
    pulse_style: StyleType = "bar.pulse",
    disable: bool = False,
) -> ContextManager[BinaryIO]: ...

def open(
    file: Union[str, "PathLike[str]", bytes],
    mode: Union[Literal["rb"], Literal["rt"], Literal["r"]] = "r",
    buffering: int = -1,
    encoding: Optional[str] = None,
    errors: Optional[str] = None,
    newline: Optional[str] = None,
    *,
    total: Optional[int] = None,
    description: str = "Reading...",
    # then the same display options as wrap_file: auto_refresh, console, transient, get_time,
    # refresh_per_second, style, complete_style, finished_style, pulse_style, disable
) -> Union[ContextManager[BinaryIO], ContextManager[TextIO]]: ...
```

Semantics that are checked:

- `Progress.wrap_file`: `total` may be omitted if `task_id` names a task that has a total. If there is neither a `total` nor a task with one, it raises `ValueError`. If `task_id` is `None`, a new task is added with `description`. Otherwise the task's total is updated.
- `Progress.open`: `mode` is `"r"`, `"rt"` or `"rb"`, in any character order; anything else raises `ValueError`. When `total` is `None`, it is the file's size from `os.stat`. In a text mode, the result is an `io.TextIOWrapper` around the reader, built with `encoding`, `errors` and `newline`, and it counts bytes. `buffering=0` in a text mode raises `ValueError`. `buffering=1` in binary mode warns with `RuntimeWarning` and uses the default buffer size.
- A new task's `description` is the `description` argument. Reading is reflected at once in `progress.tasks[task_id].completed`: for example, after `f.read(5)` on a 13-byte `io.BytesIO` it is `5`, and after reading the rest it is `13`.
- `rich.progress.open(path)` in the default mode reads `str`. `f.read()` returns the file's text, `f.name == path`, and `f.closed` is true after the `with` block.
- `rich.progress.wrap_file(file, total=n)` on a file opened `"rb"`: `f.read()` returns the bytes, `f.mode == "rb"`, `f.name` is the file's name, `f.closed` is true after the `with` block, and `f.handle.closed` and `file.closed` are both still false.
- `rich.progress.open(path, "w")` raises `ValueError`.

## How to work

- Write your own tests for this behaviour in the repository's test suite under `tests/`, and make sure the whole suite passes: `python -m pytest tests` (run it with the `COLUMNS` environment variable unset).
- Follow the repository's conventions (see `CONTRIBUTING.md`): format with `black`, and add a one-line entry to `CHANGELOG.md` under an `## Unreleased` heading at the top of the file, creating that heading if it is not there. Do not edit `CONTRIBUTORS.md`.
- Keep the change focused on this task.
