# Security report: component manager routes skip the server's authentication

`fastmcp.contrib.component_manager.set_up_component_manager(server, path="/", required_scopes=None)` adds HTTP routes that enable and disable a server's tools, resources (and templates) and prompts:

```
POST /tools/{name}/enable      POST /tools/{name}/disable
POST /resources/{uri}/enable   POST /resources/{uri}/disable
POST /prompts/{name}/enable    POST /prompts/{name}/disable
```

With the default `required_scopes=None`, the routes are attached without any authentication, even when the server has an auth provider (`FastMCP(..., auth=...)`) and its MCP endpoint rejects unauthenticated requests. The function's own docstring says the opposite.

## What an attacker can do

An unauthenticated caller with network access to a server that calls `set_up_component_manager(server)` without scopes can toggle the enabled state of any tool, resource or prompt:

```
$ curl -X POST http://127.0.0.1:8000/mcp/ ...            -> 401
$ curl -X POST http://127.0.0.1:8000/tools/admin_tool/disable
{"message":"Disabled tool: admin_tool"} 200
```

Repeated disables remove components from the server; enables bring back components the operator disabled. The same holds for a server mounted into an authenticated parent: the child's routes are served by the parent's HTTP app without the parent's authentication.

## Correct behaviour

- The routes require the same authentication as the MCP endpoint of the HTTP app that serves them: the auth provider of `server.http_app()`, of `create_streamable_http_app(..., auth=...)` / `create_sse_app(..., auth=...)` (`fastmcp.server.http`), or, for a mounted server, of the parent that serves the routes. An auth provider assigned to the server after `set_up_component_manager` was called still applies. A request without a valid token for that provider is answered `401` and changes nothing; a token the provider rejects (including one missing a scope the provider itself requires) is `401` as well.
- `required_scopes` is added on top of the scopes the provider requires: a valid token lacking one of them is answered `403` and changes nothing. `required_scopes=[]` means "a valid token, no extra scopes". On a server with no auth provider, routes with `required_scopes` (including `[]`) reject every request with `401`.
- A server with no auth provider and no `required_scopes` keeps open routes, like its MCP endpoint.
- Legitimate use keeps working: a request with a valid token (and the extra scopes, if any) changes the component's state and is answered `200`, and custom routes registered with `@server.custom_route(...)` after the component manager are served normally.

## What to do

1. Add a regression test to the repository's test suite that reproduces the flaw against the server's HTTP app, and fails on the current code.
2. Fix it so the test passes, and the rest of the suite still passes.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
