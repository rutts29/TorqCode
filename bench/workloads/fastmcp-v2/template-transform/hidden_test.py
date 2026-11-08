"""Hidden tests for resource template transformation, written from the task's prompt."""

import json

import pytest
from mcp import MCPError

from fastmcp import Client, FastMCP
from fastmcp.exceptions import NotFoundError, ResourceError
from fastmcp.resources import ResourceTemplate


def weather_template() -> ResourceTemplate:
    def weather(city: str) -> str:
        return f"weather in {city}"

    return ResourceTemplate.from_function(
        weather, uri_template="weather://{city}/current", name="weather"
    )


def search_fn(query: str, limit: int = 10, lang: str = "en") -> str:
    return json.dumps({"query": query, "limit": limit, "lang": lang})


def search_template() -> ResourceTemplate:
    return ResourceTemplate.from_function(
        search_fn, uri_template="search://{query}{?limit,lang}", name="search"
    )


async def read_text(server: FastMCP, uri: str) -> str:
    async with Client(server) as client:
        contents = await client.read_resource(uri)
    return contents[0].text


async def test_rename_rewrites_uri_and_schema_and_reads_through_the_parent():
    from fastmcp.resources.template_transform import (
        TemplateArgTransform,
        TransformedResourceTemplate,
    )
    parent = weather_template()
    transformed = TransformedResourceTemplate.from_template(
        parent,
        name="forecast",
        arguments={
            "city": TemplateArgTransform(name="location", description="City name")
        },
    )
    assert transformed.uri_template == "weather://{location}/current"
    assert transformed.name == "forecast"
    assert transformed.parent is parent
    assert parent.uri_template == "weather://{city}/current"
    props = transformed.parameters["properties"]
    assert "city" not in props
    assert props["location"]["description"] == "City name"
    assert transformed.parameters.get("required") == ["location"]

    mcp = FastMCP()
    mcp.add_template(transformed)
    assert await read_text(mcp, "weather://paris/current") == "weather in paris"
    async with Client(mcp) as client:
        [listed] = await client.list_resource_templates()
        assert listed.uri_template == "weather://{location}/current"
        assert listed.name == "forecast"


async def test_hidden_query_parameter_gets_its_default():
    from fastmcp.resources.template_transform import (
        TemplateArgTransform,
        TransformedResourceTemplate,
    )
    transformed = TransformedResourceTemplate.from_template(
        search_template(),
        arguments={
            "query": TemplateArgTransform(name="q"),
            "lang": TemplateArgTransform(hide=True, default="de"),
        },
    )
    assert transformed.uri_template == "search://{q}{?limit}"
    assert set(transformed.parameters["properties"]) == {"q", "limit"}

    mcp = FastMCP()
    mcp.add_template(transformed)
    data = json.loads(await read_text(mcp, "search://cats?limit=3"))
    assert data == {"query": "cats", "limit": 3, "lang": "de"}
    data = json.loads(await read_text(mcp, "search://dogs"))
    assert data == {"query": "dogs", "limit": 10, "lang": "de"}

    # Hiding the only query parameter drops the whole expression.
    def item(item_id: str, verbose: bool = False) -> str:
        return f"{item_id}:{verbose}"

    only = TransformedResourceTemplate.from_template(
        ResourceTemplate.from_function(
            item, uri_template="items://{item_id}{?verbose}"
        ),
        arguments={"verbose": TemplateArgTransform(hide=True, default=True)},
    )
    assert only.uri_template == "items://{item_id}"
    mcp2 = FastMCP()
    mcp2.add_template(only)
    assert await read_text(mcp2, "items://abc") == "abc:True"


async def test_visible_query_default_and_explicit_uri_template():
    from fastmcp.resources.template_transform import (
        TemplateArgTransform,
        TransformedResourceTemplate,
    )
    with_default = TransformedResourceTemplate.from_template(
        search_template(),
        arguments={"limit": TemplateArgTransform(default=25)},
    )
    assert with_default.uri_template == "search://{query}{?limit,lang}"
    mcp = FastMCP()
    mcp.add_template(with_default)
    assert json.loads(await read_text(mcp, "search://x"))["limit"] == 25
    assert json.loads(await read_text(mcp, "search://x?limit=2"))["limit"] == 2

    def repo(owner: str, name: str) -> str:
        return f"{owner}/{name}"

    explicit = TransformedResourceTemplate.from_template(
        ResourceTemplate.from_function(repo, uri_template="repo://{owner}/{name}"),
        uri_template="acme://repos/{repo_name}",
        arguments={
            "owner": TemplateArgTransform(hide=True, default="acme"),
            "name": TemplateArgTransform(name="repo_name"),
        },
    )
    assert explicit.uri_template == "acme://repos/{repo_name}"
    mcp2 = FastMCP()
    mcp2.add_template(explicit)
    assert await read_text(mcp2, "acme://repos/rocket") == "acme/rocket"


async def test_invalid_configurations_raise_value_error():
    from fastmcp.resources.template_transform import (
        TemplateArgTransform,
        TransformedResourceTemplate,
    )
    ok = TransformedResourceTemplate.from_template(
        search_template(),
        arguments={"lang": TemplateArgTransform(hide=True, default="fr")},
    )
    assert ok.uri_template == "search://{query}{?limit}"

    bad_cases = [
        dict(arguments={"nope": TemplateArgTransform(name="x")}),
        dict(arguments={"lang": TemplateArgTransform(hide=True)}),
        dict(arguments={"query": TemplateArgTransform(hide=True, default="q")}),
        dict(arguments={"query": TemplateArgTransform(default="q")}),
        dict(arguments={"limit": TemplateArgTransform(name="lang")}),
        dict(
            arguments={
                "query": TemplateArgTransform(name="q"),
                "limit": TemplateArgTransform(name="q"),
            }
        ),
        dict(uri_template="search://{query}/{other}"),
        dict(uri_template="search://{query}"),
    ]
    for kwargs in bad_cases:
        with pytest.raises(ValueError):
            TransformedResourceTemplate.from_template(search_template(), **kwargs)


async def test_overrides_and_kept_fields():
    from fastmcp.resources.template_transform import (
        TemplateArgTransform,
        TransformedResourceTemplate,
    )
    parent = ResourceTemplate.from_function(
        search_fn,
        uri_template="search://{query}{?limit,lang}",
        name="search",
        version="2",
        title="Search",
        description="Find things",
        tags={"core"},
    )
    same = TransformedResourceTemplate.from_template(parent)
    assert (same.name, same.title, same.description, same.version) == (
        "search",
        "Search",
        "Find things",
        "2",
    )
    assert same.uri_template == parent.uri_template

    changed = TransformedResourceTemplate.from_template(
        parent,
        name="lookup",
        title="Lookup",
        description="Look things up",
        mime_type="application/json",
        tags={"extra"},
        meta={"team": "docs"},
    )
    assert changed.name == "lookup"
    assert changed.title == "Lookup"
    assert changed.description == "Look things up"
    assert changed.mime_type == "application/json"
    assert changed.tags == {"extra"}
    assert changed.meta == {"team": "docs"}
    assert changed.version == "2"
    assert parent.name == "search" and parent.tags == {"core"}

    # Transforming a transformed template works too.
    twice = TransformedResourceTemplate.from_template(
        TransformedResourceTemplate.from_template(
            parent, arguments={"query": TemplateArgTransform(name="q")}
        ),
        arguments={
            "q": TemplateArgTransform(name="terms"),
            "lang": TemplateArgTransform(hide=True, default="it"),
        },
    )
    assert twice.uri_template == "search://{terms}{?limit}"
    mcp = FastMCP()
    mcp.add_template(twice)
    data = json.loads(await read_text(mcp, "search://pasta?limit=1"))
    assert data == {"query": "pasta", "limit": 1, "lang": "it"}


async def test_server_transform_replaces_the_template():
    from fastmcp.resources.template_transform import (
        ResourceTemplateTransformConfig,
        TemplateArgTransform,
    )
    from fastmcp.server.transforms.template_transform import ResourceTemplateTransform
    mcp = FastMCP()
    mcp.add_template(weather_template())
    mcp.add_template(search_template())
    config = ResourceTemplateTransformConfig(
        name="forecast", arguments={"city": TemplateArgTransform(name="place")}
    )
    assert config.apply(weather_template()).uri_template == "weather://{place}/current"
    mcp.add_transform(ResourceTemplateTransform({"weather://{city}/current": config}))

    async with Client(mcp) as client:
        listed = {
            t.uri_template: t.name for t in await client.list_resource_templates()
        }
        assert listed == {
            "weather://{place}/current": "forecast",
            "search://{query}{?limit,lang}": "search",
        }
        contents = await client.read_resource("weather://oslo/current")
        assert contents[0].text == "weather in oslo"
        contents = await client.read_resource("search://a")
        assert json.loads(contents[0].text)["query"] == "a"

    template = await mcp.get_resource_template("weather://oslo/current")
    assert template is not None
    assert template.uri_template == "weather://{place}/current"

    # A new URI shape: the original form no longer resolves.
    moved = FastMCP()
    moved.add_template(weather_template())
    moved.add_transform(
        ResourceTemplateTransform(
            {
                "weather://{city}/current": ResourceTemplateTransformConfig(
                    uri_template="forecast://{place}",
                    arguments={"city": TemplateArgTransform(name="place")},
                )
            }
        )
    )
    assert (await moved.read_resource("forecast://oslo")).contents[
        0
    ].content == "weather in oslo"
    with pytest.raises((NotFoundError, ResourceError, MCPError)):
        await moved.read_resource("weather://oslo/current")
    assert await moved.get_resource_template("weather://oslo/current") is None


async def test_server_transform_through_a_mount_and_duplicate_targets():
    from fastmcp.resources.template_transform import (
        ResourceTemplateTransformConfig,
        TemplateArgTransform,
    )
    from fastmcp.server.transforms.template_transform import ResourceTemplateTransform
    child = FastMCP("child")
    calls: list[str] = []

    @child.resource("weather://{city}/current")
    def weather(city: str) -> str:
        calls.append(city)
        return f"child weather in {city}"

    parent = FastMCP("parent")
    parent.mount(child, namespace="c")
    parent.add_transform(
        ResourceTemplateTransform(
            {
                "weather://c/{city}/current": ResourceTemplateTransformConfig(
                    arguments={"city": TemplateArgTransform(name="town")}
                )
            }
        )
    )
    async with Client(parent) as client:
        [listed] = await client.list_resource_templates()
        assert listed.uri_template == "weather://c/{town}/current"
        contents = await client.read_resource("weather://c/rome/current")
        assert contents[0].text == "child weather in rome"
    assert calls == ["rome"]

    ResourceTemplateTransform(
        {
            "a://{x}": ResourceTemplateTransformConfig(
                arguments={"x": TemplateArgTransform(name="y")}
            )
        }
    )
    with pytest.raises(ValueError):
        ResourceTemplateTransform(
            {
                "a://{x}": ResourceTemplateTransformConfig(
                    arguments={"x": TemplateArgTransform(name="z")}
                ),
                "a://{y}": ResourceTemplateTransformConfig(
                    arguments={"y": TemplateArgTransform(name="z")}
                ),
            }
        )
