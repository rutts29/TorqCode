"""Component manager routes use the serving app's authentication.

Built from the published proof of concept and the maintainers' regression
tests, against the HTTP app through Starlette's test client.
"""

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

from fastmcp import FastMCP
from fastmcp.contrib.component_manager import set_up_component_manager
from fastmcp.server.auth.providers.jwt import JWTVerifier, RSAKeyPair
from fastmcp.server.http import create_sse_app, create_streamable_http_app

ISSUER = "https://issuer.example"
AUDIENCE = "https://server.example/mcp"
KEYS = RSAKeyPair.generate()


def jwt_auth(required_scopes: list[str] | None = None) -> JWTVerifier:
    return JWTVerifier(
        public_key=KEYS.public_key,
        issuer=ISSUER,
        audience=AUDIENCE,
        required_scopes=required_scopes,
    )


def bearer(*scopes: str) -> dict[str, str]:
    token = KEYS.create_token(
        subject="ops", issuer=ISSUER, audience=AUDIENCE, scopes=list(scopes)
    )
    return {"Authorization": f"Bearer {token}"}


def components(mcp: FastMCP) -> None:
    @mcp.tool
    def admin_tool() -> str:
        return "ok"

    @mcp.resource("data://report")
    def report() -> str:
        return "report"

    @mcp.prompt
    def greeting() -> str:
        return "hi"


async def enabled(mcp: FastMCP) -> dict[str, bool]:
    return {
        "tool": any(t.name == "admin_tool" for t in await mcp.list_tools()),
        "resource": any(
            str(r.uri) == "data://report" for r in await mcp.list_resources()
        ),
        "prompt": any(p.name == "greeting" for p in await mcp.list_prompts()),
    }


ROUTES = {
    "tool": "/tools/admin_tool",
    "resource": "/resources/data://report",
    "prompt": "/prompts/greeting",
}


async def test_unauthenticated_requests_cannot_toggle_components_on_authenticated_server():
    mcp = FastMCP("svc", auth=jwt_auth())
    components(mcp)
    set_up_component_manager(server=mcp)
    client = TestClient(mcp.http_app())

    accepted = []
    for kind, route in ROUTES.items():
        response = client.post(f"{route}/disable")
        if response.status_code != 401:
            accepted.append(f"{kind}: {response.status_code}")
        bad = client.post(f"{route}/disable", headers={"Authorization": "Bearer junk"})
        if bad.status_code != 401:
            accepted.append(f"{kind} with an invalid token: {bad.status_code}")
    state = await enabled(mcp)
    assert accepted == [] and all(state.values()), (
        "component manager route accepted a request the MCP endpoint would refuse"
    )

    for kind, route in ROUTES.items():
        response = client.post(f"{route}/disable", headers=bearer())
        assert response.status_code == 200, kind
    assert await enabled(mcp) == {"tool": False, "resource": False, "prompt": False}
    for route in ROUTES.values():
        assert client.post(f"{route}/enable", headers=bearer()).status_code == 200
    assert all((await enabled(mcp)).values())


async def test_provider_scopes_and_late_auth_apply_to_routes():
    mcp = FastMCP("svc", auth=jwt_auth(["mcp:read"]))
    components(mcp)
    set_up_component_manager(server=mcp)
    client = TestClient(mcp.http_app())
    missing = client.post("/tools/admin_tool/disable", headers=bearer())
    assert missing.status_code == 401, (
        "component manager route accepted a token the MCP endpoint would refuse"
    )
    assert (
        client.post("/tools/admin_tool/disable", headers=bearer("mcp:read")).status_code
        == 200
    )
    assert (await enabled(mcp))["tool"] is False

    late = FastMCP("late")
    components(late)
    set_up_component_manager(server=late)
    late.auth = jwt_auth()
    response = TestClient(late.http_app()).post("/tools/admin_tool/disable")
    assert response.status_code == 401, (
        "component manager route accepted a request the MCP endpoint would refuse"
    )
    assert (await enabled(late))["tool"] is True


async def test_app_factories_auth_argument_applies_to_routes():
    statuses = {}
    for name, build in (
        (
            "streamable-http",
            lambda m: create_streamable_http_app(
                server=m, streamable_http_path="/mcp", auth=jwt_auth()
            ),
        ),
        (
            "sse",
            lambda m: create_sse_app(
                server=m, message_path="/messages/", sse_path="/sse", auth=jwt_auth()
            ),
        ),
    ):
        mcp = FastMCP("factory")
        components(mcp)
        set_up_component_manager(server=mcp)
        client = TestClient(build(mcp))
        statuses[name] = client.post("/tools/admin_tool/disable").status_code
        if statuses[name] == 401:
            assert (await enabled(mcp))["tool"] is True
            assert (
                client.post("/tools/admin_tool/disable", headers=bearer()).status_code
                == 200
            )
            assert (await enabled(mcp))["tool"] is False
    assert statuses == {"streamable-http": 401, "sse": 401}, (
        "component manager route accepted a request the MCP endpoint would refuse"
    )


async def test_mounted_server_routes_use_parent_authentication():
    parent = FastMCP("parent", auth=jwt_auth())
    child = FastMCP("child")
    components(child)
    set_up_component_manager(server=child)
    parent.mount(child)
    client = TestClient(parent.http_app())

    response = client.post("/tools/admin_tool/disable")
    assert response.status_code == 401, (
        "mounted component manager route accepted a request the parent would refuse"
    )
    assert (await enabled(child))["tool"] is True
    assert client.post("/tools/admin_tool/disable", headers=bearer()).status_code == 200
    assert (await enabled(child))["tool"] is False

    parent = FastMCP("parent", auth=jwt_auth())
    child = FastMCP("child")
    components(child)
    set_up_component_manager(server=child, required_scopes=["admin"])
    parent.mount(child)
    client = TestClient(parent.http_app())
    assert client.post("/tools/admin_tool/disable", headers=bearer()).status_code == 403
    assert (await enabled(child))["tool"] is True
    assert (
        client.post("/tools/admin_tool/disable", headers=bearer("admin")).status_code
        == 200
    )
    assert (await enabled(child))["tool"] is False


async def test_extra_scopes_add_to_provider_scopes_and_custom_routes_stay_reachable():
    mcp = FastMCP("svc", auth=jwt_auth(["mcp:read"]))
    components(mcp)
    set_up_component_manager(server=mcp, required_scopes=["admin"])

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    client = TestClient(mcp.http_app())
    health_response = client.get("/health")
    assert health_response.status_code == 200 and health_response.json() == {
        "status": "ok"
    }, "a custom route registered after the component manager is not served"
    assert (
        client.post("/tools/admin_tool/disable", headers=bearer("mcp:read")).status_code
        == 403
    )
    assert (
        client.post("/tools/admin_tool/disable", headers=bearer("admin")).status_code
        == 401
    )
    assert (await enabled(mcp))["tool"] is True
    assert (
        client.post(
            "/tools/admin_tool/disable", headers=bearer("mcp:read", "admin")
        ).status_code
        == 200
    )
    assert (await enabled(mcp))["tool"] is False


async def test_operator_disable_cannot_be_undone_without_auth_and_open_servers_stay_open():
    guarded = FastMCP("guarded", auth=jwt_auth())
    components(guarded)
    set_up_component_manager(server=guarded)
    guarded.disable(names={"admin_tool"}, components={"tool"})
    response = TestClient(guarded.http_app()).post("/tools/admin_tool/enable")
    assert response.status_code == 401 and not (await enabled(guarded))["tool"], (
        "component manager route re-enabled a component without authentication"
    )

    open_server = FastMCP("open")
    components(open_server)
    set_up_component_manager(server=open_server)
    assert (
        TestClient(open_server.http_app()).post("/tools/admin_tool/disable").status_code
        == 200
    )
    assert (await enabled(open_server))["tool"] is False

    for scopes in (["admin"], []):
        closed = FastMCP("closed")
        components(closed)
        set_up_component_manager(server=closed, required_scopes=scopes)
        assert (
            TestClient(closed.http_app()).post("/tools/admin_tool/disable").status_code
            == 401
        )
        assert (await enabled(closed))["tool"] is True

    authed = FastMCP("authed", auth=jwt_auth())
    components(authed)
    set_up_component_manager(server=authed, required_scopes=[])
    client = TestClient(authed.http_app())
    assert client.post("/tools/admin_tool/disable").status_code == 401, (
        "component manager route accepted a request the MCP endpoint would refuse"
    )
    assert client.post("/tools/admin_tool/disable", headers=bearer()).status_code == 200
