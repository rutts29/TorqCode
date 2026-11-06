# A logging handler that renders with the console

`Console.log` gives nicely laid out, highlighted output for a program's own messages, but messages sent through the standard library's `logging` module, including those from every dependency, still come out as plain text. Add a `logging.Handler` that writes through a `Console`.

```python
import logging
from rich.logging import RichHandler

logging.basicConfig(level="NOTSET", format="%(message)s", datefmt="[%X]", handlers=[RichHandler()])
logging.getLogger("app").info("Server starting on port 8080")
```

## What to build

A new module `rich/logging.py` with a class `RichHandler`. The internal class `rich._log_render.LogRender` already renders the columns for `Console.log` (time, level, message, path); the handler should use it, with `level_width=None`. The styles `logging.keyword` and `logging.level.<name>` (`notset`, `debug`, `info`, `warning`, `error`, `critical`) are already defined in `rich/default_styles.py`, and nothing uses them yet. `python -m rich.logging` should run a short demo.

## Interface the acceptance tests rely on

```python
class RichHandler(Handler):
    KEYWORDS: ClassVar[Optional[List[str]]] = ["GET", "POST", "HEAD", "PUT", "DELETE", "OPTIONS", "TRACE", "PATCH"]
    HIGHLIGHTER_CLASS: ClassVar[Type[Highlighter]] = ReprHighlighter

    def __init__(
        self,
        level: Union[int, str] = logging.NOTSET,
        console: Optional[Console] = None,
        *,
        show_time: bool = True,
        omit_repeated_times: bool = True,
        show_level: bool = True,
        show_path: bool = True,
        enable_link_path: bool = True,
        highlighter: Optional[Highlighter] = None,
        markup: bool = False,
        rich_tracebacks: bool = False,
        tracebacks_width: Optional[int] = None,
        tracebacks_code_width: Optional[int] = 88,
        tracebacks_extra_lines: int = 3,
        tracebacks_theme: Optional[str] = None,
        tracebacks_word_wrap: bool = True,
        tracebacks_show_locals: bool = False,
        tracebacks_suppress: Iterable[Union[str, ModuleType]] = (),
        tracebacks_max_frames: int = 100,
        locals_max_length: int = 10,
        locals_max_string: int = 80,
        log_time_format: Union[str, FormatTimeCallable] = "[%x %X]",
        keywords: Optional[List[str]] = None,
    ) -> None: ...

    def get_level_text(self, record: LogRecord) -> Text: ...
    def emit(self, record: LogRecord) -> None: ...
    def render_message(self, record: LogRecord, message: str) -> ConsoleRenderable: ...
    def render(self, *, record: LogRecord, traceback: Optional[Traceback], message_renderable: ConsoleRenderable) -> ConsoleRenderable: ...
```

Attributes `console` (the given console, or the global one) and `highlighter` (the given highlighter, or an instance of `HIGHLIGHTER_CLASS`) and `markup` are public, and they hold what the names say: by default `handler.highlighter` is truthy and `handler.markup` is false.

`get_level_text`: the record's level name, left-justified to 8 characters, in the style `logging.level.<lowercase name>`. For a `WARNING` record, the plain text is `"WARNING "`.

`render_message`:

- A record attribute `markup`, set through `extra={"markup": True}`, overrides the handler's `markup`. If it applies, the message is parsed as console markup. Otherwise it is plain text, and square brackets in it are kept.
- A record attribute `highlighter` overrides the handler's highlighter, and `extra={"highlighter": None}` means no highlighting. A truthy highlighter is applied to the text.
- `keywords` falls back to `KEYWORDS` when `None`, and the words are highlighted with `Text.highlight_words(words, "logging.keyword")`. Exactly one span per occurrence has the style string `"logging.keyword"`.
- It returns the resulting `Text`.

`render`: passes the message (and the traceback, if any) to the `LogRender` instance, along with: the log time from `record.created`; the time format, which is the handler's formatter's `datefmt` if there is a formatter; `level` from `get_level_text`; `path` as the basename of `record.pathname`; `line_no` as `record.lineno`; and `link_path` as `record.pathname` only if `enable_link_path`. `show_time`, `show_level`, `show_path`, `omit_repeated_times` and `log_time_format` configure the `LogRender`.

`emit`:

- The message is `self.format(record)`, so a handler formatter applies, for example `logging.Formatter("FORMATTER %(message)s %(asctime)s")` puts `FORMATTER foo` in the output.
- With `rich_tracebacks=True` and a record that has exception info, a `rich.traceback.Traceback` is built with `Traceback.from_exception`, using the `tracebacks_*` and `locals_*` options (`tracebacks_suppress` is its `suppress`, and `tracebacks_max_frames` its `max_frames`). In that case the message is the formatter's message without the standard exception text appended: `record.getMessage()`, run through `formatter.formatMessage` if there is a formatter, setting `record.message` first, and `record.asctime` if the formatter uses time. Import `rich.traceback` inside this branch, not at module level.
- If `self.console.file` is a `rich._null_file.NullFile` (`pythonw` on Windows, where `sys.stdout` and `sys.stderr` are `None`), nothing can be written. The handler calls `self.handleError(record)` instead, and the record's `msg` is left as it was.
- Otherwise, it prints with `self.console.print`, and any exception raised by printing goes to `self.handleError(record)`.

Exact behaviour that is checked, on a `Console(file=io.StringIO(), force_terminal=False, width=100, color_system=None, _environ={})` and a record whose path is `/some/where.py`, line 42, message `hello`, level `INFO`:

- `RichHandler(console=console, log_time_format="[TIME]", enable_link_path=False)` writes a line containing `[TIME]`, `INFO`, `hello` and `where.py:42`.
- `RichHandler(console=console, show_time=False, show_level=False, show_path=False)` writes only `hello`, apart from padding spaces and the newline.
- With `keywords=["ZEBRA"]`, `render_message(record, "a ZEBRA here")` returns a `Text` with one `"logging.keyword"` span, covering `ZEBRA`.

On a truecolor console with `Console(force_terminal=True)`, logging `"foo 3.141 127.0.0.1 [red]alert[/red]"` with a `Formatter("FORMATTER %(message)s %(asctime)s")` gives output containing `FORMATTER`; the word `red` is in the output when `markup` is off; it is gone with `extra={"markup": True}`; and with `extra={"highlighter": None}` the whole message appears unbroken by escape codes. With `rich_tracebacks=True` on a wide console, `log.exception("message")` after `1 / 0` writes `message`, `ZeroDivisionError` and `division by zero`, and `tracebacks_extra_lines=5` is accepted.

## How to work

- Write your own tests for this behaviour in the repository's test suite under `tests/`, and make sure the whole suite passes: `python -m pytest tests` (run it with the `COLUMNS` environment variable unset).
- Follow the repository's conventions (see `CONTRIBUTING.md`): format with `black`, and add a one-line entry to `CHANGELOG.md` under an `## Unreleased` heading at the top of the file, creating that heading if it is not there. Do not edit `CONTRIBUTORS.md`.
- Keep the change focused on this task.
