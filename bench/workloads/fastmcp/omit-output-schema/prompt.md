# A server-wide switch to leave out tool output schemas

FastMCP generates an `outputSchema` for every tool it can. Some MCP clients cannot handle that field and disable the tool. The only workaround today is `output_schema=None` on every `@mcp.tool`, which is easy to forget and impossible for tools that come from a mounted server. Add a server-wide switch.

```python
mcp = FastMCP("demo", omit_output_schema=True)
# or, for every server in the process, FASTMCP_OMIT_OUTPUT_SCHEMA=true
```

## Interface the acceptance tests rely on

```python
class FastMCP:
    def __init__(self, ..., omit_output_schema: bool | None = None, ...): ...  # keyword argument
    omit_output_schema: bool   # attribute: the value in effect
```

A new setting in `fastmcp.settings.Settings`:

```python
omit_output_schema: bool = False     # environment variable FASTMCP_OMIT_OUTPUT_SCHEMA
```

### Rules

- `omit_output_schema=None` means "use `fastmcp.settings.omit_output_schema`", read when the server is constructed. `True` or `False` overrides the setting. With the option off, nothing changes.
- With the option on, the server serves every tool as if it had been declared with `output_schema=None`. That holds whatever the tool's source: local tools, tools with an explicitly given `output_schema`, tools from `add_provider`, and tools from mounted servers.
  - `tools/list` has no `outputSchema` for any tool. `await server.list_tools()` and `await server.get_tool(name)` return tools whose `output_schema` is `None`.
  - A local tool's call result follows the existing rules for a tool with no output schema: a `dict` return value still has structured content, and any other return value has text content and no structured content. Nothing is wrapped in `{"result": ...}`.
- The option belongs to the server it is set on. A parent with the option on hides the schemas of a mounted child's tools from the parent's own clients, and the child, if served directly, still has them. A child with the option on and a parent with it off: through the parent, those tools have no schema, because the child already serves them without one.

### Doing the same for one transformed tool

`Tool.from_tool` and `TransformedTool.from_tool` currently take `output_schema` as a schema, `None`, or left unset to inherit. Passing `None` only removes the schema: a `dict` return value still has structured content. Add a stronger form:

```python
Tool.from_tool(parent, name="t", output_schema=False)
```

`output_schema=False` means the transformed tool has `output_schema` `None` and its call results never have structured content, only their content and meta, even when the return value is a `dict`. This form is for a single transformed tool. It does not apply to the server-wide switch above.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
