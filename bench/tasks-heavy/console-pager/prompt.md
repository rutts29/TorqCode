# Page console output through the system pager

A program that prints a long report through a `Console` has no way to let the user scroll it: everything goes straight to the terminal. Add a way to send everything printed inside a `with` block to a pager, such as `less`, when the block ends.

```python
console = Console()
with console.pager():
    console.print(make_a_long_report())
```

## What to build

A new module `rich/pager.py`, and a `Console.pager()` method that returns a context manager.

Rules for the context manager:

- On entering the block, the console starts buffering, the same way it buffers for other buffered operations, so nothing printed inside the block reaches the output file. Blocks nest correctly with the console's existing buffering.
- On leaving the block normally, the buffered segments are rendered to one string and handed to the pager, and the buffer is emptied.
- If the block raises, the pager is not shown, and the exception propagates.
- Most system pagers cannot show colour, so by default styles are stripped from the output, and links go with them. With `styles=True` the styles are kept. With `styles=True` and `links=False`, links are stripped and the other styles are kept. With `styles=True` and `links=True`, both are kept.
- The console's buffer state must be restored afterwards in every case, and printing after the block goes to the output file as usual.

The lock that protects the console's buffer must be held while the buffer is read and cleared, and it must not be held while the pager runs: the pager can block on the user for as long as they like.

## Interface the acceptance tests rely on

```python
# rich/pager.py
class Pager(ABC):
    """Base class for a pager."""

    @abstractmethod
    def show(self, content: str) -> None:
        """Show content in pager."""


class SystemPager(Pager):
    """Uses the pager installed on the system."""

    def _pager(self, content: str) -> Any:
        ...  # calls pydoc.pager(content)

    def show(self, content: str) -> None:
        self._pager(content)  # must go through self._pager


# rich/console.py
class PagerContext:
    def __init__(self, console, pager=None, styles=False, links=False): ...  # pager None means SystemPager()

class Console:
    def pager(self, pager: Optional[Pager] = None, styles: bool = False, links: bool = False) -> PagerContext: ...
```

`SystemPager.show` has to call `self._pager(content)`, because replacing `_pager` on an instance is the way to intercept what would be shown.

Exact behaviour on `console = Console(_environ={})`, with a `pager = SystemPager()` whose `_pager` is replaced by a function that records its argument:

- `with console.pager(pager): console.print("[bold]Hello World")` shows exactly `"Hello World\n"`.
- `with console.pager(pager, styles=True, links=False): console.print("[bold link https:/example.org]Hello World")` shows exactly `"Hello World\n"`.

## How to work

- Write your own tests for this behaviour in the repository's test suite under `tests/`, and make sure the whole suite passes: `python -m pytest tests` (run it with the `COLUMNS` environment variable unset).
- Follow the repository's conventions (see `CONTRIBUTING.md`): format with `black`, and add a one-line entry to `CHANGELOG.md` under an `## Unreleased` heading at the top of the file, creating that heading if it is not there. Do not edit `CONTRIBUTORS.md`.
- Keep the change focused on this task.
