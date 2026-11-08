"""Hidden tests for reloading an OpenAPI provider, written from the task's prompt."""

import copy
import json

import anyio
import httpx2
import pytest

from fastmcp import Client, Context, FastMCP
from fastmcp.client.messages import MessageHandler
from fastmcp.exceptions import ToolError
from fastmcp.server.providers.openapi import MCPType, OpenAPIProvider, RouteMap

pytestmark = pytest.mark.timeout(30)

ROUTES = [
    RouteMap(
        methods=["GET"], pattern=r".*\{.*\}.*", mcp_type=MCPType.RESOURCE_TEMPLATE
    ),
    RouteMap(methods=["GET"], mcp_type=MCPType.RESOURCE),
]


def op(operation_id: str, description: str = "", params: list[str] = ()) -> dict:
    return {
        "operationId": operation_id,
        "description": description or operation_id,
        "parameters": [
            {"name": p, "in": "path", "required": True, "schema": {"type": "string"}}
            for p in params
        ],
        "responses": {"200": {"description": "OK"}},
    }


SPEC_V1 = {
    "openapi": "3.1.0",
    "info": {"title": "Users", "version": "1"},
    "servers": [{"url": "https://ignored.example.test"}],
    "paths": {
        "/users": {"post": op("create_user")},
        "/users/{user_id}": {"get": op("get_user", params=["user_id"])},
        "/status": {"get": op("status", "Service status")},
        "/slow": {"post": op("slow")},
    },
}

SPEC_V2 = {
    "openapi": "3.1.0",
    "info": {"title": "Users", "version": "2"},
    "paths": {
        "/v2/users/{user_id}": {
            "get": op("get_user", params=["user_id"]),
            "delete": op("delete_user", params=["user_id"]),
        },
        "/status": {"get": op("status", "Service status, now with uptime")},
        "/slow": {"post": op("slow")},
    },
}


class Upstream:
    def __init__(self) -> None:
        self.seen: list[tuple[str, str, str]] = []
        self.gate: anyio.Event | None = None

    async def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.seen.append((request.method, request.url.host, request.url.path))
        if request.url.path == "/slow" and self.gate is not None:
            await self.gate.wait()
        return httpx2.Response(
            200, json={"method": request.method, "path": request.url.path}
        )

    def client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            base_url="https://api.example.test",
            transport=httpx2.MockTransport(self.handler),
        )


def provider_and_server(
    upstream: Upstream, **kwargs
) -> tuple[OpenAPIProvider, FastMCP]:
    provider = OpenAPIProvider(
        openapi_spec=SPEC_V1, client=upstream.client(), route_maps=ROUTES, **kwargs
    )
    server = FastMCP("api")
    server.add_provider(provider)
    return provider, server


async def catalog(server: FastMCP) -> tuple[set[str], set[str], set[str]]:
    async with Client(server) as client:
        tools = {t.name for t in await client.list_tools()}
        resources = {str(r.uri) for r in await client.list_resources()}
        templates = {t.uri_template for t in await client.list_resource_templates()}
    return tools, resources, templates


async def test_refresh_switches_components_and_reports_changes():
    from fastmcp.server.providers.openapi import SpecChanges
    upstream = Upstream()
    provider, server = provider_and_server(upstream)
    assert await catalog(server) == (
        {"create_user", "slow"},
        {"resource://status"},
        {"resource://get_user/{user_id}"},
    )

    changes = await provider.refresh(SPEC_V2)
    assert isinstance(changes, SpecChanges)
    assert changes.added == ["tool:delete_user"]
    assert changes.removed == ["tool:create_user"]
    assert changes.changed == [
        "resource:resource://status",
        "template:resource://get_user/{user_id}",
    ]
    assert changes.has_changes is True

    assert await catalog(server) == (
        {"delete_user", "slow"},
        {"resource://status"},
        {"resource://get_user/{user_id}"},
    )
    async with Client(server) as client:
        await client.call_tool("delete_user", {"user_id": "7"})
        await client.read_resource("resource://get_user/7")
        with pytest.raises(ToolError):
            await client.call_tool("create_user", {})
    assert ("DELETE", "api.example.test", "/v2/users/7") in upstream.seen
    assert ("GET", "api.example.test", "/v2/users/7") in upstream.seen


async def test_same_spec_changes_nothing_and_names_stay_stable():
    from fastmcp.server.providers.openapi import SpecChanges
    spec = copy.deepcopy(SPEC_V1)
    spec["paths"]["/other"] = {"post": op("create_user")}
    upstream = Upstream()
    provider = OpenAPIProvider(openapi_spec=spec, client=upstream.client())
    names = sorted(t.name for t in await provider.list_tools())
    assert "create_user_2" in names

    for _ in range(2):
        changes = await provider.refresh(copy.deepcopy(spec))
        assert changes == SpecChanges(added=[], removed=[], changed=[])
        assert changes.has_changes is False
        assert sorted(t.name for t in await provider.list_tools()) == names


async def test_invalid_spec_keeps_the_previous_components():
    upstream = Upstream()
    provider, server = provider_and_server(upstream)
    before = await catalog(server)
    for bad in (
        {"openapi": "3.1.0"},
        {"openapi": "3.1.0", "info": {"title": "t", "version": "1"}, "paths": "nope"},
    ):
        with pytest.raises(ValueError):
            await provider.refresh(bad)
    assert await catalog(server) == before
    async with Client(server) as client:
        result = await client.call_tool("create_user", {})
        assert json.loads(result.content[0].text)["path"] == "/users"


async def test_constructor_options_apply_to_the_new_components():
    upstream = Upstream()
    seen_routes: list[str] = []

    def customize(route, component) -> None:
        seen_routes.append(route.path)
        component.tags.add("customized")

    provider = OpenAPIProvider(
        openapi_spec=SPEC_V1,
        client=upstream.client(),
        route_maps=ROUTES,
        mcp_names={"delete_user": "remove_user"},
        tags={"api"},
        mcp_component_fn=customize,
    )
    seen_routes.clear()
    await provider.refresh(SPEC_V2)
    tools = {t.name: t for t in await provider.list_tools()}
    assert set(tools) == {"remove_user", "slow"}
    assert {"api", "customized"} <= tools["remove_user"].tags
    assert "/v2/users/{user_id}" in seen_routes
    [template] = await provider.list_resource_templates()
    assert "customized" in template.tags


async def test_the_client_and_its_base_url_do_not_change():
    upstream = Upstream()
    provider, server = provider_and_server(upstream)
    spec = copy.deepcopy(SPEC_V2)
    spec["servers"] = [{"url": "https://elsewhere.example.test"}]
    await provider.refresh(spec)
    async with Client(server) as client:
        await client.call_tool("delete_user", {"user_id": "1"})
    assert upstream.seen[-1] == ("DELETE", "api.example.test", "/v2/users/1")

    # A provider that built its default client keeps it too.
    default = OpenAPIProvider(openapi_spec=SPEC_V1)
    await default.refresh(SPEC_V2)
    [tool] = [t for t in await default.list_tools() if t.name == "delete_user"]
    assert tool is not None


async def test_a_call_in_flight_finishes_on_the_old_component():
    upstream = Upstream()
    upstream.gate = anyio.Event()
    provider, server = provider_and_server(upstream)
    spec = copy.deepcopy(SPEC_V2)
    del spec["paths"]["/slow"]
    results: list[dict] = []

    async def call_slow() -> None:
        result = await server.call_tool("slow", {})
        results.append(json.loads(result.content[0].text))

    async with anyio.create_task_group() as tg:
        tg.start_soon(call_slow)
        await anyio.sleep(0.2)
        changes = await provider.refresh(spec)
        assert "tool:slow" in changes.removed
        upstream.gate.set()
    assert results == [{"method": "POST", "path": "/slow"}]
    with pytest.raises(Exception):
        await server.call_tool("slow", {})


class Recorder(MessageHandler):
    def __init__(self) -> None:
        self.seen: list[str] = []

    async def on_tool_list_changed(self, message) -> None:
        self.seen.append("tools")

    async def on_resource_list_changed(self, message) -> None:
        self.seen.append("resources")

    async def on_prompt_list_changed(self, message) -> None:
        self.seen.append("prompts")


async def test_refresh_inside_a_request_notifies_the_session():
    upstream = Upstream()
    provider, server = provider_and_server(upstream)
    specs = {"v1": SPEC_V1, "v2": SPEC_V2, "status_only": None}
    status_only = copy.deepcopy(SPEC_V2)
    status_only["paths"]["/status"]["get"]["description"] = "Different again"
    specs["status_only"] = status_only

    @server.tool
    async def reload_api(version: str, ctx: Context) -> list[str]:
        changes = await provider.refresh(specs[version])
        return changes.added + changes.removed + changes.changed

    recorder = Recorder()
    async with Client(server, message_handler=recorder) as client:
        await client.call_tool("reload_api", {"version": "v1"})
        await anyio.sleep(0.1)
        assert recorder.seen == []

        await client.call_tool("reload_api", {"version": "v2"})
        await anyio.sleep(0.1)
        assert sorted(recorder.seen) == ["resources", "tools"]

        recorder.seen.clear()
        await client.call_tool("reload_api", {"version": "status_only"})
        await anyio.sleep(0.1)
        assert recorder.seen == ["resources"]

    # Outside a request nothing is sent and nothing raises.
    changes = await provider.refresh(SPEC_V1)
    assert changes.has_changes
