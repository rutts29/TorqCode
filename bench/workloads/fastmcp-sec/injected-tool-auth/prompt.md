# Security report: tools added by `ToolInjectionMiddleware` bypass per-tool authorization

FastMCP tools can carry an authorization rule (`auth=`, for example `require_scopes("admin")`). For a tool registered on the server, the rule decides both whether a client sees the tool in `tools/list` and whether it may call it. `fastmcp.server.middleware.tool_injection.ToolInjectionMiddleware` lets a server add tools through middleware instead. Those injected tools ignore their own `auth` rule entirely.

## What an attacker can do

An authenticated client holding a low-privilege token can discover and execute an injected tool that requires a scope the token does not have. The affected deployment uses `ToolInjectionMiddleware`, gives an injected tool an `auth` rule, and accepts tokens with different privileges.

```python
TOKENS = {
    "read-token": {"client_id": "reader", "scopes": ["read"]},
    "admin-token": {"client_id": "administrator", "scopes": ["read", "admin"]},
}
tool = Tool.from_function(admin_secret, name="admin_secret", auth=require_scopes("admin"))
server = FastMCP("injected", auth=StaticTokenVerifier(TOKENS))
server.add_middleware(ToolInjectionMiddleware([tool]))
```

With `read-token`, `admin_secret` is listed and `call_tool("admin_secret")` returns the secret. The same tool registered with `server.add_tool(tool)` is hidden from that token and refused. Injected tools also skip every other middleware that sits after the injection middleware in the chain, so an `AuthMiddleware` added to the server to guard tool calls never sees calls to an injected tool.

## Correct behaviour

- An injected tool's `auth` rule decides whether it is listed and whether it may be called, exactly as for a registered tool. A refused call never runs the tool.
- Calls to injected tools pass through the server's whole middleware chain, wherever `ToolInjectionMiddleware` sits in it, so `AuthMiddleware` and any other middleware see them as they see calls to registered tools.
- Lookups of a tool by name on the server (`await server.get_tool(name)`) find injected tools, subject to the same `auth` rule.
- An injected tool owns its name: it takes precedence over a registered tool with the same name, and that registered tool is then neither listed nor reachable by that name, even when the injected tool is refused for the caller. When several injection middleware provide the same name, the one added first wins.
- Server and session visibility settings (`enable`/`disable`) and transforms do not apply to injected tools; that is unchanged.
- A call addressed to an App backend tool by its hashed backend name (`hashed_backend_name(...)`) always reaches that backend tool, even if an injected tool has the same local name.
- Legitimate use keeps working: a caller whose token satisfies the rule sees and calls the injected tool, and injected tools without an `auth` rule are listed and callable as before.

## What to do

1. Add a regression test to the repository's test suite that reproduces the flaw through a client, and fails on the current code.
2. Fix it so the test passes, and the rest of the suite still passes.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
