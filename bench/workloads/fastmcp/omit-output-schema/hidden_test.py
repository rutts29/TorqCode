"""Hidden tests for the server-wide output schema switch, written from the task's prompt."""

from fastmcp import Client, FastMCP
from fastmcp.server.providers import FastMCPProvider
from fastmcp.settings import Settings
from fastmcp.tools.base import Tool
from fastmcp.utilities.tests import temporary_settings


def with_tools(server: FastMCP) -> FastMCP:
    @server.tool
    def add(a: int, b: int) -> int:
        return a + b

    @server.tool
    def info() -> dict[str, int]:
        return {"x": 1}

    @server.tool(output_schema={"type": "object", "properties": {"y": {"type": "integer"}}})
    def explicit() -> dict[str, int]:
        return {"y": 2}

    return server


async def test_on_lists_no_output_schema_and_off_still_does():
    on = with_tools(FastMCP("on", omit_output_schema=True))
    off = with_tools(FastMCP("off", omit_output_schema=False))
    async with Client(on) as client:
        tools = await client.list_tools()
        assert len(tools) == 3
        assert [t.name for t in tools if t.output_schema is not None] == []
    async with Client(off) as client:
        tools = {t.name: t for t in await client.list_tools()}
        assert tools["add"].output_schema is not None
        assert tools["explicit"].output_schema is not None


async def test_server_level_accessors_show_no_schema():
    server = with_tools(FastMCP("on", omit_output_schema=True))
    assert server.omit_output_schema is True
    assert {t.output_schema for t in await server.list_tools()} == {None}
    tool = await server.get_tool("explicit")
    assert tool is not None and tool.output_schema is None


async def test_non_dict_result_has_text_and_no_structured_content():
    server = with_tools(FastMCP("on", omit_output_schema=True))
    async with Client(server) as client:
        result = await client.call_tool("add", {"a": 1, "b": 2})
    assert result.content[0].text == "3"
    assert result.structured_content is None


async def test_dict_result_keeps_structured_content_unwrapped():
    server = with_tools(FastMCP("on", omit_output_schema=True))
    async with Client(server) as client:
        assert (await client.call_tool("info", {})).structured_content == {"x": 1}
        assert (await client.call_tool("explicit", {})).structured_content == {"y": 2}


async def test_setting_is_the_default_and_the_constructor_overrides_it():
    assert FastMCP("plain").omit_output_schema is False
    with temporary_settings(omit_output_schema=True):
        follows = with_tools(FastMCP("follows"))
        overridden = with_tools(FastMCP("overridden", omit_output_schema=False))
        assert follows.omit_output_schema is True
        assert overridden.omit_output_schema is False
        assert {t.output_schema for t in await follows.list_tools()} == {None}
        assert (await overridden.get_tool("add")).output_schema is not None
    forced = FastMCP("forced", omit_output_schema=True)
    assert forced.omit_output_schema is True


def test_environment_variable_sets_the_setting(monkeypatch):
    assert Settings().omit_output_schema is False
    monkeypatch.setenv("FASTMCP_OMIT_OUTPUT_SCHEMA", "true")
    assert Settings().omit_output_schema is True


def test_setting_is_read_at_construction():
    with temporary_settings(omit_output_schema=True):
        server = FastMCP("early")
    assert server.omit_output_schema is True


async def test_parent_hides_schemas_of_a_mounted_child():
    child = with_tools(FastMCP("child"))
    parent = FastMCP("parent", omit_output_schema=True)
    parent.mount(child, namespace="c")
    async with Client(parent) as client:
        tools = await client.list_tools()
        assert {t.name for t in tools} == {"c_add", "c_info", "c_explicit"}
        assert {t.output_schema for t in tools} == {None}
        assert (await client.call_tool("c_info", {})).structured_content == {"x": 1}
    async with Client(child) as client:
        assert {t.name: t for t in await client.list_tools()}["add"].output_schema is not None


async def test_child_with_option_on_under_a_parent_with_it_off():
    child = with_tools(FastMCP("child", omit_output_schema=True))
    parent = with_tools(FastMCP("parent", omit_output_schema=False))
    parent.mount(child, namespace="c")
    async with Client(parent) as client:
        tools = {t.name: t for t in await client.list_tools()}
        assert tools["c_add"].output_schema is None
        assert tools["add"].output_schema is not None


async def test_add_provider_tools_are_covered():
    provider_server = with_tools(FastMCP("source"))
    server = FastMCP("on", omit_output_schema=True)
    server.add_provider(FastMCPProvider(provider_server))
    async with Client(server) as client:
        tools = await client.list_tools()
        assert len(tools) == 3
        assert {t.output_schema for t in tools} == {None}


async def test_transformed_tool_with_output_schema_false_has_no_structured_content():
    def info() -> dict[str, int]:
        return {"x": 1}

    parent = Tool.from_function(info)
    server = FastMCP("demo")
    server.add_tool(Tool.from_tool(parent, name="stripped", output_schema=False))
    server.add_tool(Tool.from_tool(parent, name="none_only", output_schema=None))
    server.add_tool(Tool.from_tool(parent, name="inherits"))

    async with Client(server) as client:
        tools = {t.name: t for t in await client.list_tools()}
        assert tools["stripped"].output_schema is None
        assert tools["none_only"].output_schema is None
        assert tools["inherits"].output_schema is not None

        stripped = await client.call_tool("stripped", {})
        assert stripped.structured_content is None
        assert '"x"' in stripped.content[0].text

        kept = await client.call_tool("none_only", {})
        assert kept.structured_content == {"x": 1}


async def test_transformed_tool_with_output_schema_false_on_a_non_dict_tool():
    def add(a: int, b: int) -> int:
        return a + b

    tool = Tool.from_tool(Tool.from_function(add), output_schema=False)
    assert tool.output_schema is None
    result = await tool.run({"a": 2, "b": 3})
    assert result.structured_content is None
    assert result.content[0].text == "5"
