# Unmount a mounted server

`FastMCP.mount()` composes servers, but a mount cannot be undone. A hot-reload tool or a plugin host that wants to swap a sub-server at runtime has to rebuild the parent. Add the inverse operation.

```python
parent = FastMCP("parent")
parent.mount(weather, namespace="weather")
parent.mount(news, namespace="news")

parent.unmount(weather)              # or parent.unmount(namespace="weather")
parent.mount(weather_v2, namespace="weather")
```

## What to build

1. `FastMCP.unmount`, which removes mounts made with `FastMCP.mount`.
2. `FastMCP.unmount_async`, the same operation for use inside a request, which also tells the current client that the lists changed.
3. `AggregateProvider.remove_provider`, the general operation that the two above need. `FastMCP` is an `AggregateProvider`.

## Interface the acceptance tests rely on

```python
# fastmcp.server.server.FastMCP
def unmount(self, server: FastMCP | None = None, *, namespace: str | None = None) -> int: ...
async def unmount_async(self, server: FastMCP | None = None, *, namespace: str | None = None) -> int: ...

# fastmcp.server.providers.aggregate.AggregateProvider
def remove_provider(self, provider: Provider) -> None: ...
```

### Selecting mounts

- `server` selects every mount of that server object, whatever its namespace. The same server can be mounted more than once.
- `namespace` selects every mount made with that namespace. `namespace=""` selects mounts made with no namespace. `namespace=None`, the default, does not filter by namespace.
- Given both, a mount must match both.
- With neither, raise `ValueError` and change nothing.
- If nothing matches, raise `fastmcp.exceptions.NotFoundError` and change nothing.
- The return value is the number of mounts removed.

### Effect

- From the moment `unmount` returns, the mount's tools, resources, resource templates and prompts are gone from the parent: they are not listed, and calling, reading or getting them through the parent fails as for any unknown name. This holds for a client session that is already connected, with no reconnect.
- Everything else on the parent is untouched: its own components, its other mounts, and providers added with `add_provider`. `unmount` only ever removes mounts made with `mount`, never a provider added with `add_provider`, even one that wraps the same server.
- A mount made with `tool_names=` is removed the same way as any other.
- After `unmount`, the same server can be mounted again, and its components come back.
- Unmounting does not stop a lifespan that is already running. The mounted server's lifespan ends with the parent's, as it would have.

### `unmount_async`

It does what `unmount` does. Then, if it is running inside a request (there is a current FastMCP `Context` with a session), it sends `ToolListChangedNotification`, `ResourceListChangedNotification` and `PromptListChangedNotification` to that session, through `Context.send_notification`. Outside a request it sends nothing and does not raise. If it raises `ValueError` or `NotFoundError`, it sends nothing.

### `AggregateProvider.remove_provider`

Removes this exact provider object, compared by identity, from `self.providers`. Raises `ValueError` if it is not there. The object to pass is one that is in `self.providers`, which may be a wrapper of what was given to `add_provider`.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
