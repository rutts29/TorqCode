# Case-insensitive choices for `Prompt`

`Prompt.ask(..., choices=[...])` only accepts a response that matches one of the choices exactly, including case. Users want to accept `"paul"` as well as `"Paul"` without listing every spelling.

## Behaviour wanted

Add an option that makes choice matching ignore case:

```python
from rich.prompt import Prompt

name = Prompt.ask(
    "Enter your name",
    choices=["Paul", "Jessica", "Duncan"],
    default="Paul",
    case_sensitive=False,
)
```

Now `paul`, `PAUL` and `Paul` are all accepted, and the value returned is `"Paul"`: the choice as spelled in `choices`, not as typed. The default stays case-sensitive, so existing code behaves exactly as before.

## Interface the acceptance tests rely on

- A new keyword parameter `case_sensitive: bool = True` on `PromptBase.__init__` and on the `PromptBase.ask` classmethod (on every one of its `@overload` signatures and on the implementation), placed after `choices`. Store it as the attribute `self.case_sensitive` and document it in the docstrings next to `choices`.
- With `case_sensitive=False`, a response matches a choice when they are equal ignoring case (after the whitespace stripping that already happens), and the returned value is the matching entry from `choices`.
- The prompt text and messages do not change. Choices are shown as given (for example `[foo/bar]`), and an invalid response prints `Please select one of the available options` and asks again. For example, with `choices=["foo", "bar"]`, `default="baz"`, `case_sensitive=False` and the input lines `egg` then `FoO`, `Prompt.ask("what is your name", ...)` returns `"foo"`, and the console shows exactly `what is your name [foo/bar] (baz): Please select one of the available options\nwhat is your name [foo/bar] (baz): `.
- Input can be supplied in tests through the existing `stream` argument of `Prompt.ask`.

Also document the option in `docs/source/prompt.rst`, and add a case-insensitive example to the demo in the module's `if __name__ == "__main__":` block.

## How to work

- Write your own tests for this behaviour in the repository's test suite under `tests/`, and make sure the whole suite passes: `python -m pytest tests` (run it with the `COLUMNS` environment variable unset).
- Follow the repository's conventions (see `CONTRIBUTING.md`): format with `black`, and add a one-line entry to `CHANGELOG.md` under an `## Unreleased` heading at the top of the file, creating that heading if it is not there. Do not edit `CONTRIBUTORS.md`.
- Keep the change focused on this task.
