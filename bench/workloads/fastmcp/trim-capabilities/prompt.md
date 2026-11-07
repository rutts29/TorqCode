# Advertise only the capabilities a server actually has

A `FastMCP` server always advertises `tools`, `prompts`, `resources` and `logging` in its capabilities, whatever is registered. A server with one tool still tells clients it has prompts and resources, so a client that builds its interface from the capabilities shows empty sections. Add a setting that makes the advertised capabilities reflect what the server has.

```python
# FASTMCP_TRIM_CAPABILITIES=true
mcp = FastMCP("demo")

@mcp.tool
def add(a: int, b: int) -> int:
    return a + b

# capabilities now list tools, and not prompts, resources or logging
```

## Interface the acceptance tests rely on

A new setting in `fastmcp.settings.Settings`:

```python
trim_capabilities: bool = False     # environment variable FASTMCP_TRIM_CAPABILITIES
```

With the setting off, nothing changes. It is read each time capabilities are computed, not when the server is constructed.

### With the setting on

The capabilities a server advertises, in the `initialize` response and in `server/discover`, are computed from what the server has at that moment:

| capability | advertised when |
|---|---|
| `tools` | the server can supply tools |
| `resources` | the server can supply resources or resource templates |
| `prompts` | the server can supply prompts |
| `logging` | never |

Other capabilities, such as `completions`, `extensions` and `experimental`, are not affected.

What "can supply" means:

- Components registered directly on the server count by kind.
- A mounted server counts for what it can supply, by these same rules, whatever its namespace or `tool_names`.
- A provider added with `add_provider` whose contents cannot be known without asking it, which is any provider other than `FastMCPProvider`, `LocalProvider` or a wrapper of one of those, counts as able to supply everything.
- A server with any transform of its own counts as able to supply tools, because transforms such as `ResourcesAsTools` turn other components into tools.

A capability is a statement about the server when it was computed: a new session sees what has been registered by then.

Requests are not affected. A client that calls `prompts/list` on a server not advertising `prompts` gets an empty list, as it does today, not an error.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
