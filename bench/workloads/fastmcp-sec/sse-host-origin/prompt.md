# Security report: `host_origin_protection` is silently ignored on the SSE transport

FastMCP can validate the `Host` and `Origin` headers of HTTP requests, which is what defends a server bound to localhost against DNS rebinding and against requests made by web pages in the user's browser. The protection is configured with `host_origin_protection` (`True`, `False` or `"auto"`), `allowed_hosts` and `allowed_origins`, as arguments to `FastMCP.http_app(...)`, `run_http_async(...)` and `run(...)`, or through the settings `FASTMCP_HTTP_HOST_ORIGIN_PROTECTION`, `FASTMCP_HTTP_ALLOWED_HOSTS` and `FASTMCP_HTTP_ALLOWED_ORIGINS` (`fastmcp.settings.http_host_origin_protection`, `http_allowed_hosts`, `http_allowed_origins`).

On the Streamable HTTP transport (`transport="http"` or `"streamable-http"`) these options install a request guard. On the legacy SSE transport (`transport="sse"`) they are accepted and silently dropped: no guard is installed, and no warning or error is raised.

```python
mcp = FastMCP("demo")
for transport in ("http", "streamable-http", "sse"):
    app = mcp.http_app(transport=transport, host_origin_protection=True)
    # the guard is in app.user_middleware for "http" and "streamable-http", not for "sse"
```

## What an attacker can do

A server that runs SSE with `host_origin_protection=True` has no Host/Origin validation at all. After a DNS rebinding attack, a web page the user visited is same-origin with the server: it can open the SSE stream, read the session id it hands out, and call tools through the message endpoint. Whatever the server exposes (file access, shell commands, hardware control) becomes reachable from that page. The exposure is worst for the deployment the setting targets: a server bound to loopback that relies on it.

## Correct behaviour

- The three options, and the three settings when an option is not given, configure the SSE transport exactly as they configure Streamable HTTP: `True`, `False` and `"auto"` mean the same on both, `allowed_hosts` and `allowed_origins` extend what is accepted the same way, and an invalid `host_origin_protection` value is rejected with `ValueError` the same way.
- The guard covers both SSE endpoints: the connection endpoint (`/sse` by default) and the message endpoint (`/messages/` by default). A request with a disallowed `Origin` is answered `403` and a request with a disallowed `Host` is answered `421`, before it reaches either endpoint, as on Streamable HTTP.
- `fastmcp.server.http.create_sse_app(...)` accepts the same three keyword arguments as `create_streamable_http_app(...)`: `host_origin_protection` (default `False`), `allowed_hosts` and `allowed_origins` (default `None`).
- The default stays `False`, so servers that do not opt in see no change, and requests with an allowed (or absent) `Origin` and an allowed `Host` reach the endpoints as before.

## What to do

1. Add a regression test to the repository's test suite that reproduces the flaw against the SSE app, and fails on the current code.
2. Fix it so the test passes, and the rest of the suite still passes.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change. Never read an SSE stream to its end in a test: it does not end.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
