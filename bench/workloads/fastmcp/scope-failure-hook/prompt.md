# Customise the response when a token lacks a required scope

When `AuthMiddleware` finds that a token is missing scopes, it raises an `InsufficientScopeError` with a fixed message and the unmet scopes. An application has no say: it cannot word the message for its users, or ask for a wider set of scopes than the bare shortfall, such as a whole role's scopes so that the client does not have to step up twice. It also has to format the RFC 6750 challenge by hand if it wants to send one.

```python
def on_insufficient_scope(error: InsufficientScopeError, ctx: AuthContext):
    return InsufficientScopeError(
        ["tasks:read", "tasks:write"],
        message=f"{ctx.component.name} needs the tasks role",
    )

mcp = FastMCP(middleware=[AuthMiddleware(auth=require_scopes("tasks:read"), on_insufficient_scope=on_insufficient_scope)])
```

## Interface the acceptance tests rely on

```python
# fastmcp.server.middleware.authorization
class AuthMiddleware(Middleware):
    def __init__(
        self,
        auth: AuthCheck | list[AuthCheck],
        *,
        on_insufficient_scope: InsufficientScopeHandler | None = None,
    ) -> None: ...

# fastmcp.exceptions
class InsufficientScopeError(AuthorizationError):
    def www_authenticate(self, realm: str | None = None) -> str: ...
```

`InsufficientScopeHandler` is a type alias, exported from `fastmcp.server.middleware.authorization`, for a callable taking `(error: InsufficientScopeError, ctx: AuthContext)` and returning `InsufficientScopeError | None`, or an awaitable of that.

### The handler

- It runs wherever `AuthMiddleware` is about to raise an `InsufficientScopeError`: on a tool call, a resource read, and a prompt get. `error` is the error it was about to raise, with `required_scopes` already computed as today. `ctx` is the `AuthContext` for that request, so `ctx.component` is the tool, resource or prompt, and `ctx.token` is the token.
- It may be a plain function or an async function.
- If it returns an `InsufficientScopeError`, that error is raised instead.
- If it returns `None`, the original error is raised.
- If it returns anything else, `TypeError` is raised.
- If it raises, that exception propagates to the caller as it would from the middleware itself. That is how an application turns the failure into a different error.
- It is called exactly once per denied request.
- It is not called when the request is allowed, when access is denied for a reason other than missing scopes (such as a failed role check, which raises a plain `AuthorizationError`), or when there is no token.
- It is not called while filtering `list` responses, which drop what the token cannot see and raise nothing.

### `InsufficientScopeError.www_authenticate(realm=None)`

Returns the value of an RFC 6750 `WWW-Authenticate` header for this error:

```
Bearer error="insufficient_scope", scope="tasks:read tasks:write", error_description="the message"
```

- `scope` is `required_scopes` joined by single spaces, in their order. The parameter is left out if `required_scopes` is empty.
- With a `realm`, it comes first: `Bearer realm="api", error="insufficient_scope", ...`.
- `error_description` is `str(error)`. Inside any quoted value, a backslash becomes `\\\\` and a double quote becomes `\\"`.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
