"""Hidden tests for a per-call OpenAPI client factory, written from the task's prompt."""

import contextvars
import json

import httpx2
import pytest

from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_context
from fastmcp.server.providers.openapi import OpenAPIProvider
from fastmcp.server.providers.openapi.routing import MCPType, RouteMap

SPEC = {
    "openapi": "3.1.0",
    "info": {"title": "Tenant API", "version": "1.0"},
    "paths": {
        "/whoami": {
            "post": {
                "operationId": "whoami",
                "responses": {"200": {"description": "OK"}},
            }
        },
        "/status": {
            "get": {
                "operationId": "status",
                "responses": {"200": {"description": "OK"}},
            }
        },
        "/items/{item_id}": {
            "get": {
                "operationId": "get_item",
                "parameters": [
                    {
                        "name": "item_id",
                        "in": "path",
                        "required": True,
                        "schema": {"type": "string"},
                    }
                ],
                "responses": {"200": {"description": "OK"}},
            }
        },
    },
}

ROUTES = [
    RouteMap(
        methods=["GET"], pattern=r".*\{.*\}.*", mcp_type=MCPType.RESOURCE_TEMPLATE
    ),
    RouteMap(methods=["GET"], mcp_type=MCPType.RESOURCE),
]

tenant: contextvars.ContextVar[str] = contextvars.ContextVar("tenant", default="none")


def upstream(
    label: str, base_url: str = "https://api.example.test"
) -> httpx2.AsyncClient:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "upstream": label,
                "auth": request.headers.get("authorization"),
                "host": request.url.host,
                "path": request.url.path,
            },
        )

    return httpx2.AsyncClient(
        base_url=base_url,
        headers={"Authorization": f"Bearer {label}"},
        transport=httpx2.MockTransport(handler),
    )


def tool_payload(result) -> dict:
    return json.loads(result.content[0].text)


async def test_factory_picks_a_client_per_call():
    clients = {"a": upstream("a"), "b": upstream("b")}
    calls: list[str] = []

    def factory() -> httpx2.AsyncClient:
        calls.append(tenant.get())
        return clients[tenant.get()]

    server = FastMCP.from_openapi(openapi_spec=SPEC, client_factory=factory)
    assert calls == []

    token = tenant.set("a")
    try:
        first = tool_payload(await server.call_tool("whoami", {}))
    finally:
        tenant.reset(token)
    token = tenant.set("b")
    try:
        second = tool_payload(await server.call_tool("whoami", {}))
        third = tool_payload(await server.call_tool("whoami", {}))
    finally:
        tenant.reset(token)

    assert first["upstream"] == "a" and first["auth"] == "Bearer a"
    assert second["upstream"] == "b" and third["auth"] == "Bearer b"
    assert calls == ["a", "b", "b"]


async def test_async_factory_and_request_context_inside_it():
    seen: list[str] = []
    shared = upstream("shared")

    async def factory() -> httpx2.AsyncClient:
        seen.append(get_context().fastmcp.name)
        return shared

    server = FastMCP.from_openapi(
        openapi_spec=SPEC, client_factory=factory, name="tenant-gw"
    )
    async with Client(server) as client:
        result = await client.call_tool("whoami", {})
    assert json.loads(result.content[0].text)["upstream"] == "shared"
    assert seen == ["tenant-gw"]


async def test_the_returned_clients_base_url_and_transport_are_used():
    eu = upstream("eu", base_url="https://eu.example.test/v2")
    us = upstream("us", base_url="https://us.example.test")
    pick = {"value": eu}

    server = FastMCP.from_openapi(
        openapi_spec=SPEC, client_factory=lambda: pick["value"]
    )
    first = tool_payload(await server.call_tool("whoami", {}))
    pick["value"] = us
    second = tool_payload(await server.call_tool("whoami", {}))
    assert (first["host"], first["path"]) == ("eu.example.test", "/v2/whoami")
    assert (second["host"], second["path"]) == ("us.example.test", "/whoami")


async def test_resources_and_templates_use_the_factory():
    count = {"n": 0}
    shared = upstream("res")

    def factory() -> httpx2.AsyncClient:
        count["n"] += 1
        return shared

    server = FastMCP.from_openapi(
        openapi_spec=SPEC, client_factory=factory, route_maps=ROUTES
    )
    async with Client(server) as client:
        [resource] = await client.list_resources()
        [template] = await client.list_resource_templates()
        assert count["n"] == 0
        read = await client.read_resource(str(resource.uri))
        assert json.loads(read[0].text)["path"] == "/status"
        item_uri = template.uri_template.replace("{item_id}", "42")
        read = await client.read_resource(item_uri)
        assert json.loads(read[0].text)["path"] == "/items/42"
    assert count["n"] == 2


async def test_client_and_factory_together_are_rejected():
    provider = OpenAPIProvider(openapi_spec=SPEC, client_factory=lambda: upstream("x"))
    assert provider is not None
    with pytest.raises(ValueError):
        OpenAPIProvider(
            openapi_spec=SPEC,
            client=upstream("x"),
            client_factory=lambda: upstream("y"),
        )
    with pytest.raises(ValueError):
        FastMCP.from_openapi(
            openapi_spec=SPEC,
            client=upstream("x"),
            client_factory=lambda: upstream("y"),
        )


async def test_a_failing_factory_fails_only_that_call():
    state = {"mode": "ok"}
    good = upstream("good")

    def factory():
        if state["mode"] == "raise":
            raise RuntimeError("no client for this tenant")
        if state["mode"] == "wrong":
            return "not a client"
        return good

    server = FastMCP.from_openapi(openapi_spec=SPEC, client_factory=factory)
    assert tool_payload(await server.call_tool("whoami", {}))["upstream"] == "good"
    state["mode"] = "raise"
    with pytest.raises(ToolError):
        await server.call_tool("whoami", {})
    state["mode"] = "wrong"
    with pytest.raises(ToolError):
        await server.call_tool("whoami", {})
    async with Client(server) as client:
        result = await client.call_tool("whoami", {}, raise_on_error=False)
        assert result.is_error
    state["mode"] = "ok"
    assert tool_payload(await server.call_tool("whoami", {}))["upstream"] == "good"


async def test_factory_clients_are_never_closed():
    shared = upstream("pooled")
    server = FastMCP.from_openapi(
        openapi_spec=SPEC, client_factory=lambda: shared, route_maps=ROUTES
    )
    async with Client(server) as client:
        await client.call_tool("whoami", {})
        [resource] = await client.list_resources()
        await client.read_resource(str(resource.uri))
    assert not shared.is_closed
    # Still usable afterwards, by the provider and by its owner.
    assert tool_payload(await server.call_tool("whoami", {}))["upstream"] == "pooled"
    response = await shared.get("/anything")
    assert response.status_code == 200
    await shared.aclose()


async def test_without_a_factory_nothing_changes():
    fixed = upstream("fixed")
    server = FastMCP.from_openapi(openapi_spec=SPEC, client=fixed, client_factory=None)
    assert tool_payload(await server.call_tool("whoami", {}))["upstream"] == "fixed"
    # A spec without servers still needs a client or a factory.
    with pytest.raises(ValueError):
        OpenAPIProvider(openapi_spec=SPEC, client_factory=None)
    assert OpenAPIProvider(openapi_spec=SPEC, client_factory=lambda: fixed) is not None
