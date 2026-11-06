# A `Panel` title and subtitle must carry the panel's background

A `Panel` whose `style` sets a background (for example `style="on blue"`) draws its border and body on that background, but the title and subtitle are drawn without it, so they sit on the terminal's default background. This is a regression: older Rich versions painted the title with the panel background.

Reproduction:

```python
from rich.console import Console
from rich.panel import Panel
from rich.style import Style

console = Console()
console.print(
    Panel(
        "Hello",
        title="[bold white]Title[/bold white]",
        style=Style(color="white", bgcolor="blue"),
    )
)
```

The title should be white on blue; today it is white on the default background.

## Behaviour wanted

Style the title and subtitle like the border they sit in: the panel's `style` combined with its `border_style`, applied *beneath* the title's own style (the way `Text.stylize_before` works), so the title's own colours still win where they are set.

## Interface the acceptance tests rely on

No new public names are required. Output is compared as exact ANSI strings on a console created as `Console(file=io.StringIO(), width=50, height=20, legacy_windows=False, force_terminal=True, color_system="truecolor")`:

- `Panel("Hello, World", style="on blue", title=Text("title", style="red"), subtitle=Text("subtitle", style="magenta bold"))` renders the title as red on blue (SGR parameters `31;44`) and the subtitle as bold magenta on blue (`1;35;44`), where today they are `31` and `1;35`.
- Panels without a panel `style` render exactly as today. For example, with `border_style="blue"`, a red title is still rendered red (`31`), and the border blue (`34`).

## How to work

- Write your own tests for this behaviour in the repository's test suite under `tests/`, and make sure the whole suite passes: `python -m pytest tests` (run it with the `COLUMNS` environment variable unset).
- Follow the repository's conventions (see `CONTRIBUTING.md`): format with `black`, and add a one-line entry to `CHANGELOG.md` under an `## Unreleased` heading at the top of the file, creating that heading if it is not there. Do not edit `CONTRIBUTORS.md`.
- Keep the change focused on this task.
