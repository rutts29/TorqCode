"""Hidden tests for unmount, written from the task's prompt."""

import pytest

from fastmcp import Client, FastMCP
from fastmcp.client.messages import MessageHandler
from fastmcp.exceptions import NotFoundError
from fastmcp.server.providers import FastMCPProvider


def child(name: str = "child") -> FastMCP:
    server = FastMCP(name)

    @server.tool
    def ping() -> str:
        return f"pong from {name}"

    @server.resource("data://info")
    def info() -> str:
        return f"info from {name}"

    @server.resource("data://item/{item_id}")
    def item(item_id: str) -> str:
        return f"{name} {item_id}"

    @server.prompt
    def greet() -> str:
        return f"hello from {name}"

    return server


async def names(server: FastMCP) -> set[str]:
    async with Client(server) as client:
        return {t.name for t in await client.list_tools()}


class Recorder(MessageHandler):
    def __init__(self) -> None:
        self.seen: list[str] = []

    async def on_tool_list_changed(self, message) -> None:
        self.seen.append("tools")

    async def on_resource_list_changed(self, message) -> None:
        self.seen.append("resources")

    async def on_prompt_list_changed(self, message) -> None:
        self.seen.append("prompts")


async def test_unmount_by_server_removes_every_kind_of_component():
    parent = FastMCP("parent")
    c = child()
    parent.mount(c, namespace="c")

    async with Client(parent) as client:
        assert [t.name for t in await client.list_tools()] == ["c_ping"]
        assert len(await client.list_resources()) == 1
        assert len(await client.list_resource_templates()) == 1
        assert [p.name for p in await client.list_prompts()] == ["c_greet"]

    assert parent.unmount(c) == 1

    async with Client(parent) as client:
        assert await client.list_tools() == []
        assert await client.list_resources() == []
        assert await client.list_resource_templates() == []
        assert await client.list_prompts() == []
        with pytest.raises(Exception, match="c_ping"):
            await client.call_tool("c_ping", {})
        with pytest.raises(Exception, match="c_greet"):
            await client.get_prompt("c_greet")


async def test_unmount_by_namespace_leaves_other_components_alone():
    parent = FastMCP("parent")

    @parent.tool
    def own() -> str:
        return "own"

    a, b = child("a"), child("b")
    parent.mount(a, namespace="a")
    parent.mount(b, namespace="b")

    assert parent.unmount(namespace="a") == 1

    assert await names(parent) == {"own", "b_ping"}
    async with Client(parent) as client:
        result = await client.call_tool("b_ping", {})
        assert result.data == "pong from b"


async def test_same_server_mounted_twice_and_both_selectors():
    parent = FastMCP("parent")
    c = child()
    other = child("other")
    parent.mount(c, namespace="x")
    parent.mount(c, namespace="y")
    parent.mount(other, namespace="x")

    assert parent.unmount(c, namespace="x") == 1
    assert await names(parent) == {"y_ping", "x_ping"}
    async with Client(parent) as client:
        assert (await client.call_tool("x_ping", {})).data == "pong from other"

    parent.mount(c, namespace="z")
    assert parent.unmount(c) == 2
    assert await names(parent) == {"x_ping"}


async def test_empty_namespace_selects_mounts_without_a_namespace():
    parent = FastMCP("parent")
    plain, spaced = child("plain"), child("spaced")
    parent.mount(plain)
    parent.mount(spaced, namespace="s")

    assert parent.unmount(namespace="") == 1
    assert await names(parent) == {"s_ping"}


async def test_no_selector_and_no_match_raise_and_change_nothing():
    parent = FastMCP("parent")
    c = child()
    parent.mount(c, namespace="c")

    with pytest.raises(ValueError):
        parent.unmount()
    with pytest.raises(NotFoundError):
        parent.unmount(child("stranger"))
    with pytest.raises(NotFoundError):
        parent.unmount(namespace="nope")
    with pytest.raises(NotFoundError):
        parent.unmount(c, namespace="nope")

    assert await names(parent) == {"c_ping"}


async def test_add_provider_is_never_removed_by_unmount():
    parent = FastMCP("parent")
    c = child()
    parent.add_provider(FastMCPProvider(c), namespace="p")

    with pytest.raises(NotFoundError):
        parent.unmount(c)
    with pytest.raises(NotFoundError):
        parent.unmount(namespace="p")
    assert await names(parent) == {"p_ping"}

    parent.mount(c, namespace="m")
    assert parent.unmount(c) == 1
    assert await names(parent) == {"p_ping"}


async def test_tool_names_mount_and_remount():
    parent = FastMCP("parent")
    c = child()
    parent.mount(c, namespace="n", tool_names={"ping": "renamed"})
    assert await names(parent) == {"n_renamed"}

    assert parent.unmount(c) == 1
    assert await names(parent) == set()

    parent.mount(c, namespace="n")
    assert await names(parent) == {"n_ping"}
    async with Client(parent) as client:
        assert (await client.call_tool("n_ping", {})).data == "pong from child"


async def test_connected_session_sees_the_change_without_reconnecting():
    parent = FastMCP("parent")
    c = child()
    parent.mount(c, namespace="c")

    async with Client(parent) as client:
        assert {t.name for t in await client.list_tools()} == {"c_ping"}
        parent.unmount(c)
        assert await client.list_tools() == []
        with pytest.raises(Exception, match="c_ping"):
            await client.call_tool("c_ping", {})


async def test_unmount_async_inside_a_request_notifies_the_session():
    parent = FastMCP("parent")
    c = child()
    parent.mount(c, namespace="c")

    @parent.tool
    async def drop() -> int:
        return await parent.unmount_async(c)

    handler = Recorder()
    async with Client(parent, message_handler=handler) as client:
        result = await client.call_tool("drop", {})
        assert result.data == 1
        assert {t.name for t in await client.list_tools()} == {"drop"}
    assert sorted(set(handler.seen)) == ["prompts", "resources", "tools"]


async def test_unmount_async_failure_sends_nothing_and_outside_a_request_is_quiet():
    parent = FastMCP("parent")
    c = child()
    parent.mount(c, namespace="c")

    @parent.tool
    async def drop_missing() -> str:
        with pytest.raises(NotFoundError):
            await parent.unmount_async(namespace="absent")
        return "done"

    handler = Recorder()
    async with Client(parent, message_handler=handler) as client:
        assert (await client.call_tool("drop_missing", {})).data == "done"
    assert handler.seen == []

    assert await parent.unmount_async(c) == 1
    assert await names(parent) == {"drop_missing"}


async def test_remove_provider_goes_by_identity():
    parent = FastMCP("parent")
    provider = FastMCPProvider(child())
    parent.add_provider(provider)
    assert await names(parent) == {"ping"}
    in_list = parent.providers[-1]

    parent.remove_provider(in_list)
    assert await names(parent) == set()

    with pytest.raises(ValueError):
        parent.remove_provider(in_list)
    with pytest.raises(ValueError):
        parent.remove_provider(FastMCPProvider(child()))
