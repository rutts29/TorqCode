# Tools whose parameters are alternatives

Some tools take one of several identifiers: look a team up by `team_id` or by `club_id`. In Python both become optional, so the generated schema has no required parameters. Clients and models read that as "can be called with nothing", call it with nothing, and the tool fails in its own way. The only fix today is to edit `tool.parameters` by hand after registering. Add a declarative way.

```python
from fastmcp.tools import exactly_one_of, require_one_of

@mcp.tool
@require_one_of("team_id", "club_id")
def lookup_team(team_id: str | None = None, club_id: str | None = None) -> dict: ...
```

## Interface the acceptance tests rely on

Two decorators, exported from `fastmcp.tools`:

```python
def require_one_of(*names: str) -> Callable[[F], F]: ...   # at least one of these must be given
def exactly_one_of(*names: str) -> Callable[[F], F]: ...   # exactly one of these must be given
```

They return the same function object, with the group recorded on it, and they do nothing else at decoration time, apart from raising `ValueError` if given fewer than two names. A function can have several groups, from several decorators, in any combination. They work with `@mcp.tool`, `mcp.tool(fn)`, and `Tool.from_function(fn)`, and must be applied below `@mcp.tool`, directly on the function. They take effect when the tool is created.

### When the tool is created

- If a group names something that is not a parameter of the function, or that is an injected parameter such as `ctx: Context`, raise `ValueError` naming it.
- If a group names a parameter with no default, raise `ValueError` naming it. Such a parameter is always required, so the group would mean nothing.

### The input schema

Each group adds a list of alternatives, one `{"required": [name]}` per name, in the order given:

- `require_one_of` gives `{"anyOf": [...]}`.
- `exactly_one_of` gives `{"oneOf": [...]}`.

With one group, that key goes at the top level of `tool.parameters`, next to `properties`:

```json
{"type": "object", "properties": {...}, "anyOf": [{"required": ["team_id"]}, {"required": ["club_id"]}]}
```

With more than one group, the top level gets `"allOf": [{"anyOf": [...]}, {"oneOf": [...]}]`, with one entry per group, ordered from the decorator closest to the function outward. A tool with no group has an unchanged schema.

### At call time

- A parameter counts as given if it is in the call's arguments and its value is not `None`. An explicit `null` is the same as leaving it out.
- Before the function body runs, every group is checked. If one is not satisfied, the call fails with `fastmcp.exceptions.ValidationError` when called through `server.call_tool` or `tool.run`, and with a tool error for a client. The message names all the parameters of that group. The body does not run.
- A satisfied call behaves as it does today.
- This also holds when the tool is reached through a mounted server.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
