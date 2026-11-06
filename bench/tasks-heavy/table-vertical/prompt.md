# Vertical alignment of table cells

When one cell in a table row is taller than the others, the shorter cells always sit at the top of the row. Add a way to align cells to the middle or to the bottom of the row, both per column and per cell.

```python
table = Table(show_header=False, box=box.SQUARE)
table.add_column(vertical="middle")
table.add_row("foo", "\n".join(["bar"] * 5))
```

`rich.align.VerticalAlignMethod` already defines the three values, and `rich.align.Align` already has a `vertical` attribute.

## What to build

1. Three classmethods on `rich.segment.Segment` that fit a list of rendered lines to a given height.
2. A `vertical` field on `rich.table.Column`, and a `vertical` parameter on `Table.add_column`, both defaulting to `"top"`.
3. Table rendering that honours them:
   - A cell's alignment is the `vertical` attribute of the cell's renderable if it has a truthy one, such as `Align("Title", vertical="middle")`. Otherwise it is the column's `vertical`.
   - Header cells are always aligned to the bottom, and footer cells are always aligned to the top, whatever the column says.
   - The padding lines added to a cell carry the cell's style combined with the row style, the same style as the rest of the cell, so a row background reaches across the padding.

## Interface the acceptance tests rely on

```python
# classmethods of rich.segment.Segment
@classmethod
def align_top(cls, lines: List[List["Segment"]], width: int, height: int, style: Style, new_lines: bool = False) -> List[List["Segment"]]: ...

@classmethod
def align_bottom(cls, lines: List[List["Segment"]], width: int, height: int, style: Style, new_lines: bool = False) -> List[List["Segment"]]: ...

@classmethod
def align_middle(cls, lines: List[List["Segment"]], width: int, height: int, style: Style, new_lines: bool = False) -> List[List["Segment"]]: ...
```

Semantics of all three:

- `height` is the height wanted, and `width` is the width of the blank lines to add.
- If `height - len(lines)` is zero, return a copy of `lines`.
- Otherwise, truncate `lines` to `height`, then add the missing lines. A blank line is one list holding one segment, `Segment(" " * width, style)`, or with `new_lines=True`, `Segment(" " * width + "\n", style)`.
- `align_top` adds the blanks below, and `align_bottom` above. `align_middle` puts `extra // 2` above and the rest below.

Exact results, with `lines = [[Segment("X")]]`:

- `Segment.align_top(lines, 3, 1, Style()) == lines`, and likewise for the other two.
- `Segment.align_top(lines, 3, 3, Style())` is `[[Segment("X")], [Segment("   ", Style())], [Segment("   ", Style())]]`.
- `Segment.align_middle(lines, 3, 3, Style())` is `[[Segment("   ", Style())], [Segment("X")], [Segment("   ", Style())]]`.
- `Segment.align_bottom(lines, 3, 3, Style())` is `[[Segment("   ", Style())], [Segment("   ", Style())], [Segment("X")]]`.

`Table.add_column` takes `vertical: "VerticalAlignMethod" = "top"` as a keyword argument and stores it in the column. A row can have more cells than declared columns; the extra columns get the defaults.

Exact table output. With `table = Table(show_header=False, box=box.SQUARE)`, `table.add_column(vertical=...)` and `table.add_row("foo", "\n".join(["bar"] * 5))`, printing on a default `Console(_environ={})` gives, for `"top"`, `"middle"` and `"bottom"` in that order:

```
┌─────┬─────┐    ┌─────┬─────┐    ┌─────┬─────┐
│ foo │ bar │    │     │ bar │    │     │ bar │
│     │ bar │    │     │ bar │    │     │ bar │
│     │ bar │    │ foo │ bar │    │     │ bar │
│     │ bar │    │     │ bar │    │     │ bar │
│     │ bar │    │     │ bar │    │ foo │ bar │
└─────┴─────┘    └─────┴─────┘    └─────┴─────┘
```

## How to work

- Write your own tests for this behaviour in the repository's test suite under `tests/`, and make sure the whole suite passes: `python -m pytest tests` (run it with the `COLUMNS` environment variable unset).
- Follow the repository's conventions (see `CONTRIBUTING.md`): format with `black`, and add a one-line entry to `CHANGELOG.md` under an `## Unreleased` heading at the top of the file, creating that heading if it is not there. Do not edit `CONTRIBUTORS.md`.
- Keep the change focused on this task.
