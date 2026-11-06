# A print style must not bleed onto the next line when soft_wrap=True

When `Console.print` is called with a `style` that sets a background and `soft_wrap=True`, the style is also applied to the line break at the end of the output. The ANSI reset is written after the `\n` instead of before it, so the background colour carries over onto the following line when the terminal scrolls. With `soft_wrap=False` the output is correct.

Reproduction:

```python
from rich.console import Console

console = Console(color_system="standard", width=80, force_terminal=True)
with console.capture() as capture:
    console.print("soft wrap is on", style="blue on white", soft_wrap=True)
    console.print("Next line")
print(repr(capture.get()))
```

Today this prints `'\x1b[34;47msoft wrap is on\x1b[0m\x1b[34;47m\n\x1b[0mNext line\n'`. It must print `'\x1b[34;47msoft wrap is on\x1b[0m\nNext line\n'`: when `soft_wrap=True`, the print style is applied to the content of each line but never to the line breaks.

## Interface the acceptance tests rely on

Add a classmethod to `rich.segment.Segment`, and use it in the fix:

```python
@classmethod
def split_lines_terminator(
    cls, segments: Iterable["Segment"]
) -> Iterable[Tuple[List["Segment"], bool]]:
```

It splits a sequence of segments into lines at `"\n"` characters, like the existing `Segment.split_lines`, but yields `(line, new_line)` pairs: `line` is the list of segments on that line (without the newline) and `new_line` is `True` if that line was terminated by a newline. Pieces of text that become empty after splitting are not emitted as segments, a final empty line is not yielded, and control segments are never split. Examples:

- `list(Segment.split_lines_terminator([Segment("Hello\nWorld")]))` is `[([Segment("Hello")], True), ([Segment("World")], False)]`
- `list(Segment.split_lines_terminator([Segment("Hello")]))` is `[([Segment("Hello")], False)]`

Give it a docstring in the style of the surrounding methods.

## How to work

- Write your own tests for this behaviour in the repository's test suite under `tests/`, and make sure the whole suite passes: `python -m pytest tests` (run it with the `COLUMNS` environment variable unset).
- Follow the repository's conventions (see `CONTRIBUTING.md`): format with `black`, and add a one-line entry to `CHANGELOG.md` under an `## Unreleased` heading at the top of the file, creating that heading if it is not there. Do not edit `CONTRIBUTORS.md`.
- Keep the change focused on this task.
