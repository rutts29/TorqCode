"""Hidden tests for alternative tool parameters, written from the task's prompt."""

import pytest

from fastmcp import Client, FastMCP
from fastmcp.exceptions import ValidationError
from fastmcp.server.context import Context
from fastmcp.tools.base import Tool


def decorators():
    from fastmcp.tools import exactly_one_of, require_one_of

    return require_one_of, exactly_one_of


def lookup_server():
    require_one_of, _ = decorators()
    server = FastMCP("demo")
    calls = []

    @server.tool
    @require_one_of("team_id", "club_id")
    def lookup(team_id: str | None = None, club_id: str | None = None, limit: int = 10) -> str:
        calls.append((team_id, club_id, limit))
        return f"{team_id}/{club_id}/{limit}"

    return server, calls


async def test_require_one_of_schema_at_top_level():
    server, _ = lookup_server()
    tool = await server.get_tool("lookup")
    assert tool.parameters["anyOf"] == [{"required": ["team_id"]}, {"required": ["club_id"]}]
    assert set(tool.parameters["properties"]) == {"team_id", "club_id", "limit"}
    assert "oneOf" not in tool.parameters and "allOf" not in tool.parameters


async def test_schema_reaches_clients():
    server, _ = lookup_server()
    async with Client(server) as client:
        tool = (await client.list_tools())[0]
    assert tool.input_schema["anyOf"] == [{"required": ["team_id"]}, {"required": ["club_id"]}]


async def test_exactly_one_of_schema():
    _, exactly_one_of = decorators()
    server = FastMCP("demo")

    @server.tool
    @exactly_one_of("a", "b", "c")
    def pick(a: int | None = None, b: int | None = None, c: int | None = None) -> str:
        return "ok"

    tool = await server.get_tool("pick")
    assert tool.parameters["oneOf"] == [{"required": ["a"]}, {"required": ["b"]}, {"required": ["c"]}]
    assert "anyOf" not in tool.parameters


async def test_several_groups_use_all_of_closest_decorator_first():
    require_one_of, exactly_one_of = decorators()
    server = FastMCP("demo")

    @server.tool
    @exactly_one_of("c", "d")
    @require_one_of("a", "b")
    def both(a: int | None = None, b: int | None = None, c: int | None = None, d: int | None = None) -> str:
        return "ok"

    tool = await server.get_tool("both")
    assert tool.parameters["allOf"] == [
        {"anyOf": [{"required": ["a"]}, {"required": ["b"]}]},
        {"oneOf": [{"required": ["c"]}, {"required": ["d"]}]},
    ]
    assert "anyOf" not in tool.parameters and "oneOf" not in tool.parameters


def test_decorator_returns_the_same_function_and_checks_its_arguments():
    require_one_of, exactly_one_of = decorators()

    def fn(a: int | None = None, b: int | None = None) -> None: ...

    assert require_one_of("a", "b")(fn) is fn
    assert exactly_one_of("a", "b")(fn) is fn
    for decorator in (require_one_of, exactly_one_of):
        with pytest.raises(ValueError):
            decorator()
        with pytest.raises(ValueError):
            decorator("a")


def test_unknown_injected_and_required_parameters_are_rejected_at_creation():
    require_one_of, _ = decorators()

    @require_one_of("a", "nope")
    def unknown(a: int | None = None) -> None: ...

    @require_one_of("a", "ctx")
    def injected(ctx: Context, a: int | None = None) -> None: ...

    @require_one_of("a", "b")
    def required(a: int, b: int | None = None) -> None: ...

    with pytest.raises(ValueError, match="nope"):
        Tool.from_function(unknown)
    with pytest.raises(ValueError, match="ctx"):
        Tool.from_function(injected)
    with pytest.raises(ValueError, match="'?a'?"):
        Tool.from_function(required)


async def test_any_alternative_satisfies_require_one_of():
    server, calls = lookup_server()
    async with Client(server) as client:
        assert (await client.call_tool("lookup", {"team_id": "t"})).data == "t/None/10"
        assert (await client.call_tool("lookup", {"club_id": "c", "limit": 2})).data == "None/c/2"
        assert (await client.call_tool("lookup", {"team_id": "t", "club_id": "c"})).data == "t/c/10"
    assert len(calls) == 3


async def test_missing_all_fails_before_the_body_runs_and_names_the_group():
    server, calls = lookup_server()
    with pytest.raises(ValidationError) as exc:
        await server.call_tool("lookup", {"limit": 1})
    assert "team_id" in str(exc.value) and "club_id" in str(exc.value)
    assert calls == []

    async with Client(server) as client:
        with pytest.raises(Exception, match="team_id"):
            await client.call_tool("lookup", {})
    assert calls == []


async def test_explicit_null_counts_as_not_given():
    server, calls = lookup_server()
    with pytest.raises(ValidationError):
        await server.call_tool("lookup", {"team_id": None, "club_id": None})
    assert calls == []
    result = await server.call_tool("lookup", {"team_id": None, "club_id": "c"})
    assert result.content[0].text == "None/c/10"


async def test_exactly_one_rejects_none_and_more_than_one():
    _, exactly_one_of = decorators()
    server = FastMCP("demo")
    calls = []

    @server.tool
    @exactly_one_of("a", "b")
    def pick(a: int | None = None, b: int | None = None) -> str:
        calls.append((a, b))
        return "ok"

    with pytest.raises(ValidationError, match="a.*b|b.*a"):
        await server.call_tool("pick", {})
    with pytest.raises(ValidationError, match="a.*b|b.*a"):
        await server.call_tool("pick", {"a": 1, "b": 2})
    assert calls == []
    assert (await server.call_tool("pick", {"a": 1, "b": None})).content[0].text == "ok"
    assert calls == [(1, None)]


async def test_every_group_is_checked():
    require_one_of, exactly_one_of = decorators()
    server = FastMCP("demo")

    @server.tool
    @exactly_one_of("c", "d")
    @require_one_of("a", "b")
    def both(a: int | None = None, b: int | None = None, c: int | None = None, d: int | None = None) -> str:
        return "ok"

    with pytest.raises(ValidationError, match="c"):
        await server.call_tool("both", {"a": 1})
    with pytest.raises(ValidationError, match="a"):
        await server.call_tool("both", {"c": 1})
    assert (await server.call_tool("both", {"b": 1, "d": 2})).content[0].text == "ok"


async def test_enforced_through_a_mount_and_with_tool_from_function():
    require_one_of, _ = decorators()

    @require_one_of("a", "b")
    def plain(a: int | None = None, b: int | None = None) -> str:
        return "ok"

    tool = Tool.from_function(plain)
    assert tool.parameters["anyOf"] == [{"required": ["a"]}, {"required": ["b"]}]
    with pytest.raises(ValidationError):
        await tool.run({})

    child = FastMCP("child")
    child.tool(plain)
    parent = FastMCP("parent")
    parent.mount(child, namespace="c")
    async with Client(parent) as client:
        with pytest.raises(Exception, match="a"):
            await client.call_tool("c_plain", {})
        assert (await client.call_tool("c_plain", {"a": 1})).data == "ok"
