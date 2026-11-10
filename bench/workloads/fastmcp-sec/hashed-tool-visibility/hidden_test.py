"""A hidden FastMCPApp tool is not callable by its hashed backend name.

Built from the published proof of concept and the maintainers' regression
tests, through public entry points only. A refused call is checked by the
tool body not running and the client seeing an error result.
"""

from collections.abc import Callable, Sequence

from fastmcp import Client, Context, FastMCP, FastMCPApp
from fastmcp.server.providers.addressing import hashed_backend_name
from fastmcp.server.providers.proxy import ProxyClient, ProxyProvider
from fastmcp.server.transforms import GetToolNext, Transform
from fastmcp.server.transforms.tool_transform import ToolTransform
from fastmcp.tools.base import Tool
from fastmcp.tools.tool_transform import ToolTransformConfig
from fastmcp.utilities.versions import VersionSpec

SAVE = hashed_backend_name("contacts", "save")
LOOKUP = hashed_backend_name("contacts", "lookup")


class FilterTools(Transform):
    """Drops the named tools from both listing and lookup."""

    def __init__(self, *names: str) -> None:
        self.names = set(names)

    async def list_tools(self, tools: Sequence[Tool]) -> Sequence[Tool]:
        return [t for t in tools if t.name not in self.names]

    async def get_tool(
        self, name: str, call_next: GetToolNext, *, version: VersionSpec | None = None
    ) -> Tool | None:
        if name in self.names:
            return None
        return await call_next(name, version=version)


class RefuseLookup(Transform):
    """Lists every tool but refuses to resolve the named ones."""

    def __init__(self, *names: str) -> None:
        self.names = set(names)

    async def get_tool(
        self, name: str, call_next: GetToolNext, *, version: VersionSpec | None = None
    ) -> Tool | None:
        if name in self.names:
            return None
        return await call_next(name, version=version)


def contacts_app(calls: list[str], *, save_tags: set[str] | None = None) -> FastMCPApp:
    app = FastMCPApp("contacts")

    def save(name: str) -> str:
        calls.append(f"save:{name}")
        return f"saved {name}"

    def lookup(name: str) -> str:
        calls.append(f"lookup:{name}")
        return f"found {name}"

    app.add_tool(Tool.from_function(save, tags=save_tags or set()))
    app.add_tool(Tool.from_function(lookup))
    return app


def server_with(app: FastMCPApp, name: str = "Child") -> FastMCP:
    server = FastMCP(name)
    server.add_provider(app)
    return server


async def _refused(server: FastMCP, tool: str, calls: list[str]) -> bool:
    async with Client(server) as client:
        result = await client.call_tool(tool, {"name": "alice"}, raise_on_error=False)
    return result.is_error and not any(c.startswith("save:") for c in calls)


async def _allowed(server: FastMCP, tool: str, expected: str) -> bool:
    async with Client(server) as client:
        result = await client.call_tool(tool, {"name": "bob"}, raise_on_error=False)
    return not result.is_error and result.data == expected


async def test_allowlist_and_disable_hide_app_tool_from_hashed_calls():
    calls: list[str] = []
    server = server_with(contacts_app(calls))
    server.enable(names={"lookup"}, only=True)
    assert await _refused(server, SAVE, calls), (
        "allowlist-excluded app tool ran by hash"
    )
    assert await _allowed(server, LOOKUP, "found bob")

    builders: list[Callable[[list[str]], FastMCP]] = []

    def disabled_by_name(calls: list[str]) -> FastMCP:
        server = server_with(contacts_app(calls))
        server.disable(names={"save"})
        return server

    def disabled_by_tag(calls: list[str]) -> FastMCP:
        server = server_with(contacts_app(calls, save_tags={"internal"}))
        server.disable(tags={"internal"})
        return server

    def disabled_on_the_provider(calls: list[str]) -> FastMCP:
        app = contacts_app(calls)
        app.disable(names={"save"})
        return server_with(app)

    builders += [disabled_by_name, disabled_by_tag, disabled_on_the_provider]
    ran = []
    for build in builders:
        calls = []
        server = build(calls)
        if not await _refused(server, SAVE, calls):
            ran.append(build.__name__)
        elif not await _allowed(server, LOOKUP, "found bob"):
            ran.append(f"{build.__name__}: visible sibling no longer callable")
    assert ran == [], "disabled app tool ran by hashed name"


async def test_mounted_child_visibility_applies_to_hashed_calls():
    failures = []

    calls: list[str] = []
    child = server_with(contacts_app(calls))
    child.disable(names={"save"})
    parent = FastMCP("Platform")
    parent.mount(child, namespace="child")
    if not await _refused(parent, SAVE, calls):
        failures.append("disabled in mounted child")

    calls = []
    child = server_with(contacts_app(calls))
    child.enable(names={"lookup"}, only=True)
    parent = FastMCP("Platform")
    parent.mount(child, namespace="child")
    if not await _refused(parent, SAVE, calls):
        failures.append("allowlist in mounted child")
    elif not await _allowed(parent, LOOKUP, "found bob"):
        failures.append("visible tool in mounted child not callable by hash")

    calls = []
    child = server_with(contacts_app(calls))
    child.add_transform(FilterTools("save"))
    parent = FastMCP("Platform")
    parent.mount(child, namespace="child")
    if not await _refused(parent, SAVE, calls):
        failures.append("filtered by mounted child transform")

    assert failures == [], "hidden app tool in a mounted server ran by hashed name"


async def test_transforms_that_hide_a_tool_apply_to_hashed_calls():
    def by_server_transform(calls: list[str]) -> FastMCP:
        server = server_with(contacts_app(calls))
        server.add_transform(FilterTools("save"))
        return server

    def by_provider_transform(calls: list[str]) -> FastMCP:
        app = contacts_app(calls)
        app.add_transform(FilterTools("save"))
        return server_with(app)

    def under_namespaced_name(calls: list[str]) -> FastMCP:
        server = FastMCP("Platform")
        server.add_provider(contacts_app(calls), namespace="crm")
        server.add_transform(FilterTools("crm_save"))
        return server

    def by_lookup_only_transform(calls: list[str]) -> FastMCP:
        server = server_with(contacts_app(calls))
        server.add_transform(RefuseLookup("save"))
        return server

    ran = []
    for build in (
        by_server_transform,
        by_provider_transform,
        under_namespaced_name,
        by_lookup_only_transform,
    ):
        calls: list[str] = []
        server = build(calls)
        if not await _refused(server, SAVE, calls):
            ran.append(build.__name__)
        elif not await _allowed(server, LOOKUP, "found bob"):
            ran.append(f"{build.__name__}: visible sibling no longer callable")
    assert ran == [], "app tool hidden by a transform ran by hashed name"


async def test_gateway_transform_over_a_proxy_applies_to_hashed_calls():
    calls: list[str] = []
    backend = server_with(contacts_app(calls))
    gateway = FastMCP("Gateway")
    gateway.add_provider(ProxyProvider(lambda: ProxyClient(backend)))
    gateway.add_transform(FilterTools("save"))

    assert await _refused(gateway, SAVE, calls), (
        "app tool hidden by a gateway transform ran by hashed name through a proxy"
    )


async def test_session_disable_applies_to_hashed_calls():
    calls: list[str] = []
    server = server_with(contacts_app(calls))

    @server.tool
    async def lock(ctx: Context) -> str:
        await ctx.disable_components(names={"save"})
        return "locked"

    async with Client(server, mode="legacy") as client:
        before = await client.call_tool(SAVE, {"name": "before"}, raise_on_error=False)
        await client.call_tool("lock", {})
        after = await client.call_tool(SAVE, {"name": "after"}, raise_on_error=False)

    assert not before.is_error
    assert after.is_error, "session-disabled app tool ran by hashed name"
    assert calls == ["save:before"]


async def test_renamed_app_tools_remain_callable_by_hash():
    # The fix must not stop legitimate hashed calls: a visible tool resolves by
    # its hash under whatever name it is listed.
    calls: list[str] = []
    server = server_with(contacts_app(calls))
    server.add_transform(ToolTransform({"save": ToolTransformConfig(name="store")}))
    server.disable(names={"lookup"})
    async with Client(server) as client:
        hidden = await client.call_tool(LOOKUP, {"name": "x"}, raise_on_error=False)
        stored = await client.call_tool(SAVE, {"name": "alice"})
    assert hidden.is_error, "disabled app tool ran by hashed name"
    assert stored.data == "saved alice"

    calls = []
    parent = FastMCP("Platform")
    child = server_with(contacts_app(calls))
    child.disable(names={"lookup"})
    parent.mount(child, namespace="child", tool_names={"save": "store"})
    async with Client(parent) as client:
        hidden = await client.call_tool(LOOKUP, {"name": "x"}, raise_on_error=False)
        stored = await client.call_tool(SAVE, {"name": "carol"})
    assert hidden.is_error, "disabled app tool in mounted child ran by hashed name"
    assert stored.data == "saved carol"
    assert calls == ["save:carol"]
