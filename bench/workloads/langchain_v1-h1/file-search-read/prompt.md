# Read what the file search found

`FilesystemFileSearchMiddleware` lets an agent find files with `glob_search` and `grep_search`, but gives it no way to read one. After a search, the agent knows that `/src/billing/invoice.py` matches, and nothing more. In a deployment without a shell tool, the agent can only run more and more `grep_search` calls in `content` mode to rebuild the file a few lines at a time. When a file is long, the agent also needs to read just a window of it, because a whole 5,000-line file goes into every later model call.

Add a third tool that reads a file under the same root, a window of lines at a time, with the same path rules as the search tools.

## What to build

A `read_file` tool registered by `FilesystemFileSearchMiddleware` in `langchain/agents/middleware/file_search.py`, next to the two search tools, exposed as `self.read_file` like they are, and included in the middleware's `tools`.

## Interface the acceptance tests rely on

```python
mw = FilesystemFileSearchMiddleware(root_path="/workspace")
mw.read_file          # a BaseTool named "read_file"
mw.tools              # [glob_search, grep_search, read_file], in this order

mw.read_file.invoke({"path": "/src/app.py", "offset": 1, "limit": 200})  # -> str
```

`read_file(path: str, offset: int = 1, limit: int = 200) -> str`

- `path` is a virtual path, as the search tools return it: `/src/app.py`. A missing leading `/` is accepted (`src/app.py` is the same file).
- `offset` is the 1-based number of the first line to return. `limit` is the most lines to return.

### The result

Each returned line is formatted as `f"{number:>6}\t{text}"`: the line number right-aligned in six characters, a tab, then the line's text without its line ending. Lines are joined with `\n`.

A line longer than 2000 characters is cut to its first 2000 characters followed by ` ... [line truncated]` (a space, three dots, a space, then `[line truncated]`).

If the file has more lines after the last one returned, one more line follows:

```
... 120 more lines (use offset=201)
```

with the number of lines left after the window and the offset that continues from it.

An empty file returns the empty string `""`.

### Errors

These come back as the tool's result string; the tool does not raise. `{path}` is the `path` argument exactly as given.

| situation | result |
|---|---|
| `offset` or `limit` is less than 1 | `Invalid range: offset and limit must be at least 1` |
| the path does not exist, uses `..` or `~`, or leads outside `root_path` (including through a symlink) | `File not found: {path}` |
| the path is a directory under the root | `Is a directory: {path}` |
| the file is larger than `max_file_size_mb` | `File too large: {path}` |
| the file is not valid UTF-8 text | `Cannot read binary file: {path}` |
| `offset` is past the last line of a non-empty file | `Offset {offset} is past the end of {path} ({total} lines)` |

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- The package is `libs/langchain_v1`. Run tests from that directory with `uv run --no-sync pytest <test files>`. Do not use `make test`: it starts Docker services.
- Write your own tests under `libs/langchain_v1/tests/unit_tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
