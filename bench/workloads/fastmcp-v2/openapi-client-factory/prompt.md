# A per-call HTTP client factory for OpenAPI servers

`FastMCP.from_openapi()` and `OpenAPIProvider` are bound to one `httpx2.AsyncClient`, chosen when the server is built. A server that serves many tenants, each with its own upstream credentials, base URL or timeout, has to build one FastMCP server per tenant. The proxy provider already solves the same problem with a client factory: instead of a fixed client it holds a callable that returns the client to use for each request, and the callable reads whatever request state it needs (`get_context()`, `get_http_request()`, the access token). Give the OpenAPI provider the same option, on the server side, without adding anything to the MCP protocol surface.

```python
def tenant_client() -> httpx2.AsyncClient:
    token = get_access_token()
    return clients_by_tenant[token.claims["tenant"]]   # pooled, owned by the app

mcp = FastMCP.from_openapi(openapi_spec=spec, client_factory=tenant_client)
```

## Interface the acceptance tests rely on

```python
ClientFactory = Callable[[], httpx2.AsyncClient | Awaitable[httpx2.AsyncClient]]

### fastmcp.server.providers.openapi.OpenAPIProvider
def __init__(
    self,
    openapi_spec: dict[str, Any],
    client: httpx2.AsyncClient | None = None,
    *,
    client_factory: ClientFactory | None = None,
    ...                                   # the existing keyword arguments, unchanged
): ...

### fastmcp.server.server.FastMCP
@classmethod
def from_openapi(
    cls,
    openapi_spec: dict[str, Any],
    client: httpx2.AsyncClient | None = None,
    ...,                                  # the existing arguments, unchanged
    client_factory: ClientFactory | None = None,   # keyword argument, passed to OpenAPIProvider
    **settings: Any,
) -> Self: ...
```

## Behaviour

### Construction

- `client` and `client_factory` together raise `ValueError`.
- With `client_factory`, no default client is created, so the spec needs no `servers` entry.
- The factory is not called during construction.
- Without `client_factory`, nothing changes: the given client, or the default client built from the spec's first server URL, is used for every request, and the default client is still closed when the provider's lifespan ends.

### Calls

- The factory is called once for every outgoing HTTP request the provider makes: each tool call, each read of a resource, and each read of a resource created from a resource template. It is called when that request is about to be built, inside the MCP request being served, so `fastmcp.server.dependencies.get_context()`, `get_http_request()`, `get_http_headers()` and `get_access_token()` work inside it, as they do inside a tool, and context variables set by the code that called `FastMCP.call_tool()` / `read_resource()` are visible to it.
- It may be a plain function returning the client, or return an awaitable that resolves to it (an `async def` function).
- The request is built and sent with the returned client, exactly as it is today with a fixed client: its `base_url` (or `http://localhost` when it has none), its default headers, its auth flow and its transport all apply.
- If the factory raises, or returns something that is not an `httpx2.AsyncClient`, that one call fails: a tool call raises `fastmcp.exceptions.ToolError` (through `FastMCP.call_tool`) or returns an error result (through a client); a read raises an error. Later calls are not affected.
- The provider never closes a client returned by the factory, not after a call and not when its lifespan ends. The factory's owner manages those clients, which may be shared and pooled.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
