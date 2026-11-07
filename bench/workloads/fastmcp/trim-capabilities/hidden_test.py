"""Hidden tests for trimmed capabilities, written from the task's prompt."""

from collections.abc import Sequence

from fastmcp import Client, FastMCP
from fastmcp.server.providers import Provider
from fastmcp.server.transforms import ToolTransform
from fastmcp.settings import Settings
from fastmcp.tools.base import Tool
from fastmcp.utilities.tests import temporary_settings


def add(a: int, b: int) -> int:
    return a + b


async def capabilities(server: FastMCP):
    """What the server advertises through server/discover, the default protocol era."""
    async with Client(server) as client:
        return client.server_capabilities


async def legacy_capabilities(server: FastMCP):
    """What the server advertises in the initialize response."""
    async with Client(server, mode="legacy") as client:
        return client.initialize_result.capabilities


def advertised(caps) -> set[str]:
    return {name for name in ("tools", "resources", "prompts", "logging") if getattr(caps, name) is not None}


async def test_tools_only_server():
    server = FastMCP("tools")
    server.tool(add)
    with temporary_settings(trim_capabilities=True):
        assert advertised(await capabilities(server)) == {"tools"}
        assert advertised(await legacy_capabilities(server)) == {"tools"}


async def test_setting_off_changes_nothing():
    server = FastMCP("tools")
    server.tool(add)
    assert Settings().trim_capabilities is False
    with temporary_settings(trim_capabilities=False):
        assert advertised(await legacy_capabilities(server)) == {"tools", "resources", "prompts", "logging"}


def test_environment_variable(monkeypatch):
    monkeypatch.setenv("FASTMCP_TRIM_CAPABILITIES", "1")
    assert Settings().trim_capabilities is True


async def test_each_kind_counts_and_an_empty_server_advertises_none():
    empty = FastMCP("empty")
    prompts = FastMCP("prompts")

    @prompts.prompt
    def ask() -> str:
        return "hello"

    resources = FastMCP("resources")

    @resources.resource("data://x")
    def x() -> str:
        return "x"

    templates = FastMCP("templates")

    @templates.resource("data://item/{item_id}")
    def item(item_id: str) -> str:
        return item_id

    with temporary_settings(trim_capabilities=True):
        assert advertised(await capabilities(empty)) == set()
        assert advertised(await capabilities(prompts)) == {"prompts"}
        assert advertised(await capabilities(resources)) == {"resources"}
        assert advertised(await capabilities(templates)) == {"resources"}


async def test_computed_when_asked_not_at_construction():
    server = FastMCP("grows")
    with temporary_settings(trim_capabilities=True):
        assert advertised(await capabilities(server)) == set()
        server.tool(add)
        assert advertised(await capabilities(server)) == {"tools"}

        @server.prompt
        def ask() -> str:
            return "hello"

        assert advertised(await capabilities(server)) == {"tools", "prompts"}


async def test_mounted_server_counts_through_namespace_and_renames():
    child = FastMCP("child")

    @child.prompt
    def ask() -> str:
        return "hello"

    grandchild = FastMCP("grandchild")
    grandchild.tool(add)
    child.mount(grandchild, namespace="g", tool_names={"add": "plus"})

    parent = FastMCP("parent")
    parent.mount(child, namespace="c")
    with temporary_settings(trim_capabilities=True):
        assert advertised(await capabilities(parent)) == {"tools", "prompts"}


class OpaqueProvider(Provider):
    async def _list_tools(self) -> Sequence[Tool]:
        return []


async def test_unknown_provider_counts_as_everything():
    server = FastMCP("opaque")
    server.add_provider(OpaqueProvider())
    with temporary_settings(trim_capabilities=True):
        assert advertised(await capabilities(server)) == {"tools", "resources", "prompts"}


async def test_unknown_provider_inside_a_mount_counts_too():
    child = FastMCP("child")
    child.add_provider(OpaqueProvider(), namespace="o")
    parent = FastMCP("parent")
    parent.mount(child)
    with temporary_settings(trim_capabilities=True):
        assert advertised(await capabilities(parent)) == {"tools", "resources", "prompts"}


async def test_transform_on_the_server_counts_as_tools():
    server = FastMCP("transformed", transforms=[ToolTransform({})])

    @server.prompt
    def ask() -> str:
        return "hello"

    with temporary_settings(trim_capabilities=True):
        assert advertised(await capabilities(server)) == {"tools", "prompts"}


async def test_requests_still_work_for_kinds_not_advertised():
    server = FastMCP("tools")
    server.tool(add)
    with temporary_settings(trim_capabilities=True):
        async with Client(server) as client:
            assert advertised(client.server_capabilities) == {"tools"}
            assert await client.list_prompts() == []
            assert await client.list_resources() == []
            assert [t.name for t in await client.list_tools()] == ["add"]
