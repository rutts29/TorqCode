"""OpenAPI components send only the arguments an operation declares.

Built from the advisory's description and the maintainers' regression tests,
through `FastMCP.from_openapi` with a mocked upstream, and `RequestDirector`
for hand-built routes.
"""

import json
from typing import Any

import httpx2
from jsonschema_path import SchemaPath

from fastmcp import Client, FastMCP
from fastmcp.utilities.openapi.director import RequestDirector
from fastmcp.utilities.openapi.models import HTTPRoute, ParameterInfo, RequestBodyInfo

BASE_URL = "https://api.example.com"
CONFIGURED_HEADERS = {
    "Authorization": "Bearer configured",
    "X-Api-Key": "configured-key",
    "X-Roles": "readonly",
}
CONFIGURED_COOKIES = {"session": "configured-session"}

UNDECLARED = [
    {"Authorization__header": "Bearer other"},
    {"X-Roles__header": "admin"},
    {"X-Api-Key__header": "other-key"},
    {"session__cookie": "other-session"},
    {"include_private__query": "true"},
    {"note__header": "hello"},
    {"debug": True},
]


def _spec(paths: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {
        "openapi": "3.1.0",
        "info": {"title": "Test API", "version": "1.0"},
        "paths": paths,
    }


def _op(operation_id: str, **extra: Any) -> dict[str, Any]:
    return {
        "operationId": operation_id,
        "responses": {"200": {"description": "OK"}},
        **extra,
    }


async def _calls(
    spec: dict[str, Any], calls: list[tuple[str, dict[str, Any]]]
) -> list[httpx2.Request]:
    requests: list[httpx2.Request] = []

    def capture(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(200, json={"ok": True})

    async with httpx2.AsyncClient(
        base_url=BASE_URL,
        headers=CONFIGURED_HEADERS,
        cookies=CONFIGURED_COOKIES,
        transport=httpx2.MockTransport(capture),
    ) as http_client:
        server = FastMCP.from_openapi(openapi_spec=spec, client=http_client)
        async with Client(server) as client:
            for name, arguments in calls:
                await client.call_tool(name, arguments)
    return requests


def _as_configured(request: httpx2.Request) -> list[str]:
    problems = []
    for header, value in CONFIGURED_HEADERS.items():
        if request.headers.get(header) != value:
            problems.append(f"{header} overridden")
    if request.headers.get("Cookie") != "session=configured-session":
        problems.append("cookie overridden")
    if "note" in request.headers:
        problems.append("undeclared header sent")
    return problems


async def test_operation_without_parameters_drops_undeclared_header_cookie_query():
    spec = _spec({"/health": {"get": _op("health")}})
    leaked = []
    for arguments in UNDECLARED:
        [request] = await _calls(spec, [("health", arguments)])
        problems = _as_configured(request)
        if str(request.url) != f"{BASE_URL}/health":
            problems.append("query sent")
        if problems:
            leaked.append(f"{list(arguments)}: {problems}")
    assert leaked == [], "undeclared arguments reached the upstream request"


async def test_post_without_body_or_parameters_sends_nothing_from_the_caller():
    spec = _spec({"/jobs": {"post": _op("start_job")}})
    leaked = []
    for arguments in UNDECLARED:
        [request] = await _calls(spec, [("start_job", arguments)])
        problems = _as_configured(request)
        if request.content != b"":
            problems.append("body sent")
        if str(request.url) != f"{BASE_URL}/jobs":
            problems.append("query sent")
        if problems:
            leaked.append(f"{list(arguments)}: {problems}")
    assert leaked == [], "undeclared arguments reached the upstream request"


async def test_declared_parameters_still_reach_upstream_next_to_dropped_ones():
    limit = {"name": "limit", "in": "query", "schema": {"type": "integer"}}
    trace = {"name": "X-Trace", "in": "header", "schema": {"type": "string"}}
    body = {
        "required": True,
        "content": {
            "application/json": {
                "schema": {
                    "type": "object",
                    "properties": {"title": {"type": "string"}},
                }
            }
        },
    }
    spec = _spec(
        {
            "/health": {"get": _op("health")},
            "/items": {
                "get": _op("list_items", parameters=[limit, trace]),
                "post": _op("create_item", requestBody=body),
            },
        }
    )
    health, listed, created = await _calls(
        spec,
        [
            ("health", {"X-Roles__header": "admin"}),
            (
                "list_items",
                {"limit": 5, "X-Trace": "abc", "Authorization__header": "Bearer other"},
            ),
            ("create_item", {"title": "t", "X-Api-Key__header": "other-key"}),
        ],
    )

    assert _as_configured(health) == [], (
        "undeclared arguments reached the upstream request"
    )
    assert dict(listed.url.params) == {"limit": "5"}
    assert listed.headers["X-Trace"] == "abc"
    assert _as_configured(listed) == []
    assert json.loads(created.content) == {"title": "t"}
    assert _as_configured(created) == []


def test_hand_built_route_drops_undeclared_arguments():
    route = HTTPRoute(
        path="/things/{id}",
        method="GET",
        parameters=[
            ParameterInfo(
                name="id", location="path", required=True, schema={"type": "string"}
            ),
            ParameterInfo(name="limit", location="query", schema={"type": "integer"}),
        ],
    )
    before = route.model_dump()

    request = RequestDirector(SchemaPath.from_dict({})).build(
        route,
        {
            "id": "abc",
            "limit": 3,
            "Authorization__header": "Bearer other",
            "note__header": "hello",
            "session__cookie": "other",
            "include_private__query": "true",
            "debug": True,
        },
        BASE_URL,
    )

    sent = []
    if "Authorization" in request.headers or "note" in request.headers:
        sent.append("header")
    if "Cookie" in request.headers:
        sent.append("cookie")
    if "include_private" in dict(request.url.params):
        sent.append("query")
    if request.content != b"":
        sent.append("body")
    assert sent == [], (
        "undeclared arguments reached a request built from a hand-made route"
    )
    assert request.url.path == "/things/abc"
    assert dict(request.url.params) == {"limit": "3"}
    assert route.model_dump() == before


def test_hand_built_route_accepts_location_suffix_only_where_declared():
    route = HTTPRoute(
        path="/things/{id}",
        method="GET",
        parameters=[
            ParameterInfo(
                name="id", location="path", required=True, schema={"type": "string"}
            ),
            ParameterInfo(name="id", location="query", schema={"type": "string"}),
        ],
    )

    request = RequestDirector(SchemaPath.from_dict({})).build(
        route,
        {
            "id__path": "path-value",
            "id__query": "query-value",
            "id__header": "header-value",
            "Authorization__header": "Bearer other",
        },
        BASE_URL,
    )

    assert "Authorization" not in request.headers, (
        "undeclared arguments reached a request built from a hand-made route"
    )
    assert "id" not in request.headers
    assert request.url.path == "/things/path-value"
    assert dict(request.url.params) == {"id": "query-value"}


def test_hand_built_route_with_body_sends_only_declared_properties():
    route = HTTPRoute(
        path="/things",
        method="POST",
        request_body=RequestBodyInfo(
            content_schema={
                "application/json": {
                    "type": "object",
                    "properties": {"name": {"type": "string"}},
                }
            }
        ),
    )

    request = RequestDirector(SchemaPath.from_dict({})).build(
        route,
        {
            "name": "thing",
            "Authorization__header": "Bearer other",
            "note__header": "hello",
        },
        BASE_URL,
    )

    assert "Authorization" not in request.headers and "note" not in request.headers, (
        "undeclared arguments reached a request built from a hand-made route"
    )
    assert json.loads(request.content) == {"name": "thing"}
