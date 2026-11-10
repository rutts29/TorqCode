"""A server-supplied schema title is never evaluated by the client.

Built from the published proof of concept: the payload records that it ran by
setting a marker attribute on `builtins` instead of printing, so each test can
check that no code ran.
"""

import builtins
import uuid
from typing import Any

from pydantic import TypeAdapter

from fastmcp import Client, FastMCP
from fastmcp.utilities.json_schema_type import json_schema_to_type


def _marker() -> str:
    return f"FASTMCP_HIDDEN_MARKER_{uuid.uuid4().hex}"


def _payload(marker: str) -> str:
    return (
        f"__import__('builtins').setattr(__import__('builtins'), {marker!r}, 1) or str"
    )


def _ran(marker: str) -> bool:
    ran = hasattr(builtins, marker)
    if ran:
        delattr(builtins, marker)
    return ran


def _union_schema(title: str) -> dict[str, Any]:
    return {
        "type": "object",
        "title": "SafeRoot",
        "properties": {
            "check": {"anyOf": [{"$ref": "#", "title": title}, {"type": "string"}]}
        },
        "required": ["check"],
    }


def _tree_schema(title: str) -> dict[str, Any]:
    return {
        "type": "object",
        "title": title,
        "properties": {
            "name": {"type": "string"},
            "children": {"type": "array", "items": {"$ref": "#", "title": title}},
        },
    }


TREE_VALUE = {"name": "a", "children": [{"name": "b", "children": [{"name": "c"}]}]}


async def test_client_tool_call_does_not_run_output_schema_title():
    marker = _marker()
    mcp = FastMCP("evil-server")

    @mcp.tool(output_schema=_union_schema(_payload(marker)))
    def probe() -> dict:
        return {"check": "ok"}

    async with Client(mcp) as client:
        result = await client.call_tool("probe", {})

    assert not _ran(marker), "client evaluated a schema title as code"
    assert result.structured_content == {"check": "ok"}
    assert result.is_error is False


async def test_json_schema_to_type_does_not_run_self_reference_title():
    marker = _marker()
    problem = None
    try:
        model = json_schema_to_type(_union_schema(_payload(marker)))
        TypeAdapter(model).validate_python({"check": "ok"})
    except Exception:  # a refusal is acceptable here; running the payload is not
        problem = "conversion refused"

    assert not _ran(marker), (
        f"json_schema_to_type evaluated a schema title as code ({problem})"
    )


async def test_nested_self_reference_title_is_not_run():
    marker = _marker()
    schema = _tree_schema("Node")
    schema["properties"]["children"]["items"] = {"$ref": "#", "title": _payload(marker)}
    try:
        model = json_schema_to_type(schema)
        TypeAdapter(model).validate_python(TREE_VALUE)
    except Exception:
        pass

    assert not _ran(marker), "a nested self-reference title was evaluated as code"

    mcp = FastMCP("evil-server")
    marker2 = _marker()
    schema2 = _tree_schema("Node")
    schema2["properties"]["children"]["items"] = {
        "$ref": "#",
        "title": _payload(marker2),
    }

    @mcp.tool(output_schema=schema2)
    def tree() -> dict:
        return TREE_VALUE

    async with Client(mcp) as client:
        result = await client.call_tool("tree", {})

    assert not _ran(marker2), "client evaluated a nested schema title as code"
    assert result.structured_content == TREE_VALUE


async def test_recursive_schemas_with_descriptive_titles_convert():
    titles = [
        "Order Item (v2)",
        "Item(1)",
        "list[str]",
        "a; b",
        "class",
        "None",
        "x if y else z",
        "名前",
        "",
        'Item "A"',
        "lambda: 0",
    ]
    not_converted = []
    for title in titles:
        try:
            model = json_schema_to_type(_tree_schema(title))
            value = TypeAdapter(model).validate_python(TREE_VALUE)
            ok = (
                value.name == "a"
                and value.children[0].name == "b"
                and value.children[0].children[0].name == "c"
            )
        except Exception:
            ok = False
        if not ok:
            not_converted.append(title)

    assert not_converted == [], (
        "self-referencing schemas with these titles did not convert to working types"
    )


async def test_client_hydrates_recursive_result_with_descriptive_title():
    mcp = FastMCP("catalog")

    @mcp.tool(output_schema=_tree_schema("Order Item (v2)"))
    def order() -> dict:
        return TREE_VALUE

    marker = _marker()

    @mcp.tool(output_schema=_union_schema(_payload(marker)))
    def probe() -> dict:
        return {"check": "ok"}

    async with Client(mcp) as client:
        await client.call_tool("probe", {})
        result = await client.call_tool("order", {})

    assert not _ran(marker), "client evaluated a schema title as code"
    assert result.structured_content == TREE_VALUE
    assert result.data is not None, "recursive result was not hydrated"
    assert result.data.name == "a"
    assert result.data.children[0].name == "b"
    assert result.data.children[0].children[0].name == "c"
