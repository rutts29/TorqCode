"""Hidden tests for a pluggable Context class, written from the task's prompt."""

import pytest

from fastmcp import Client, FastMCP
from fastmcp.server.context import Context
from fastmcp.server.dependencies import get_context
from fastmcp.server.middleware import Middleware


class AppContext(Context):
    @property
    def marker(self) -> str:
        return "app"


class ChildContext(Context):
    @property
    def marker(self) -> str:
        return "child"


async def test_default_class_is_exactly_context():
    server = FastMCP("demo")
    assert server.context_class is Context
    assert type(server.make_context()) is Context

    @server.tool
    def which(ctx: Context) -> str:
        return type(ctx).__name__

    async with Client(server) as client:
        assert (await client.call_tool("which", {})).data == "Context"


def test_constructor_rejects_anything_that_is_not_a_context_class():
    assert FastMCP("fine", context_class=AppContext).context_class is AppContext
    for bad in (dict, "Context", 3, Context(FastMCP("x"))):
        with pytest.raises(TypeError):
            FastMCP("demo", context_class=bad)


def test_make_context_uses_the_class_and_passes_its_arguments():
    received = {}

    class Recording(Context):
        def __init__(self, fastmcp, session=None, *, task_id=None, origin_request_id=None):
            received.update(session=session, task_id=task_id, origin=origin_request_id)
            super().__init__(fastmcp, session, task_id=task_id, origin_request_id=origin_request_id)

    server = FastMCP("demo", context_class=Recording)
    assert server.context_class is Recording
    first = server.make_context()
    second = server.make_context(task_id="t1", origin_request_id="r1")
    assert type(first) is Recording
    assert first is not second
    assert first.fastmcp is server
    assert received == {"session": None, "task_id": "t1", "origin": "r1"}


async def test_tool_receives_the_class_under_either_annotation():
    server = FastMCP("demo", context_class=AppContext)

    @server.tool
    def plain(ctx: Context) -> str:
        return f"{type(ctx).__name__}:{ctx.marker}"

    @server.tool
    def specific(ctx: AppContext) -> str:
        return f"{type(ctx).__name__}:{ctx.marker}"

    async with Client(server) as client:
        assert (await client.call_tool("plain", {})).data == "AppContext:app"
        assert (await client.call_tool("specific", {})).data == "AppContext:app"
        names = {t.name: t for t in await client.list_tools()}
        assert "ctx" not in names["specific"].input_schema.get("properties", {})


async def test_get_context_returns_the_class():
    server = FastMCP("demo", context_class=AppContext)

    @server.tool
    def via_dependency() -> str:
        return type(get_context()).__name__

    async with Client(server) as client:
        assert (await client.call_tool("via_dependency", {})).data == "AppContext"


async def test_resources_templates_and_prompts_receive_the_class():
    server = FastMCP("demo", context_class=AppContext)

    @server.resource("data://fixed")
    def fixed(ctx: AppContext) -> str:
        return type(ctx).__name__

    @server.resource("data://item/{item_id}")
    def item(item_id: str, ctx: Context) -> str:
        return f"{item_id}:{type(ctx).__name__}"

    @server.prompt
    def ask(ctx: AppContext) -> str:
        return type(ctx).__name__

    async with Client(server) as client:
        assert (await client.read_resource("data://fixed"))[0].text == "AppContext"
        assert (await client.read_resource("data://item/7"))[0].text == "7:AppContext"
        prompt = await client.get_prompt("ask")
        assert prompt.messages[0].content.text == "AppContext"


async def test_middleware_sees_the_class_on_every_path():
    seen: list[str] = []

    class Spy(Middleware):
        async def on_message(self, context, call_next):
            if context.fastmcp_context is not None:
                seen.append(type(context.fastmcp_context).__name__)
            return await call_next(context)

    server = FastMCP("demo", context_class=AppContext, middleware=[Spy()])

    @server.tool
    def t() -> str:
        return "ok"

    async with Client(server) as client:
        await client.list_tools()
        await client.call_tool("t", {})

    assert len(seen) >= 2
    assert set(seen) == {"AppContext"}


async def test_override_takes_effect_where_the_library_calls_it():
    logged: list[str] = []

    class Capturing(Context):
        async def log(self, message, level=None, logger_name=None, extra=None):
            logged.append(message)

    server = FastMCP("demo", context_class=Capturing)

    @server.tool
    async def talk(ctx: Context) -> str:
        await ctx.info("hello")
        return "done"

    async with Client(server) as client:
        assert (await client.call_tool("talk", {})).data == "done"
    assert logged == ["hello"]


async def test_request_state_crosses_from_middleware_to_the_tool():
    class Setter(Middleware):
        async def on_call_tool(self, context, call_next):
            await context.fastmcp_context.set_state("who", "middleware", serializable=False)
            return await call_next(context)

    server = FastMCP("demo", context_class=AppContext, middleware=[Setter()])

    @server.tool
    async def read(ctx: AppContext) -> str:
        return await ctx.get_state("who")

    async with Client(server) as client:
        assert (await client.call_tool("read", {})).data == "middleware"


async def test_mounted_child_uses_its_own_class():
    seen_by_parent: list[str] = []

    class Spy(Middleware):
        async def on_call_tool(self, context, call_next):
            seen_by_parent.append(type(context.fastmcp_context).__name__)
            return await call_next(context)

    parent = FastMCP("parent", context_class=AppContext, middleware=[Spy()])
    child = FastMCP("child", context_class=ChildContext)
    plain_child = FastMCP("plain")

    @child.tool
    def in_child(ctx: Context) -> str:
        return f"{type(ctx).__name__}:{ctx.marker}"

    @plain_child.tool
    def in_plain(ctx: Context) -> str:
        return type(ctx).__name__

    parent.mount(child, namespace="c")
    parent.mount(plain_child, namespace="p")

    async with Client(parent) as client:
        assert (await client.call_tool("c_in_child", {})).data == "ChildContext:child"
        assert (await client.call_tool("p_in_plain", {})).data == "Context"
    assert seen_by_parent == ["AppContext", "AppContext"]
