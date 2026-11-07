# Stop a running HTTP server from code

A server started with `run()` or `run_async()` over HTTP can only be stopped by a signal to the process. Integration tests and applications that embed a server on a background thread have no clean way to shut it down: they reach into uvicorn, or kill the thread's event loop. Add a supported way to stop a running server, from any thread.

```python
server = FastMCP("demo")
thread = threading.Thread(target=server.run, kwargs={"transport": "http", "port": 8000, "show_banner": False})
thread.start()
server.wait_until_running(timeout=10)
...
server.stop()
thread.join()
```

## What to build

Four members on `FastMCP`. The transport code lives in `fastmcp/server/mixins/transport.py`.

## Interface the acceptance tests rely on

```python
def stop(self) -> bool: ...
def wait_until_running(self, timeout: float | None = None) -> bool: ...
def wait_until_stopped(self, timeout: float | None = None) -> bool: ...
@property
def is_running(self) -> bool: ...
```

### `stop()`

- Safe to call from any thread, and from any event loop, including from inside a tool handler of the server being stopped.
- It asks every HTTP run of this server that is currently active to shut down, and returns at once without waiting for them to finish. HTTP means the `"http"`, `"streamable-http"` and `"sse"` transports.
- It returns `True` if it asked at least one run to stop. It returns `False` if there was no active run, or if every active run had already been asked. So a second call while the first shutdown is still in progress returns `False`.
- `stop()` has no lasting effect: calling it with nothing running does not affect a later run.
- It ignores stdio runs. They are not stoppable this way, because a stdio server is blocked reading its input.
- A request that is in flight when `stop()` is called is allowed to finish, within the shutdown timeout the server already uses.

### After a stop

- The call that started the run (`run`, `run_async` or `run_http_async`) returns normally, with no exception.
- The server's lifespan teardown runs, as on any normal exit.
- The port is released.
- The same server object can be run again afterwards.

### `is_running`

`True` while at least one HTTP run of this server is accepting connections, and `False` otherwise: before it starts, and after it has stopped. It is safe to read from any thread. Each `FastMCP` object tracks its own runs.

### `wait_until_running(timeout=None)`

A blocking call, for use from a thread other than the one running the server. It returns `True` as soon as `is_running` is true. If `timeout` seconds pass first, it returns `False`. With `timeout=None` it waits indefinitely.

### `wait_until_stopped(timeout=None)`

The counterpart, also a blocking call for another thread. It returns `True` as soon as this server has no active HTTP run, which is at once if it never had one. A run counts as active from the moment the run call starts serving until it has finished shutting down, so this covers the time between `stop()` and the port being released. If `timeout` seconds pass first, it returns `False`. With `timeout=None` it waits indefinitely.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
