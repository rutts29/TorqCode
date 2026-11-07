"""Hidden tests for the insufficient-scope handler, written from the task's prompt."""

import pytest
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

from fastmcp import FastMCP
from fastmcp.exceptions import AuthorizationError, InsufficientScopeError
from fastmcp.server.auth import AccessToken, require_scopes
from fastmcp.server.middleware import AuthMiddleware


def token_with(scopes: list[str]) -> None:
    """Set the request's token. Each async test runs in its own task, so this stays inside the test."""
    access = AccessToken(token="t", client_id="c", scopes=scopes, expires_at=None, claims={})
    auth_context_var.set(AuthenticatedUser(access))


def server_with(handler, auth=None) -> FastMCP:
    mcp = FastMCP(
        middleware=[AuthMiddleware(auth=auth or require_scopes("api"), on_insufficient_scope=handler)]
    )

    @mcp.tool
    def do_it() -> str:
        return "ok"

    @mcp.resource("data://thing")
    def thing() -> str:
        return "ok"

    @mcp.prompt
    def ask() -> str:
        return "ok"

    return mcp


async def test_returned_error_replaces_the_original():
    token_with(["read"])

    def handler(error, ctx):
        return InsufficientScopeError(["api", "api:admin"], message="ask for the role")

    with pytest.raises(InsufficientScopeError) as exc:
        await server_with(handler).call_tool("do_it", {})
    assert exc.value.required_scopes == ["api", "api:admin"]
    assert str(exc.value) == "ask for the role"


async def test_handler_receives_the_error_and_context():
    token_with(["read"])
    seen = []

    def handler(error, ctx):
        seen.append((type(error), list(error.required_scopes), ctx.component.name, ctx.token.scopes))
        return None

    with pytest.raises(InsufficientScopeError):
        await server_with(handler).call_tool("do_it", {})
    assert seen == [(InsufficientScopeError, ["api"], "do_it", ["read"])]


async def test_returning_none_keeps_the_original_error():
    token_with(["read"])
    with pytest.raises(InsufficientScopeError) as exc:
        await server_with(lambda error, ctx: None).call_tool("do_it", {})
    assert exc.value.required_scopes == ["api"]
    assert "do_it" in str(exc.value)


async def test_async_handler_works():
    token_with(["read"])

    async def handler(error, ctx):
        return InsufficientScopeError(["from-async"])

    with pytest.raises(InsufficientScopeError) as exc:
        await server_with(handler).call_tool("do_it", {})
    assert exc.value.required_scopes == ["from-async"]


async def test_other_return_values_raise_type_error():
    token_with(["read"])
    for value in ("nope", AuthorizationError("not the right type"), True):
        server = server_with(lambda error, ctx, v=value: v)
        with pytest.raises(TypeError):
            await server.call_tool("do_it", {})


async def test_exception_raised_by_the_handler_propagates():
    token_with(["read"])

    class AppDenied(AuthorizationError):
        pass

    def handler(error, ctx):
        raise AppDenied("custom denial")

    with pytest.raises(AppDenied, match="custom denial"):
        await server_with(handler).call_tool("do_it", {})


async def test_handler_covers_resource_reads_and_prompt_gets():
    token_with(["read"])
    components = []

    def handler(error, ctx):
        components.append(type(ctx.component).__name__)
        return InsufficientScopeError(["custom"])

    mcp = server_with(handler)
    with pytest.raises(InsufficientScopeError) as read:
        await mcp.read_resource("data://thing")
    with pytest.raises(InsufficientScopeError) as get:
        await mcp.render_prompt("ask")
    assert read.value.required_scopes == ["custom"]
    assert get.value.required_scopes == ["custom"]
    assert len(components) == 2


async def test_handler_not_called_when_allowed_or_denied_for_other_reasons():
    calls = []

    def handler(error, ctx):
        calls.append(error)
        return None

    token_with(["api"])
    result = await server_with(handler).call_tool("do_it", {})
    assert result.content[0].text == "ok"

    def refuse(ctx) -> bool:
        return False

    refusing = server_with(handler, auth=refuse)
    with pytest.raises(AuthorizationError) as denied:
        await refusing.call_tool("do_it", {})
    assert not isinstance(denied.value, InsufficientScopeError)
    assert calls == []


async def test_handler_not_called_without_a_token():
    calls = []

    def handler(error, ctx):
        calls.append(error)
        return None

    auth_context_var.set(None)
    with pytest.raises(AuthorizationError) as denied:
        await server_with(handler).call_tool("do_it", {})
    assert not isinstance(denied.value, InsufficientScopeError)
    assert calls == []


async def test_list_filtering_does_not_call_the_handler():
    token_with(["read"])
    calls = []

    def handler(error, ctx):
        calls.append(error)
        return None

    mcp = server_with(handler)
    assert list(await mcp.list_tools()) == []
    assert calls == []


def test_www_authenticate_format():
    error = InsufficientScopeError(["tasks:read", "tasks:write"], message="needs the role")
    assert error.www_authenticate() == (
        'Bearer error="insufficient_scope", scope="tasks:read tasks:write", '
        'error_description="needs the role"'
    )
    assert error.www_authenticate(realm="api") == (
        'Bearer realm="api", error="insufficient_scope", scope="tasks:read tasks:write", '
        'error_description="needs the role"'
    )


def test_www_authenticate_escapes_and_drops_an_empty_scope():
    error = InsufficientScopeError([], message='bad "quote" and \\ slash')
    assert error.www_authenticate() == (
        'Bearer error="insufficient_scope", '
        'error_description="bad \\"quote\\" and \\\\ slash"'
    )
