# Mount a server without running its middleware

`FastMCP.mount()` forwards every request for a mounted server's components through that server's own middleware chain. That is right when the child is a self-contained service, but wrong in two common setups: a child whose middleware duplicates the parent's (logging, timing, rate limiting, caching run twice per call), and debugging, where one wants to see the child's components without its middleware in the way. Add a way to mount a server, or wrap it in a `FastMCPProvider`, so that its middleware is skipped while everything else about it still applies.

```python
parent = FastMCP("gateway", middleware=[LoggingMiddleware(), RateLimitingMiddleware()])
parent.mount(billing, namespace="billing", run_middleware=False)

# or, through the provider API
parent.add_provider(FastMCPProvider(billing, run_middleware=False), namespace="billing")
```

## Interface the acceptance tests rely on

```python
### fastmcp.server.server.FastMCP
def mount(
    self,
    server: FastMCP,
    namespace: str | None = None,
    tool_names: dict[str, str] | None = None,
    *,
    run_middleware: bool = True,
) -> None: ...

### fastmcp.server.providers.fastmcp_provider.FastMCPProvider
def __init__(self, server: FastMCP, *, run_middleware: bool = True): ...
run_middleware: bool  # attribute, the value given to the constructor
```

`FastMCPProvider` is also importable from `fastmcp.server.providers`, as today.

## Behaviour

### `run_middleware=True` (the default)

Nothing changes. `mount()` without the argument, `add_provider(server)` with a `FastMCP` server (which wraps it in a `FastMCPProvider`), and `FastMCPProvider(server)` all behave exactly as they do today.

### `run_middleware=False`

For every operation that reaches the mounted server through this mount or provider, the mounted server's own middleware does not run: none of the hooks of any middleware added to it with `middleware=` or `add_middleware()` is called. That covers:

- listing tools, resources, resource templates and prompts;
- calling a tool;
- reading a resource, whether it is a concrete resource or one produced by a resource template;
- rendering a prompt;
- running a component obtained from the provider's `get_tool()`, `get_resource()`, `get_resource_template()` (and the resources it creates) or `get_prompt()`, including when such a tool is wrapped with `Tool.from_tool(...)` and called through the wrapper.

Everything else about the mounted server still applies:

- the parent server's middleware runs, as it does for any request to the parent;
- the mounted server's transforms (its own `add_transform()` ones, `tool_names=` renames and the namespace);
- its visibility rules from `enable()` and `disable()`: a disabled component is not listed and cannot be called;
- per-component authorization (`auth=` on a component): a component whose check fails is not listed and cannot be used;
- its lifespan.

### Several mounts

- The setting belongs to one mount. The same server can be mounted twice, once with `run_middleware=False` and once without; each mount follows its own setting.
- A server mounted inside the mounted server keeps the setting of its own mount. If `child` is mounted on `parent` with `run_middleware=False` and `grandchild` is mounted on `child` with the default, a call through `parent` to a grandchild tool runs `grandchild`'s middleware but not `child`'s.
- Using the mounted server directly, for example with `Client(child)`, always runs its middleware.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
