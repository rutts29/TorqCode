# Opt-in caching of provider component listings

A `Provider` that builds its components from something slow (a database, a remote catalog, a directory scan) is asked for its listing on every `tools/list`, every lookup that falls back to the listing, and every call that resolves a name. There is no way to say "this listing is good for 30 seconds". Add an opt-in cache to the provider base class, and keep it consistent with the rest of the provider tree: a cache must never keep serving components after the code changed them.

```python
class CatalogProvider(Provider):
    def __init__(self, db):
        super().__init__(cache_ttl=30)
        self.db = db

    async def _list_tools(self) -> list[Tool]:
        return [make_tool(row) for row in await self.db.fetch_tools()]

    async def on_catalog_changed(self):
        self.invalidate_cache()

combined = AggregateProvider(cache_ttl=10)
combined.add_provider(CatalogProvider(db), namespace="cat")
```

## What to build

A cache in `fastmcp.server.providers.base.Provider`, a `cache_ttl` option on `AggregateProvider`, and invalidation wired through the places that change what a provider lists.

## Interface the acceptance tests rely on

```python
### fastmcp.server.providers.base.Provider
def __init__(self, *, cache_ttl: float | None = None) -> None: ...
def invalidate_cache(self) -> None: ...

### fastmcp.server.providers.aggregate.AggregateProvider
def __init__(
    self,
    providers: Sequence[Provider] | None = None,
    *,
    provider_error_strategy: ProviderErrorStrategy = "warn",
    cache_ttl: float | None = None,
) -> None: ...
```

### The option

- `cache_ttl` is in seconds. `None` (the default) or `0` means no caching: behaviour is exactly as today.
- A negative `cache_ttl` raises `ValueError` from the constructor.
- `FastMCP(cache_ttl=...)` keeps its existing, unrelated meaning (the cache hint sent to clients). A `FastMCP` server never caches its own listings.
- `ProxyProvider` keeps its own listing cache and its own `cache_ttl`; it does not also use this one.

### What is cached

With a positive `cache_ttl`, the provider stores the result of each of its four listing methods, `_list_tools()`, `_list_resources()`, `_list_resource_templates()` and `_list_prompts()`, separately.

- The public `list_tools()`, `list_resources()`, `list_resource_templates()` and `list_prompts()` use the stored result. The provider's own transforms are applied to it on every call, so a transform added to this provider takes effect at once.
- The default implementations of `_get_tool()`, `_get_resource()`, `_get_resource_template()` and `_get_prompt()`, which look a component up in the listing, use the stored result too, and so does the default `get_tasks()`, which the server calls at startup. A subclass that overrides one of them is not cached by this feature for that lookup.
- A stored result expires `cache_ttl` seconds after the load that produced it finished, measured with `time.monotonic()`. After that the next call loads again.
- The cache belongs to the provider object. It is shared by every session and request that reaches that provider.

### Loading

- While a load of one listing is in progress, other callers asking for the same listing wait for it and get its result. The `_list_*` method runs once.
- If the load raises, the exception propagates to the caller and to every caller waiting on that load. Nothing is stored, so the next call loads again.
- An `AggregateProvider` does not store a listing during which any of its child providers raised, even when `provider_error_strategy="warn"` returns the remaining children's components. This also holds when the failing provider is nested deeper, inside a child aggregate.

### Invalidation

`invalidate_cache()` drops every stored listing of this provider.

- A load that is in progress when `invalidate_cache()` is called still returns its result to its callers, but the result is not stored. A caller that arrives after `invalidate_cache()` starts a new load rather than joining the old one.
- It then invalidates every provider that contains this one, all the way up: an `AggregateProvider` (a `FastMCP` server included) it was added to with `add_provider()`, with or without a namespace; the provider returned by `wrap_transform()` on it; and, for a `FastMCP` server, the provider that mounts it with `mount()` or `add_provider()`. It is safe on any tree shape.

`invalidate_cache()` is called for you whenever the code changes what a provider lists:

- a component is added to or removed from a `LocalProvider`, which includes `FastMCP.add_tool`, the `@mcp.tool` / `@mcp.resource` / `@mcp.prompt` decorators, `add_template` and the `remove_*` methods;
- `add_transform()`, `enable()` or `disable()` is called on any provider, a `FastMCP` server's own server-level ones included;
- `add_provider()` (and so `mount()`) is called on an aggregate.

So, for example, a tool added to a server mounted under a caching `AggregateProvider` is listed by that aggregate on its next call.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
