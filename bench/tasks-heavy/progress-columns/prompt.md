# Progress columns for counts, file sizes and transfer speed

`rich.progress` has columns for the bar, text, percentage, time elapsed and time remaining, but nothing that shows how many items are done, or how much data has moved. Add a family of columns for this, and the file-size formatting function they need.

`rich/filesize.py` holds only `pick_unit_and_suffix` today. The styles `progress.filesize`, `progress.filesize.total`, `progress.download` and `progress.data.speed` are already defined in `rich/default_styles.py`, and nothing uses them yet.

## What to build

### `rich.filesize.decimal`

```python
def decimal(size: int, *, precision: Optional[int] = 1, separator: Optional[str] = " ") -> str: ...
```

Converts a size to a string using powers of 1000 and SI prefixes (`kB`, `MB`, `GB`, `TB`, `PB`, `EB`, `ZB`, `YB`), with thousands separators in the number. Export it in `__all__` next to `pick_unit_and_suffix`. Exact results:

| call | result |
|---|---|
| `decimal(0)` | `"0 bytes"` |
| `decimal(1)` | `"1 byte"` |
| `decimal(2)` | `"2 bytes"` |
| `decimal(1000)` | `"1.0 kB"` |
| `decimal(1.5 * 1000 * 1000)` | `"1.5 MB"` |
| `decimal(0, precision=2)` | `"0 bytes"` |
| `decimal(1111, precision=0)` | `"1 kB"` |
| `decimal(1111, precision=1)` | `"1.1 kB"` |
| `decimal(1111, precision=2)` | `"1.11 kB"` |
| `decimal(1111, separator="")` | `"1.1kB"` |

### Five new `ProgressColumn` classes in `rich.progress`

All five return a `Text`, with no column-specific table settings: a column's table column stays the default `ProgressColumn` one, so a long value wraps when space is short.

| class | constructor | renders | style |
|---|---|---|---|
| `FileSizeColumn` | no arguments beyond the base class | `filesize.decimal(int(task.completed))` | `progress.filesize` |
| `TotalFileSizeColumn` | no arguments beyond the base class | `filesize.decimal(int(task.total))`, or `""` when the total is `None` | `progress.filesize.total` |
| `MofNCompleteColumn` | `(separator: str = "/", table_column: Optional[Column] = None)` | completed, separator, total | `progress.download` |
| `DownloadColumn` | `(binary_units: bool = False, table_column: Optional[Column] = None)` | `completed/total unit` | `progress.download` |
| `TransferSpeedColumn` | no arguments beyond the base class | `"<decimal size>/s"`, or `"?"` when there is no speed | `progress.data.speed` |

`MofNCompleteColumn` details: `completed` and `total` are `int`s of the task's values, and a `None` total shows as `?`. The completed count is space-padded on the left to the width of the total, so the text does not change width as it progresses: `" 0/10"`, `"0/7"`, and `"12/10"` once it passes the total. With `separator=" of "` that is `" 0 of 10"`.

`DownloadColumn` details: one unit is picked for both numbers with `filesize.pick_unit_and_suffix`, based on the total (or on completed when the total is `None`). The units are `["bytes", "kB", "MB", "GB", "TB", "PB", "EB", "ZB", "YB"]` with base 1000, or with `binary_units=True`, `["bytes", "KiB", "MiB", "GiB", "TiB", "PiB", "EiB", "ZiB", "YiB"]` with base 1024. Numbers have 0 decimal places when the unit is 1 (plain bytes), and 1 otherwise, with thousands separators. A `None` total shows as `?`. Exact results for `str(column.render(task))`:

- `DownloadColumn()` on a task with total 1000 and completed 500 is `"0.5/1.0 kB"`.
- `DownloadColumn(binary_units=True)` on a task with total 1024 and completed 512 is `"0.5/1.0 KiB"`.
- Before anything is read, on totals of 10 and 7, it is `"0/10 bytes"` and `"0/7 bytes"`.

`TransferSpeedColumn` details: the speed is `task.finished_speed or task.speed`, so the speed freezes when a task finishes. When it is `None`, the text is `"?"`. Otherwise it is `filesize.decimal(int(speed))` followed by `/s`, for example `"1 byte/s"`.

`Task` objects can be built directly for checking a column: `Task(1, "test", 1000, 500, _get_time=lambda: 1.0)`.

## A complete display that has to come out exactly right

A `Progress` with `"test"`, `TextColumn("{task.description}")`, `BarColumn(bar_width=None)`, `TimeRemainingColumn()`, `TimeElapsedColumn()`, `FileSizeColumn()`, `TotalFileSizeColumn()`, `DownloadColumn()`, `TransferSpeedColumn()`, `MofNCompleteColumn()` and `MofNCompleteColumn(separator=" of ")`, on a width-80 terminal console, must lay out as follows at the start (ANSI styles removed; tasks `foo` total 10 and `bar` total 7):

```
test foo ━━━━━━━━━━ -:--:-- 0:00:07 0 bytes 10 bytes 0/10 bytes ?  0/10  0 of 10
test bar ━━━━━━━━━━ -:--:-- 0:00:18 0 bytes 7 bytes  0/7 bytes  ? 0/7   0 of 7
```

and as follows after 12 and 16 steps have been completed, when the columns no longer fit and some values wrap inside their cells:

```
test foo ━━━━━━━ 0:00:00 0:00:34 12      10      12/10    1       12/10 12 of 10
                                 bytes   bytes   bytes    byte/s
test bar ━━━━━━━ 0:00:00 0:00:29 16      7 bytes 16/7     2       16/7  16 of 7
                                 bytes           bytes    bytes/s
```

## How to work

- Write your own tests for this behaviour in the repository's test suite under `tests/`, and make sure the whole suite passes: `python -m pytest tests` (run it with the `COLUMNS` environment variable unset).
- Follow the repository's conventions (see `CONTRIBUTING.md`): format with `black`, and add a one-line entry to `CHANGELOG.md` under an `## Unreleased` heading at the top of the file, creating that heading if it is not there. Do not edit `CONTRIBUTORS.md`.
- Keep the change focused on this task.
