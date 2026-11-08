"""Hidden tests for mounting a server without its middleware, written from the task's prompt."""

import pytest

from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import require_scopes
from fastmcp.server.middleware import Middleware
from fastmcp.server.providers import FastMCPProvider
from fastmcp.tools import Tool


class Recorder(Middleware):
    """Records every hook it sees."""

    def __init__(self) -> None:
        self.seen: list[str] = []

    async def on_message(self, context, call_next):
        self.seen.append(f"message:{context.method}")
        return await call_next(context)

    async def on_call_tool(self, context, call_next):
        self.seen.append("call_tool")
        return await call_next(context)

    async def on_read_resource(self, context, call_next):
        self.seen.append("read_resource")
        return await call_next(context)

    async def on_get_prompt(self, context, call_next):
        self.seen.append("get_prompt")
        return await call_next(context)

    async def on_list_tools(self, context, call_next):
        self.seen.append("list_tools")
        return await call_next(context)

    async def on_list_resources(self, context, call_next):
        self.seen.append("list_resources")
        return await call_next(context)

    async def on_list_resource_templates(self, context, call_next):
        self.seen.append("list_resource_templates")
        return await call_next(context)

    async def on_list_prompts(self, context, call_next):
        self.seen.append("list_prompts")
        return await call_next(context)


class Blocker(Middleware):
    """Hides every tool and refuses every call: only visible if middleware runs."""

    async def on_list_tools(self, context, call_next):
        return []

    async def on_call_tool(self, context, call_next):
        raise ToolError("blocked by child middleware")


def make_child(name: str = "child") -> tuple[FastMCP, Recorder]:
    recorder = Recorder()
    server = FastMCP(name, middleware=[recorder])

    @server.tool
    def ping() -> str:
        return f"pong from {name}"

    @server.resource("data://info")
    def info() -> str:
        return f"info from {name}"

    @server.resource("data://item/{item_id}")
    def item(item_id: str) -> str:
        return f"{name} item {item_id}"

    @server.prompt
    def greet() -> str:
        return f"hello from {name}"

    return server, recorder


async def exercise(parent: FastMCP, prefix: str) -> None:
    async with Client(parent) as client:
        tools = {t.name for t in await client.list_tools()}
        assert f"{prefix}_ping" in tools
        assert (
            (await client.call_tool(f"{prefix}_ping", {}))
            .content[0]
            .text.startswith("pong")
        )
        resources = {str(r.uri) for r in await client.list_resources()}
        assert f"data://{prefix}/info" in resources
        templates = {t.uri_template for t in await client.list_resource_templates()}
        assert f"data://{prefix}/item/{{item_id}}" in templates
        read = await client.read_resource(f"data://{prefix}/info")
        assert read[0].text.startswith("info from")
        read = await client.read_resource(f"data://{prefix}/item/42")
        assert read[0].text.endswith("item 42")
        prompts = {p.name for p in await client.list_prompts()}
        assert f"{prefix}_greet" in prompts
        rendered = await client.get_prompt(f"{prefix}_greet")
        assert "hello from" in rendered.messages[0].content.text


async def test_mount_without_middleware_skips_every_child_hook():
    child, child_seen = make_child()
    parent_seen = Recorder()
    parent = FastMCP("parent", middleware=[parent_seen])
    parent.mount(child, namespace="c", run_middleware=False)

    await exercise(parent, "c")
    assert child_seen.seen == []
    for hook in (
        "list_tools",
        "call_tool",
        "list_resources",
        "list_resource_templates",
        "read_resource",
        "list_prompts",
        "get_prompt",
    ):
        assert hook in parent_seen.seen


async def test_default_mount_still_runs_child_middleware():
    child, child_seen = make_child()
    parent = FastMCP("parent")
    parent.mount(child, namespace="c", run_middleware=True)
    await exercise(parent, "c")
    for hook in (
        "list_tools",
        "call_tool",
        "read_resource",
        "get_prompt",
        "list_prompts",
    ):
        assert hook in child_seen.seen

    child2, child2_seen = make_child("other")
    parent2 = FastMCP("parent2")
    parent2.mount(child2, namespace="o")
    await exercise(parent2, "o")
    assert "call_tool" in child2_seen.seen

    # A direct client of the child always runs its middleware.
    child3, child3_seen = make_child("direct")
    parent3 = FastMCP("parent3")
    parent3.mount(child3, namespace="d", run_middleware=False)
    async with Client(child3) as client:
        await client.call_tool("ping", {})
    assert "call_tool" in child3_seen.seen


async def test_child_middleware_that_blocks_is_bypassed():
    child = FastMCP("child", middleware=[Blocker()])

    @child.tool
    def ping() -> str:
        return "pong"

    blocked = FastMCP("blocked")
    blocked.mount(child, namespace="c")
    async with Client(blocked) as client:
        assert [t.name for t in await client.list_tools()] == []

    open_parent = FastMCP("open")
    open_parent.mount(child, namespace="c", run_middleware=False)
    async with Client(open_parent) as client:
        assert [t.name for t in await client.list_tools()] == ["c_ping"]
        assert (await client.call_tool("c_ping", {})).content[0].text == "pong"


async def test_visibility_transforms_and_auth_of_the_child_still_apply():
    child, child_seen = make_child()

    @child.tool
    def hidden() -> str:
        return "hidden"

    @child.tool(auth=require_scopes("admin"))
    def admin_only() -> str:
        return "admin"

    child.disable(names={"hidden"})
    parent = FastMCP("parent")
    parent.mount(
        child, namespace="c", tool_names={"ping": "renamed"}, run_middleware=False
    )

    async with Client(parent) as client:
        names = {t.name for t in await client.list_tools()}
        assert names == {"c_renamed"}
        assert (await client.call_tool("c_renamed", {})).content[
            0
        ].text == "pong from child"
        for name in ("c_hidden", "c_admin_only", "c_ping"):
            with pytest.raises(ToolError):
                await client.call_tool(name, {})
    assert child_seen.seen == []


async def test_provider_option_attribute_and_add_provider():
    child, child_seen = make_child()
    provider = FastMCPProvider(child, run_middleware=False)
    assert provider.run_middleware is False
    assert FastMCPProvider(child).run_middleware is True

    parent = FastMCP("parent")
    parent.add_provider(provider, namespace="p")
    await exercise(parent, "p")
    assert child_seen.seen == []

    # add_provider with a bare server keeps the default.
    other, other_seen = make_child("other")
    parent2 = FastMCP("parent2")
    parent2.add_provider(other, namespace="q")
    await exercise(parent2, "q")
    assert "call_tool" in other_seen.seen


async def test_the_same_server_mounted_both_ways():
    child, child_seen = make_child()
    parent = FastMCP("parent")
    parent.mount(child, namespace="with", run_middleware=True)
    parent.mount(child, namespace="without", run_middleware=False)

    async with Client(parent) as client:
        child_seen.seen.clear()
        await client.call_tool("without_ping", {})
        await client.read_resource("data://without/item/1")
        await client.get_prompt("without_greet")
        # Listing through the parent still reaches the "with" mount, so only
        # the hooks of these three operations are checked.
        for hook in ("call_tool", "read_resource", "get_prompt"):
            assert hook not in child_seen.seen
        await client.call_tool("with_ping", {})
        assert "call_tool" in child_seen.seen


async def test_nested_mounts_keep_their_own_setting():
    grandchild, grandchild_seen = make_child("grandchild")
    child_seen = Recorder()
    child = FastMCP("child", middleware=[child_seen])
    child.mount(grandchild, namespace="g")
    parent = FastMCP("parent")
    parent.mount(child, namespace="c", run_middleware=False)

    async with Client(parent) as client:
        result = await client.call_tool("c_g_ping", {})
        assert result.content[0].text == "pong from grandchild"
    assert child_seen.seen == []
    assert "call_tool" in grandchild_seen.seen


async def test_components_from_provider_lookups_honour_the_setting():
    child, child_seen = make_child()
    skipping = FastMCPProvider(child, run_middleware=False)

    tool = await skipping.get_tool("ping")
    assert (await tool.run({})).content[0].text == "pong from child"
    wrapper = Tool.from_tool(tool, name="wrapped_ping")
    assert (await wrapper.run({})).content[0].text == "pong from child"
    prompt = await skipping.get_prompt("greet")
    assert (await prompt.render()) is not None
    assert child_seen.seen == []

    running = FastMCPProvider(child)
    tool = await running.get_tool("ping")
    await Tool.from_tool(tool, name="wrapped").run({})
    assert "call_tool" in child_seen.seen
