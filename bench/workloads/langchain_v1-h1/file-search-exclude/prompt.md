# Keep file search out of vendored trees, and bounded

`FilesystemFileSearchMiddleware` gives an agent `glob_search` and `grep_search` over a directory. On a real project, both tools spend most of their output on files the agent should never look at: `node_modules/`, `.venv/`, build output, lock files. One `grep_search("import")` on a JavaScript project returns tens of thousands of lines, and the whole result goes into the next model call. There is no way to keep those trees out, and no limit on how much a single search returns.

Add both.

```python
FilesystemFileSearchMiddleware(
    root_path="/workspace",
    exclude=["node_modules", ".venv", "*.lock", "build/*"],
    max_results=200,
)
```

## What to build

Two constructor options on `FilesystemFileSearchMiddleware` in `langchain/agents/middleware/file_search.py`, applied by both tools, whether or not ripgrep is used.

## Interface the acceptance tests rely on

```python
class FilesystemFileSearchMiddleware(AgentMiddleware):
    def __init__(
        self,
        *,
        root_path: str,
        use_ripgrep: bool = True,
        max_file_size_mb: int = 10,
        exclude: Sequence[str] = (),
        max_results: int | None = None,
    ) -> None: ...
```

### `exclude`

A file is excluded if its path relative to `root_path` (with `/` separators and no leading `/`, for example `src/app/main.py`) matches any pattern:

- A pattern with no `/` matches if **any single component** of that path matches it with `fnmatch.fnmatchcase`. So `node_modules` excludes every file under any `node_modules` directory, and `*.lock` excludes every file whose name ends in `.lock`.
- A pattern containing `/` matches if `fnmatch.fnmatchcase(relative_path, pattern)` is true for the **whole** relative path. As in `fnmatch`, `*` also matches `/`, so `build/*` excludes everything below `build/` at the root.

Excluded files never appear in `glob_search` results and are never searched by `grep_search`, in any output mode. The constructor raises `ValueError` for a pattern that is empty, starts with `/`, or has a `..` component.

### `max_results`

`None` (the default) means no limit. Otherwise it must be at least 1, or the constructor raises `ValueError`. When a tool would return more than `max_results` entries, it returns only the first `max_results` and then one more line:

```
... 7 more results truncated
```

where the number is how many entries were left out. An entry is a line of the result as the tool already formats it: a path for `glob_search` and for `grep_search` in `files_with_matches` mode, a `path:count` line in `count` mode, a `path:line:content` line in `content` mode. The order of the entries does not change; truncation keeps the first ones. The `No files found` and `No matches found` results are unchanged.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- The package is `libs/langchain_v1`. Run tests from that directory with `uv run --no-sync pytest <test files>`. Do not use `make test`: it starts Docker services.
- Write your own tests under `libs/langchain_v1/tests/unit_tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
