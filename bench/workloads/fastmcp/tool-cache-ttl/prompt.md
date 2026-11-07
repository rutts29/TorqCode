# Per-component cache lifetimes in `ResponseCachingMiddleware`

`ResponseCachingMiddleware` has one TTL per operation: every tool call shares `call_tool_settings["ttl"]`, and so on. In practice a server has fast-changing tools next to slow ones, and today the only way to give them different lifetimes is to stack several middlewares. Add lifetimes per tool, per resource and per prompt.

```python
ResponseCachingMiddleware(
    call_tool_settings={
        "ttl": 3600,
        "tool_ttls": {"get_weather": 60, "search_*": 300, "get_time": 0},
    },
    read_resource_settings={"resource_ttls": {"config://*": 30}},
    get_prompt_settings={"prompt_ttls": {"daily_*": 86400}},
)
```

## Interface the acceptance tests rely on

New optional keys in the settings dictionaries in `fastmcp.server.middleware.caching`, each `dict[str, int]`:

| settings type | new key | matched against |
|---|---|---|
| `CallToolSettings` | `tool_ttls` | the tool name, as this middleware sees it |
| `ReadResourceSettings` | `resource_ttls` | the resource URI as a string |
| `GetPromptSettings` | `prompt_ttls` | the prompt name, as this middleware sees it |

### Which lifetime applies

1. A key equal to the name or URI.
2. Otherwise, the first key in dictionary order that matches as a pattern, using `fnmatch.fnmatchcase`.
3. Otherwise the operation's `ttl`, and otherwise the operation's existing default.

### The value

- A positive integer is the lifetime in seconds.
- `0` means this one is never cached: its result is not stored, so every call runs it.
- Anything else raises `ValueError` from the `ResponseCachingMiddleware` constructor: a negative number, or a value that is not an `int`. `bool` is not accepted as an `int`.

### `ResponseCachingMiddleware.resolve_ttl(operation, name)`

A new public method, so an operator can check a configuration without making calls:

```python
def resolve_ttl(self, operation: str, name: str) -> int: ...
```

`operation` is `"call_tool"`, `"read_resource"` or `"get_prompt"`; anything else raises `ValueError`. It returns the lifetime in seconds that a result with this name or URI would be stored for. The existing default for these three operations is 3600 seconds. It returns `0` if the result would not be cached, whether because of a `0` value, `enabled` being false, or `included_tools` and `excluded_tools`.

### What stays the same

- `enabled`, `included_tools` and `excluded_tools` are checked first, as they are today. A tool excluded from caching stays uncached, whatever `tool_ttls` says.
- The rules about what is never cached, such as error results, do not change.
- With none of the new keys, behaviour does not change.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
