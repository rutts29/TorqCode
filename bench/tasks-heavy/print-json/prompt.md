# Pretty-print JSON from the console and the top-level package

Programs that use this library often need to show JSON to a person. Today they have to run it through `json.dumps` themselves and print a plain string, which gets wrapped, truncated and has no colour. Add first-class JSON output.

`rich.highlighter.JSONHighlighter` already exists and already knows how to colour JSON. Nothing uses it yet.

## What to build

1. A new module `rich/json.py` with a renderable class `JSON`, so JSON can be printed, logged or put in a table or panel like any other renderable.
2. A method `Console.print_json` that pretty-prints a string of JSON, or any JSON-encodable data.
3. A function `rich.print_json` in the top-level package (and in its `__all__`) that does the same on the global console.
4. `python -m rich.json <path>` pretty-prints a file, and `-` as the path reads standard input. It takes `-i`/`--indent` (default 2).

The output must itself be valid JSON that can be copied and parsed: printing must never wrap it, truncate it or crop it, however long a string or number is and however narrow the console.

## Interface the acceptance tests rely on

```python
# rich/json.py
class JSON:
    def __init__(
        self,
        json: str,
        indent: Union[None, int, str] = 2,
        highlight: bool = True,
        skip_keys: bool = False,
        ensure_ascii: bool = False,
        check_circular: bool = True,
        allow_nan: bool = True,
        default: Optional[Callable[[Any], Any]] = None,
        sort_keys: bool = False,
    ) -> None: ...

    @classmethod
    def from_data(
        cls,
        data: Any,
        indent: Union[None, int, str] = 2,
        highlight: bool = True,
        skip_keys: bool = False,
        ensure_ascii: bool = False,
        check_circular: bool = True,
        allow_nan: bool = True,
        default: Optional[Callable[[Any], Any]] = None,
        sort_keys: bool = False,
    ) -> "JSON": ...
```

- `JSON(json_string, ...)` parses the string and re-encodes it with the given options, so invalid JSON raises the usual `json` error. `JSON.from_data(data, ...)` encodes `data` directly. `skip_keys` maps to `json.dumps(skipkeys=...)`, and the others map to the `json.dumps` argument of the same name.
- Both expose the result as an attribute `text`, a `rich.text.Text` whose plain string is the encoded JSON. Example: `str(JSON.from_data({"date": date}, default=lambda d: d.isoformat()).text)` is `'{\n  "date": "2021-01-01"\n}'` for `date = datetime.date(2021, 1, 1)`.
- The text is highlighted with `JSONHighlighter` when `highlight` is true and is left plain otherwise. It must render without wrapping or overflow handling.

```python
# method of rich.console.Console
def print_json(
    self,
    json: Optional[str] = None,
    *,
    data: Any = None,
    indent: Union[None, int, str] = 2,
    highlight: bool = True,
    skip_keys: bool = False,
    ensure_ascii: bool = False,
    check_circular: bool = True,
    allow_nan: bool = True,
    default: Optional[Callable[[Any], Any]] = None,
    sort_keys: bool = False,
) -> None: ...

# function in rich/__init__.py, same signature without self
def print_json(json=None, *, data=None, indent=2, highlight=True, skip_keys=False,
               ensure_ascii=False, check_circular=True, allow_nan=True, default=None,
               sort_keys=False) -> None: ...
```

- If `json` is `None`, encode `data`. Otherwise `json` must be a `str`; anything else raises `TypeError` with a message that suggests using `data=`.
- `ensure_ascii` defaults to `False`, so `{"foo": "💩"}` keeps the emoji as is.

Exact output on `Console(file=io.StringIO(), color_system="truecolor")`:

| call | what is written |
|---|---|
| `console.print_json('[false, true, null, "foo"]', indent=4)` | `'\x1b[1m[\x1b[0m\n    \x1b[3;91mfalse\x1b[0m,\n    \x1b[3;92mtrue\x1b[0m,\n    \x1b[3;35mnull\x1b[0m,\n    \x1b[32m"foo"\x1b[0m\n\x1b[1m]\x1b[0m\n'` |
| `console.print_json(data=[False, True, None, "foo"], indent=4)` | the same string |
| `console.print_json(data={"foo": "💩"})` | `'\x1b[1m{\x1b[0m\n  \x1b[1;34m"foo"\x1b[0m: \x1b[32m"💩"\x1b[0m\n\x1b[1m}\x1b[0m\n'` |
| `console.print_json(data={"name": "apple", "count": 1}, indent=None)` | `'\x1b[1m{\x1b[0m\x1b[1;34m"name"\x1b[0m: \x1b[32m"apple"\x1b[0m, \x1b[1;34m"count"\x1b[0m: \x1b[1;36m1\x1b[0m\x1b[1m}\x1b[0m\n'` |

On a capture of the default global console (no colour), `rich.print_json('[false, true, null, "foo"]', indent=4)` writes `'[\n    false,\n    true,\n    null,\n    "foo"\n]\n'`. A string of 100 `x` and the integer `int(2e128)` must both appear whole, and `rich.print_json(data=["x" * 100, 2e128], indent=4)` must produce text that `json.loads` turns back into the same list.

## How to work

- Write your own tests for this behaviour in the repository's test suite under `tests/`, and make sure the whole suite passes: `python -m pytest tests` (run it with the `COLUMNS` environment variable unset).
- Follow the repository's conventions (see `CONTRIBUTING.md`): format with `black`, and add a one-line entry to `CHANGELOG.md` under an `## Unreleased` heading at the top of the file, creating that heading if it is not there. Do not edit `CONTRIBUTORS.md`.
- Keep the change focused on this task.
