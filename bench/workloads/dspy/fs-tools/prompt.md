# Sandboxed file and shell tools for agents

Anyone building a coding or research agent with `dspy.ReAct` writes the same tools again: find files, search them, read a slice, write a result, run a few safe commands. Writing them safely is the hard part: a model must not be able to read `/etc/passwd` or follow a symlink out of its project. Add a ready-made set, confined to one directory.

```python
from dspy.utils import make_file_tools

tools = make_file_tools("./workspace", allow_write=True, commands=["ls", "wc"])
agent = dspy.ReAct("question -> answer", tools=tools)
```

## What to build

A new module `dspy/utils/file_tools.py`, with `make_file_tools` also exported from `dspy/utils/__init__.py`. Use only the standard library, and run commands without a shell.

## Interface the acceptance tests rely on

```python
class FileToolError(ValueError): ...

def make_file_tools(
    root: str | os.PathLike,
    *,
    allow_write: bool = False,
    commands: Sequence[str] = (),
    timeout: float = 10.0,
    max_output_chars: int = 20_000,
) -> list[dspy.Tool]: ...
```

`make_file_tools` raises `FileToolError` if `root` is not an existing directory. It returns `dspy.Tool` objects named `glob_search`, `grep_search` and `read_file`, plus `write_to_file` only if `allow_write` is true, plus `run_command` only if `commands` is not empty. Each tool has a description and typed arguments, so a model can call it.

### The sandbox

Every `path` argument is relative to `root`; an absolute path is accepted only if it is inside `root`. A path that leads outside `root`, whether by `..`, by an absolute path or through a symlink, raises `FileToolError` from the tool, and nothing is read or written. A symlink that stays inside `root` is fine. Paths returned by tools are relative to `root`, with `/` separators.

### `glob_search(pattern: str, path: str = ".") -> list[str]`

The files under `path` matching the glob `pattern`, where `**` crosses directories. Newest modification time first; files with the same time are in path order. Directories are not listed, nor are matches whose real location is outside `root`.

### `grep_search(pattern: str, path: str = ".", include: str | None = None, output_mode: str = "content") -> list[str] | dict[str, int]`

Searches files under `path`, or the one file `path` names, for the regular expression `pattern`, in path order. `include` is a glob matched against the file's base name. Files that are not valid UTF-8 are skipped.

- `output_mode="content"`: a list of strings `"<path>:<line number>:<line>"`, line numbers from 1, without the newline.
- `output_mode="files"`: a list of the paths with at least one match.
- `output_mode="count"`: a dictionary from path to number of matching lines, only for paths with a match.

An invalid regular expression or an unknown `output_mode` raises `FileToolError`. If the search runs longer than `timeout` seconds it raises `FileToolError`.

### `read_file(path: str, offset: int = 1, limit: int | None = None) -> str`

The text of the file, starting at 1-based line `offset`, at most `limit` lines, with line endings kept. A missing file, a directory, or a file that is not valid UTF-8 raises `FileToolError`. So does an `offset` below 1. If the result is longer than `max_output_chars` it is cut to that many characters and followed by `\n[truncated]`.

### `write_to_file(path: str, content: str) -> str`

Writes `content` as UTF-8, creating parent directories and replacing any existing file. Returns `Wrote <n> characters to <path>`. Writing to a directory raises `FileToolError`.

### `run_command(command: str) -> str`

Splits `command` with `shlex` and runs it directly, with `root` as the working directory.

- The first word must be one of `commands`, otherwise `FileToolError`.
- A word that is exactly one of `|`, `||`, `&`, `&&`, `;`, `>`, `>>`, `<` raises `FileToolError`. Nothing is run.
- A word that does not begin with `-` and looks like a path (it contains `/`, is `..`, or names something that exists in `root`, such as a symlink) must stay inside `root` under the sandbox rule above, otherwise `FileToolError`.
- It returns standard output followed by standard error, cut to `max_output_chars` as in `read_file`. A non-zero exit status adds a final line `exit status <n>` instead of raising.
- If it runs longer than `timeout` seconds, the process is killed and `FileToolError` is raised.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
