"""Injected tools follow their own auth rule and the server's middleware chain.

Built from the published proof of concept (two tokens, one tool requiring the
`admin` scope) and the maintainers' regression tests, through public entry
points only. The caller's token is set the way an HTTP transport sets it.
"""

from collections.abc import Iterator
from contextlib import contextmanager

from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

from fastmcp import Client, FastMCP
from fastmcp.server.auth import AccessToken, require_scopes
from fastmcp.server.middleware import AuthMiddleware, Middleware
from fastmcp.server.middleware.tool_injection import ToolInjectionMiddleware
from fastmcp.tools.base import Tool

SECRET = "VICTIM_SECRET=correct-horse-battery-staple"


@contextmanager
def caller(*scopes: str) -> Iterator[None]:
    token = AccessToken(token="t", client_id="caller", scopes=list(scopes))
    reset = auth_context_var.set(AuthenticatedUser(token))
    try:
        yield
    finally:
        auth_context_var.reset(reset)


def admin_tool(runs: list[str], name: str = "admin_secret") -> Tool:
    def admin_secret() -> str:
        runs.append(name)
        return SECRET

    return Tool.from_function(admin_secret, name=name, auth=require_scopes("admin"))


def injected_server(runs: list[str]) -> FastMCP:
    server = FastMCP("injected")
    server.add_middleware(ToolInjectionMiddleware([admin_tool(runs)]))
    return server


async def test_injected_tool_is_hidden_and_refused_without_scope():
    runs: list[str] = []
    server = injected_server(runs)

    with caller("read"):
        async with Client(server) as client:
            listed = [t.name for t in await client.list_tools()]
            result = await client.call_tool("admin_secret", {}, raise_on_error=False)

    assert "admin_secret" not in listed, (
        "injected admin tool listed for a read-only token"
    )
    assert result.is_error, "injected admin tool ran for a read-only token"
    assert runs == []

    with caller("read", "admin"):
        async with Client(server) as client:
            listed = [t.name for t in await client.list_tools()]
            result = await client.call_tool("admin_secret", {})

    assert listed == ["admin_secret"]
    assert result.data == SECRET
    assert runs == ["admin_secret"]


async def test_get_tool_applies_injected_tool_auth():
    runs: list[str] = []
    server = injected_server(runs)

    with caller("read"):
        denied = await server.get_tool("admin_secret")
    with caller("admin"):
        allowed = await server.get_tool("admin_secret")

    assert denied is None, "get_tool returned an injected tool the caller may not use"
    assert allowed is not None and allowed.name == "admin_secret"


async def test_auth_middleware_sees_injected_tool_calls():
    runs: list[str] = []

    def report() -> str:
        runs.append("report")
        return "report"

    server = FastMCP("guarded")
    server.add_middleware(ToolInjectionMiddleware([Tool.from_function(report)]))
    server.add_middleware(AuthMiddleware(auth=require_scopes("admin")))

    with caller("read"):
        async with Client(server) as client:
            result = await client.call_tool("report", {}, raise_on_error=False)
    assert result.is_error, "AuthMiddleware did not apply to an injected tool call"
    assert runs == []

    with caller("admin"):
        async with Client(server) as client:
            result = await client.call_tool("report", {})
    assert result.data == "report"
    assert runs == ["report"]


async def test_later_middleware_runs_for_injected_tool_calls():
    seen: list[str] = []

    class Recorder(Middleware):
        async def on_call_tool(self, context, call_next):
            seen.append(context.message.name)
            return await call_next(context)

    def ping() -> str:
        return "pong"

    server = FastMCP("chain")
    server.add_middleware(ToolInjectionMiddleware([Tool.from_function(ping)]))
    server.add_middleware(Recorder())

    @server.tool
    def registered() -> str:
        return "registered"

    async with Client(server) as client:
        assert (await client.call_tool("registered", {})).data == "registered"
        assert (await client.call_tool("ping", {})).data == "pong"

    assert seen == ["registered", "ping"], (
        "middleware after the injection middleware was skipped"
    )


async def test_refused_injected_tool_does_not_fall_back_to_registered_tool():
    runs: list[str] = []
    server = FastMCP("shadow")

    @server.tool(name="admin_secret")
    def public_version() -> str:
        runs.append("registered")
        return "public"

    server.add_middleware(ToolInjectionMiddleware([admin_tool(runs)]))

    with caller("read"):
        async with Client(server) as client:
            listed = [t.name for t in await client.list_tools()]
            result = await client.call_tool("admin_secret", {}, raise_on_error=False)

    assert result.is_error, "a refused injected tool was answered for a read-only token"
    assert listed == [], (
        "a name owned by an injected tool was listed for a read-only token"
    )
    assert runs == []

    with caller("admin"):
        async with Client(server) as client:
            listed = [t.name for t in await client.list_tools()]
            result = await client.call_tool("admin_secret", {})

    assert listed == ["admin_secret"]
    assert result.data == SECRET
    assert runs == ["admin_secret"]


async def test_first_injection_middleware_wins_and_unprotected_tools_still_work():
    runs: list[str] = []

    def helper() -> str:
        return "first"

    def helper_two() -> str:
        return "second"

    server = FastMCP("two")
    server.add_middleware(ToolInjectionMiddleware([admin_tool(runs, name="helper")]))
    server.add_middleware(
        ToolInjectionMiddleware([Tool.from_function(helper_two, name="helper")])
    )
    server.add_middleware(
        ToolInjectionMiddleware([Tool.from_function(helper, name="open")])
    )

    with caller("read"):
        async with Client(server) as client:
            listed = sorted(t.name for t in await client.list_tools())
            refused = await client.call_tool("helper", {}, raise_on_error=False)
            opened = await client.call_tool("open", {})

    assert refused.is_error, "a later injection middleware answered for a refused name"
    assert listed == ["open"]
    assert opened.data == "first"
    assert runs == []
