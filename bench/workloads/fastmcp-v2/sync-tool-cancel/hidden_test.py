"""Hidden tests for cooperative cancellation of tool calls, written from the task's prompt."""

import threading
import time
from contextlib import asynccontextmanager

import anyio
import pytest
from mcp.shared.exceptions import MCPError

from fastmcp import Client, FastMCP
from fastmcp.dependencies import Depends
from fastmcp.exceptions import ToolError
from fastmcp.tools import Tool

pytestmark = pytest.mark.timeout(30)


async def wait_event(event: threading.Event, seconds: float = 6.0) -> bool:
    return await anyio.to_thread.run_sync(event.wait, seconds)


async def test_sync_timeout_ends_the_call_and_signals_the_thread():
    from fastmcp.tools import current_cancellation, is_cancelled
    stopped = threading.Event()
    reasons: list[str | None] = []

    def crawl() -> str:
        token = current_cancellation()
        for _ in range(300):
            if is_cancelled():
                reasons.append(token.reason)
                stopped.set()
                return "stopped early"
            time.sleep(0.01)
        return "finished"

    tool = Tool.from_function(crawl, timeout=0.2)
    start = time.monotonic()
    with pytest.raises(MCPError) as exc_info:
        await tool.run({})
    assert time.monotonic() - start < 3.0
    assert exc_info.value.code == -32000
    assert exc_info.value.message == "Tool 'crawl' execution timed out after 0.2s"
    assert await wait_event(stopped)
    assert reasons == ["timeout"]


async def test_a_thread_that_ignores_the_signal_does_not_delay_the_error():
    mcp = FastMCP()
    finished = threading.Event()

    @mcp.tool(timeout=0.2)
    def stubborn() -> str:
        time.sleep(4.0)
        finished.set()
        return "late result"

    start = time.monotonic()
    with pytest.raises(ToolError, match="timed out"):
        await mcp.call_tool("stubborn")
    assert time.monotonic() - start < 3.0
    assert not finished.is_set()

    async with Client(mcp) as client:
        start = time.monotonic()
        result = await client.call_tool("stubborn", {}, raise_on_error=False)
        assert time.monotonic() - start < 3.0
    assert result.is_error
    assert "execution timed out after 0.2s" in result.content[0].text
    # The late result never replaces the error, and the thread did finish.
    assert await wait_event(finished)


async def test_late_exceptions_from_the_thread_are_discarded():
    from fastmcp.tools import ToolCancelledError, current_cancellation
    raised = threading.Event()

    def obedient() -> str:
        token = current_cancellation()
        assert token.wait(5) is True
        try:
            token.raise_if_cancelled()
        finally:
            raised.set()
        return "unreachable"

    tool = Tool.from_function(obedient, timeout=0.2)
    start = time.monotonic()
    with pytest.raises(MCPError) as exc_info:
        await tool.run({})
    assert time.monotonic() - start < 3.0
    assert "timed out" in exc_info.value.message
    assert not isinstance(exc_info.value, ToolCancelledError)
    assert await wait_event(raised)


async def test_token_outside_a_tool_call():
    from fastmcp.tools import CancellationToken, current_cancellation, is_cancelled
    token = current_cancellation()
    assert isinstance(token, CancellationToken)
    assert token.cancelled is False
    assert token.reason is None
    assert is_cancelled() is False
    token.raise_if_cancelled()
    assert token.wait(0.01) is False


async def test_a_finished_call_leaves_its_own_token_uncancelled():
    from fastmcp.tools import CancellationToken, current_cancellation
    tokens: list[CancellationToken] = []

    def quick_sync() -> str:
        tokens.append(current_cancellation())
        return "ok"

    async def quick_async() -> str:
        tokens.append(current_cancellation())
        return "ok"

    mcp = FastMCP()
    mcp.add_tool(Tool.from_function(quick_sync, timeout=5))
    mcp.add_tool(Tool.from_function(quick_async, timeout=5))
    mcp.add_tool(Tool.from_function(quick_sync, name="no_timeout"))
    for name in ("quick_sync", "quick_async", "no_timeout", "quick_sync"):
        result = await mcp.call_tool(name)
        assert result.content[0].text == "ok"
    assert len(tokens) == 4
    assert len({id(t) for t in tokens}) == 4
    assert all(t.cancelled is False and t.reason is None for t in tokens)


async def test_async_tool_sees_the_timeout_while_unwinding():
    from fastmcp.tools import current_cancellation, is_cancelled
    observed: list[tuple[bool, str | None]] = []

    async def slow() -> str:
        try:
            await anyio.sleep(5)
        finally:
            observed.append((is_cancelled(), current_cancellation().reason))
        return "never"

    tool = Tool.from_function(slow, timeout=0.2)
    with pytest.raises(MCPError) as exc_info:
        await tool.run({})
    assert exc_info.value.code == -32000
    assert observed == [(True, "timeout")]


async def test_other_cancellation_ends_the_call_and_signals_the_thread():
    from fastmcp.tools import CancellationToken, current_cancellation
    mcp = FastMCP()
    seen = threading.Event()
    reasons: list[str | None] = []

    @mcp.tool
    def waiter() -> str:
        token = current_cancellation()
        if token.wait(5):
            reasons.append(token.reason)
            seen.set()
            return "cancelled"
        return "waited"

    start = time.monotonic()
    with anyio.move_on_after(0.3) as scope:
        await mcp.call_tool("waiter")
    assert scope.cancelled_caught
    assert time.monotonic() - start < 3.0
    assert await wait_event(seen)
    assert reasons == ["cancelled"]

    tokens: list[CancellationToken] = []

    @mcp.tool
    async def async_waiter() -> str:
        tokens.append(current_cancellation())
        await anyio.sleep(5)
        return "waited"

    with anyio.move_on_after(0.3):
        await mcp.call_tool("async_waiter")
    assert tokens[0].cancelled is True
    assert tokens[0].reason == "cancelled"


async def test_dependencies_stay_open_until_the_thread_ends_but_the_signal_is_immediate():
    from fastmcp.tools import current_cancellation
    mcp = FastMCP()
    events: list[str] = []

    @asynccontextmanager
    async def resource():
        events.append("opened")
        try:
            yield events
        finally:
            events.append("closed")

    @mcp.tool(timeout=0.2)
    def cooperative(state: list[str] = Depends(resource)) -> str:
        state.append("started")
        current_cancellation().wait(5)
        state.append(f"stopped:{current_cancellation().reason}")
        return "late"

    start = time.monotonic()
    with pytest.raises(ToolError, match="timed out"):
        await mcp.call_tool("cooperative")
    assert time.monotonic() - start < 3.0
    assert events == ["opened", "started", "stopped:timeout", "closed"]


async def test_exports_are_the_same_objects():
    from fastmcp.tools import (
        CancellationToken,
        ToolCancelledError,
        current_cancellation,
        is_cancelled,
    )
    from fastmcp.tools import cancellation

    assert cancellation.CancellationToken is CancellationToken
    assert cancellation.ToolCancelledError is ToolCancelledError
    assert cancellation.current_cancellation is current_cancellation
    assert cancellation.is_cancelled is is_cancelled
    assert issubclass(ToolCancelledError, Exception)

    def check() -> bool:
        return is_cancelled()

    result = await Tool.from_function(check, timeout=5).run({})
    assert result.structured_content == {"result": False}
