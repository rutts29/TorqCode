# Let a server use its own `Context` class

Every request handled by a `FastMCP` server gets a `fastmcp.server.context.Context`, created inline at many places across the code. An application that wants extra methods on the context, or wants to change what a method does, such as sending log messages somewhere else as well, has no way to supply its own class. Other frameworks let a subclass be plugged in; this one cannot do it.

```python
class AppContext(Context):
    @property
    def tenant(self) -> str:
        return self.get_http_request().headers["x-tenant"]

mcp = FastMCP("demo", context_class=AppContext)

@mcp.tool
def whoami(ctx: AppContext) -> str:
    return ctx.tenant
```

## What to build

A constructor option on `FastMCP` that names the context class, and a single factory method that everything creating a `Context` for a server goes through.

## Interface the acceptance tests rely on

```python
class FastMCP:
    def __init__(self, ..., context_class: type[Context] | None = None, ...): ...  # keyword argument

    context_class: type[Context]   # attribute; fastmcp.server.context.Context when not given

    def make_context(
        self,
        session: ServerSession | None = None,
        *,
        task_id: str | None = None,
        origin_request_id: str | None = None,
    ) -> Context: ...
```

### Rules

- `context_class` must be `Context` or a subclass of it. Anything else, including a non-class, raises `TypeError` from the constructor.
- `make_context` returns a new, not yet entered instance of `self.context_class`, for this server, with the given arguments. It calls the class as `context_class(server, session, task_id=task_id, origin_request_id=origin_request_id)`, so a subclass that overrides `__init__` must accept the same parameters as `Context.__init__`.
- Every place in the codebase that creates a `Context` for a server goes through that server's `make_context`. That includes the server's own request paths, the low-level request handlers, mounted-server providers, proxy providers, the skills extension, and the background task code in `fastmcp_tasks`.
- With no `context_class`, behaviour does not change at all, and the context is exactly a `Context`.

### What the application sees

During a request to a server with `context_class=AppContext`:

- A handler parameter annotated `ctx: Context` or `ctx: AppContext` receives an instance of `AppContext`. This applies to tools, resources, resource templates and prompts.
- `fastmcp.server.dependencies.get_context()` returns an instance of `AppContext`.
- Middleware sees an instance of `AppContext` as `context.fastmcp_context`.
- A subclass's overrides take effect wherever the library calls the method. For example, `Context.info` goes through `Context.log`, so overriding `log` also catches `ctx.info(...)`.
- Request-scoped state still works across contexts: a value set with `ctx.set_state(...)` in middleware can be read with `ctx.get_state(...)` in the tool.

### Mounted servers

Each server uses its own class. With a parent and a mounted child that have different `context_class` values, a child's tool sees the child's class when called through the parent. The parent's middleware sees the parent's class.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
