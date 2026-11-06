# Interactive prompts with validation

`Console.input` reads one line and returns a string. Every program then writes the same loop around it: show the prompt, read, validate, complain, ask again. Add a small framework for this, with a subclass for each common type of answer.

```python
from rich.prompt import Confirm, IntPrompt, Prompt

name = Prompt.ask("Enter your name", default="Paul Atreides")
pet = Prompt.ask("Enter your pet", choices=["cat", "dog"], default="dog")
age = IntPrompt.ask("How old are you")
if Confirm.ask("Continue", default=True):
    run()
```

## What to build

A new module `rich/prompt.py`. The styles `prompt`, `prompt.choices`, `prompt.default`, `prompt.invalid` and `prompt.invalid.choice` are already defined in `rich/default_styles.py`, and nothing uses them yet. `python -m rich.prompt` should run a short demo.

## Interface the acceptance tests rely on

```python
class PromptError(Exception): ...            # base class for prompt errors

class InvalidResponse(PromptError):          # raise inside process_response to ask again
    def __init__(self, message: TextType) -> None: ...
    def __rich__(self) -> TextType: ...      # returns message

class PromptBase(Generic[PromptType]):
    response_type: type = str
    validate_error_message = "[prompt.invalid]Please enter a valid value"
    illegal_choice_message = "[prompt.invalid.choice]Please select one of the available options"
    prompt_suffix = ": "
    choices: Optional[List[str]] = None

    def __init__(self, prompt: TextType = "", *, console: Optional[Console] = None, password: bool = False,
                 choices: Optional[List[str]] = None, case_sensitive: bool = True,
                 show_default: bool = True, show_choices: bool = True) -> None: ...

    @classmethod
    def ask(cls, prompt: TextType = "", *, console: Optional[Console] = None, password: bool = False,
            choices: Optional[List[str]] = None, case_sensitive: bool = True, show_default: bool = True,
            show_choices: bool = True, default: Any = ..., stream: Optional[TextIO] = None) -> Any: ...

    def render_default(self, default) -> Text: ...       # Text(f"({default})", "prompt.default")
    def make_prompt(self, default) -> Text: ...
    @classmethod
    def get_input(cls, console: Console, prompt: TextType, password: bool, stream: Optional[TextIO] = None) -> str: ...
    def check_choice(self, value: str) -> bool: ...
    def process_response(self, value: str) -> PromptType: ...
    def on_validate_error(self, value: str, error: InvalidResponse) -> None: ...
    def pre_prompt(self) -> None: ...                    # hook, does nothing by default
    def __call__(self, *, default: Any = ..., stream: Optional[TextIO] = None) -> Any: ...

class Prompt(PromptBase[str]): ...
class IntPrompt(PromptBase[int]): ...        # message: "[prompt.invalid]Please enter a valid integer number"
class FloatPrompt(PromptBase[float]): ...    # message: "[prompt.invalid]Please enter a number"
class Confirm(PromptBase[bool]): ...         # message: "[prompt.invalid]Please enter Y or N"; choices ["y", "n"]
```

Behaviour:

- The default is `...` (Ellipsis) when there is none, since `None` is a valid default. `ask` builds an instance with its arguments and calls it with `default` and `stream`.
- A `str` prompt is parsed as console markup with the style `prompt`. A `Text` prompt is used as is.
- The prompt text is made from the prompt, then a space and `[a/b]` in style `prompt.choices` if `show_choices` and there are choices, then a space and the rendered default if `show_default` and a default was given that is a `str` or an instance of `response_type`, then `prompt_suffix`. The result must not end with a newline.
- The loop: call `pre_prompt`, make the prompt, read through `get_input` (which calls `Console.input` with `password` and `stream`). If the value is the empty string and there is a default, return the default without validating it. Otherwise call `process_response`. If that raises `InvalidResponse`, call `on_validate_error` and loop.
- `process_response` strips the value and converts it with `response_type`. A `ValueError` becomes `InvalidResponse(validate_error_message)`. If there are choices and `check_choice` fails, it raises `InvalidResponse(illegal_choice_message)`.
- `case_sensitive=False`: a choice matches regardless of case, and the value returned is the choice as it was declared, not as it was typed. Typing `FoO` with choices `["foo", "bar"]` returns `"foo"`.
- `on_validate_error` prints the error on the prompt's console, as markup even if the console has `markup=False`, so the style tags in the messages never show as text.
- `Confirm`: its default renders as `(y)` for a true value and `(n)` for a false one, with style `prompt.default`. `process_response` strips and lower-cases the value, raises `InvalidResponse(validate_error_message)` unless it is one of the choices, and returns `value == "y"`. `"NO"` is not a valid answer.

Exact output, on `console = Console(file=io.StringIO())`, reading from `stream=io.StringIO(INPUT)`:

| call | input | returns | what is written to the console |
|---|---|---|---|
| `Prompt.ask("what is your name", console=console, choices=["foo", "bar"], default="baz", stream=...)` | `"egg\nfoo"` | `"foo"` | `"what is your name [foo/bar] (baz): Please select one of the available options\nwhat is your name [foo/bar] (baz): "` |
| same with `case_sensitive=False` | `"egg\nFoO"` | `"foo"` | the same text |
| `Prompt.ask("what is your name", console=console, default="Will", stream=...)` | `""` | `"Will"` | `"what is your name (Will): "` |
| `IntPrompt.ask("Enter a number", console=console, stream=...)` | `"foo\n100"` | `100` | `"Enter a number: Please enter a valid integer number\nEnter a number: "` |
| `Confirm.ask("continue", console=console, stream=...)` | `"foo\nNO\nn"` | `False` | `"continue [y/n]: Please enter Y or N\ncontinue [y/n]: Please enter Y or N\ncontinue [y/n]: "` |
| same | `"foo\nNO\ny"` | `True` | the same text |
| `Confirm.ask("continue", console=console, stream=..., default=True)` | `"foo\nNO\ny"` | `True` | `"continue [y/n] (y): Please enter Y or N\ncontinue [y/n] (y): Please enter Y or N\ncontinue [y/n] (y): "` |

The last row must also come out the same on `Console(file=io.StringIO(), markup=False)`.

## How to work

- Write your own tests for this behaviour in the repository's test suite under `tests/`, and make sure the whole suite passes: `python -m pytest tests` (run it with the `COLUMNS` environment variable unset).
- Follow the repository's conventions (see `CONTRIBUTING.md`): format with `black`, and add a one-line entry to `CHANGELOG.md` under an `## Unreleased` heading at the top of the file, creating that heading if it is not there. Do not edit `CONTRIBUTORS.md`.
- Keep the change focused on this task.
