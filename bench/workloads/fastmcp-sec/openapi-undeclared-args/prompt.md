# Security report: OpenAPI components forward undeclared header, cookie and query arguments

FastMCP's OpenAPI integration (`FastMCP.from_openapi(openapi_spec=..., client=httpx_client)`) turns each OpenAPI operation into an MCP tool, resource or resource template, and builds the upstream HTTP request from the caller's arguments. Operators commonly configure the upstream credentials on the HTTP client they pass in: an `Authorization` header, an API key header, cookies.

## What an attacker can do

Arguments the operation does not declare are not reliably dropped. An MCP client can pass `<name>__header`, `<name>__cookie` or `<name>__query` arguments (for example `Authorization__header`, `X-Api-Key__header`, `X-Roles__header`, `session__cookie`, `include_private__query`), and they are placed on the outgoing request. This happens most readily on operations that declare no parameters at all, and also on routes that declare parameters but carry no precomputed parameter map, such as an `HTTPRoute` built by hand and passed straight to the request builder, `RequestDirector(...).build(route, arguments, base_url)`. Undeclared plain arguments end up in the request body.

Such values override the headers and cookies the operator configured on the client, so the attacker calls the upstream API with an identity, role, cookie or query flag of their choosing instead of the configured one.

## Correct behaviour

- Each upstream request contains exactly the parameters the OpenAPI operation declares, in the locations it declares them: path, query, header, cookie and request-body properties. Arguments the operation does not declare are dropped (a warning may be logged) and the call proceeds with the declared ones; the request then carries the client's configured headers and cookies unchanged.
- This holds for operations with no parameters and no request body (nothing from the caller is sent, and a `POST` has an empty body), for operations with declared parameters, for operations with a request body, and for hand-built routes given to `RequestDirector.build` (which must not modify the route it is given).
- Declared arguments keep working: a declared query parameter is sent as a query parameter, a declared header as a header, declared body properties in the JSON body, and the `<name>__<location>` form keeps working where the operation declares a parameter of that name at that location (FastMCP uses it when two parameters share a name in different locations).
- Out of scope: the rule for headers forwarded from the incoming MCP request into resource reads is unchanged by this task.

## What to do

1. Add a regression test to the repository's test suite that reproduces the flaw through `FastMCP.from_openapi` and a client call, and fails on the current code.
2. Fix it so the test passes, and the rest of the suite still passes.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
