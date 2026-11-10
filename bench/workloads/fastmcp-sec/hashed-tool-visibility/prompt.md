# Security report: hidden app tools stay callable by their hashed name

Operators hide tools with FastMCP's visibility controls (`server.disable(...)`, `server.enable(..., only=True)`, the same calls on a provider, per-session `ctx.disable_components(...)`, and transforms that filter or refuse tools). For a backend tool of a `FastMCPApp`, those controls only hide the tool's listed name. The same tool stays executable through its hashed backend name, the `<hash>_<local_name>` address that App UIs use (`fastmcp.server.providers.addressing.hashed_backend_name(app_name, tool_name)` computes it).

## What an attacker can do

Any MCP client that can reach the server can run a `FastMCPApp` backend operation the operator disabled or excluded, if it knows or guesses the app and tool names. Reproduction:

```python
app = FastMCPApp("payments")
executed = []

@app.tool(model=True)
def approve(amount: int) -> str:
    executed.append(amount)
    return f"approved {amount}"

server = FastMCP("demo")
server.add_provider(app)
server.enable(names={"public"}, only=True)

async with Client(server) as client:
    await client.list_tools()                                   # []
    await client.call_tool("approve", {"amount": 42}, raise_on_error=False)   # error: unknown tool
    await client.call_tool(hashed_backend_name("payments", "approve"),
                           {"amount": 42}, raise_on_error=False)              # "approved 42"
```

`server.disable(names={"approve"})` gives the same result. A `FastMCPApp` mounted into another server reaches the same path in its child server. An explicit `auth=` check on the tool is still enforced; this report is about visibility, not `auth=`.

## Correct behaviour

A call by hashed backend name must be decided exactly as a call by the name the tool is listed under at that server: if a call by the listed name would not find the tool, a call by its hash fails the same way and the tool body never runs. This covers:

- server-level and provider-level `disable`/`enable(..., only=True)`, by name or by tag;
- a disable or allowlist on a mounted child server, called through the parent;
- transforms (server-level, provider-level, mounted-child-level, or over a proxy) that drop the tool from listing or refuse to resolve it, including when the tool has been namespaced and the transform names it by its namespaced name;
- per-session visibility changes (`ctx.disable_components(...)`), which apply from that point on in that session.

Legitimate hashed calls keep working: a visible app tool is callable by its hash, including after it was renamed by a `ToolTransform`, a namespace, or `mount(..., tool_names=...)`, and through a mount; the hash identifies the tool regardless of the name it is listed under.

## What to do

1. Add a regression test to the repository's test suite that reproduces the flaw through a client call, and fails on the current code.
2. Fix the server so the test passes, and the rest of the suite still passes.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
