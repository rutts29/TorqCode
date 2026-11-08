# Reload an OpenAPI provider from a changed spec

`OpenAPIProvider` (and so `FastMCP.from_openapi()`) parses the OpenAPI spec once, in its constructor. When the service behind it is redeployed with a changed spec (an endpoint added, one removed, a parameter renamed), the MCP server keeps serving the old routes until the process restarts. Add a way to load a new spec into a running provider, so that it switches over atomically and tells the connected client what changed.

```python
provider = OpenAPIProvider(openapi_spec=spec_v1, client=client, route_maps=maps)
mcp.add_provider(provider)

@mcp.tool
async def reload_api(ctx: Context) -> list[str]:
    new_spec = (await http.get("https://api.example.com/openapi.json")).json()
    changes = await provider.refresh(new_spec)
    return changes.added + changes.removed + changes.changed
```

## Interface the acceptance tests rely on

In `fastmcp.server.providers.openapi` (defined in its `provider` module and exported from the package):

```python
@dataclass(frozen=True)
class SpecChanges:
    added: list[str]
    removed: list[str]
    changed: list[str]

    @property
    def has_changes(self) -> bool: ...

class OpenAPIProvider:
    async def refresh(self, openapi_spec: dict[str, Any]) -> SpecChanges: ...
```

## Behaviour

### What `refresh` builds

- The provider's tools, resources and resource templates are rebuilt from `openapi_spec` exactly as the constructor would build them, with the options given to the constructor: `route_maps`, `route_map_fn`, `mcp_component_fn`, `mcp_names`, `tags` and `validate_output`. Calling `refresh` with the spec the provider was built from changes nothing.
- Component names are generated afresh for the new spec, so the same spec always yields the same names, and a refresh never produces suffixed duplicates such as `get_user_2` left over from the previous spec.
- The HTTP client does not change: the client given to the constructor, or the default one the provider created, keeps being used, base URL included. The new spec's `servers` entry is not consulted, and a spec without one is accepted.

### Atomic switch

- If the new spec cannot be loaded (the constructor would raise `ValueError` for it), `refresh` raises the same `ValueError` and the provider keeps serving the previous components, unchanged.
- Otherwise the new tools, resources and templates replace the old ones together: no listing or lookup ever sees a mix of the two specs.
- A call that started before the switch finishes against the component it started with.

### The result

`refresh` returns a `SpecChanges` whose lists hold component identities, sorted: `"tool:<name>"`, `"resource:<uri>"` and `"template:<uri template>"`.

- `added`: present after the refresh and not before.
- `removed`: present before and not after.
- `changed`: present in both, with a different definition: a different HTTP method or path, or a different description, input schema, output schema, MIME type or tags as clients would see them.
- `has_changes` is `True` when any list is non-empty.

### Notifications

When `refresh` runs inside an MCP request (there is a current FastMCP `Context` with a session, for example in a tool), it sends to that session `ToolListChangedNotification` if any tool was added, removed or changed, and `ResourceListChangedNotification` if any resource or template was, through `Context.send_notification`. When nothing changed, or outside a request, it sends nothing and does not raise.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
