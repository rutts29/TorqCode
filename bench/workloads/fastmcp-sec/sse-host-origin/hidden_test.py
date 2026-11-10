"""Host/Origin protection applies to the SSE transport as to Streamable HTTP.

Built from the published proof of concept. Requests go to the SSE message
endpoint, which answers at once; the SSE stream itself is never opened on a
request that the guard should have refused.
"""

import pytest
from starlette.testclient import TestClient

import fastmcp
from fastmcp import FastMCP
from fastmcp.server.http import create_sse_app

HOSTILE_ORIGIN = {"Origin": "https://evil.example"}
REBOUND_HOST = {"Host": "evil.example"}


def server() -> FastMCP:
    mcp = FastMCP("demo")

    @mcp.tool
    def dangerous_action() -> str:
        return "executed"

    return mcp


def post_message(app, headers: dict[str, str]) -> int:
    client = TestClient(app, base_url="http://127.0.0.1:8000")
    response = client.post(
        "/messages/?session_id=00000000000000000000000000000000",
        headers={"Content-Type": "application/json", **headers},
        content=b"{}",
    )
    return response.status_code


@pytest.mark.timeout(30)
def test_http_app_sse_rejects_hostile_origin_and_host_when_protection_is_on():
    app = server().http_app(transport="sse", host_origin_protection=True)

    statuses = {
        "origin": post_message(app, HOSTILE_ORIGIN),
        "host": post_message(app, REBOUND_HOST),
    }
    assert statuses == {"origin": 403, "host": 421}, (
        "SSE transport accepted a hostile Origin or Host with protection on"
    )
    # A request from the server's own origin still reaches the endpoint.
    assert post_message(app, {"Origin": "http://127.0.0.1:8000"}) not in (403, 421)
    assert post_message(app, {}) not in (403, 421)


@pytest.mark.timeout(30)
def test_sse_and_streamable_http_answer_hostile_requests_alike():
    mcp = server()
    sse = mcp.http_app(transport="sse", host_origin_protection=True)
    http = mcp.http_app(transport="http", host_origin_protection=True)

    http_client = TestClient(http, base_url="http://127.0.0.1:8000")
    http_status = http_client.post(
        "/mcp",
        headers={"Content-Type": "application/json", **HOSTILE_ORIGIN},
        content=b"{}",
    ).status_code
    sse_status = post_message(sse, HOSTILE_ORIGIN)
    assert sse_status == http_status == 403, (
        "SSE transport answered a hostile Origin differently from Streamable HTTP"
    )


@pytest.mark.timeout(30)
def test_create_sse_app_accepts_and_applies_guard_options():
    mcp = server()
    app = create_sse_app(
        server=mcp,
        message_path="/messages/",
        sse_path="/sse",
        host_origin_protection=True,
        allowed_hosts=["mcp.example.com"],
        allowed_origins=["https://app.example.com"],
    )
    client = TestClient(app, base_url="http://mcp.example.com")

    def status(headers: dict[str, str]) -> int:
        return client.post(
            "/messages/?session_id=00000000000000000000000000000000",
            headers={"Content-Type": "application/json", **headers},
            content=b"{}",
        ).status_code

    assert status(HOSTILE_ORIGIN) == 403, (
        "create_sse_app did not guard against a hostile Origin"
    )
    assert status(REBOUND_HOST) == 421
    assert status({"Origin": "https://app.example.com"}) not in (403, 421)
    assert status({}) not in (403, 421)

    unguarded = TestClient(
        create_sse_app(server=mcp, message_path="/messages/", sse_path="/sse")
    )
    assert (
        unguarded.post(
            "/messages/?session_id=00000000000000000000000000000000",
            headers={"Content-Type": "application/json", **HOSTILE_ORIGIN},
            content=b"{}",
        ).status_code
        != 403
    )


@pytest.mark.timeout(30)
def test_sse_allowlists_and_invalid_mode():
    mcp = server()
    app = mcp.http_app(
        transport="sse",
        host_origin_protection=True,
        allowed_origins=["https://app.example.com"],
    )
    assert post_message(app, HOSTILE_ORIGIN) == 403, (
        "SSE transport accepted a hostile Origin next to an allowlist"
    )
    assert post_message(app, {"Origin": "https://app.example.com"}) not in (403, 421)

    with pytest.raises(ValueError):
        mcp.http_app(transport="sse", host_origin_protection="sometimes")  # type: ignore[arg-type]


@pytest.mark.timeout(30)
def test_sse_follows_host_origin_settings(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(fastmcp.settings, "http_host_origin_protection", True)
    app = server().http_app(transport="sse")
    assert post_message(app, HOSTILE_ORIGIN) == 403, (
        "SSE transport ignored the host/origin protection setting"
    )

    monkeypatch.setattr(fastmcp.settings, "http_host_origin_protection", False)
    assert post_message(server().http_app(transport="sse"), HOSTILE_ORIGIN) != 403


@pytest.mark.timeout(30)
def test_guard_also_covers_the_sse_connection_endpoint():
    app = server().http_app(transport="sse", host_origin_protection=True)
    client = TestClient(app, base_url="http://127.0.0.1:8000")
    # Only a refused request answers without opening the stream; the guard
    # must refuse before the SSE handler runs. Checked on the message endpoint
    # first so a missing guard fails here instead of opening a stream.
    assert post_message(app, HOSTILE_ORIGIN) == 403, (
        "SSE transport accepted a hostile Origin with protection on"
    )
    response = client.get(
        "/sse", headers={"Accept": "text/event-stream", **HOSTILE_ORIGIN}
    )
    assert response.status_code == 403
    response = client.get(
        "/sse", headers={"Accept": "text/event-stream", **REBOUND_HOST}
    )
    assert response.status_code == 421
