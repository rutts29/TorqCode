"""Hidden tests for stopping a running HTTP server, written from the task's prompt."""

import asyncio
import socket
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest

from fastmcp import Client, FastMCP

# These start a real server on the loopback interface, so they get more than the suite's 5 seconds.
pytestmark = pytest.mark.timeout(40)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def port_is_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def start(server: FastMCP, port: int, transport: str = "http") -> tuple[threading.Thread, list[BaseException]]:
    errors: list[BaseException] = []

    def target() -> None:
        try:
            server.run(transport=transport, host="127.0.0.1", port=port, show_banner=False)
        except BaseException as exc:  # recorded, so a test can assert the run ended cleanly
            errors.append(exc)

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    assert server.wait_until_running(timeout=20) is True
    return thread, errors


def demo() -> FastMCP:
    server = FastMCP("demo")

    @server.tool
    def echo(text: str) -> str:
        return text

    return server


def test_not_running_before_start():
    server = demo()
    assert server.is_running is False
    assert server.stop() is False
    assert server.wait_until_running(timeout=0.05) is False


def test_stop_from_another_thread_ends_the_run_cleanly():
    server = demo()
    port = free_port()
    thread, errors = start(server, port)
    assert server.is_running is True
    assert port_is_open(port)

    assert server.stop() is True
    thread.join(timeout=20)

    assert not thread.is_alive()
    assert errors == []
    assert server.is_running is False
    assert not port_is_open(port)


def test_server_answers_requests_until_stopped():
    server = demo()
    port = free_port()
    thread, _ = start(server, port)

    async def call() -> str:
        async with Client(f"http://127.0.0.1:{port}/mcp") as client:
            return (await client.call_tool("echo", {"text": "hi"})).data

    assert asyncio.run(call()) == "hi"
    assert server.stop() is True
    thread.join(timeout=20)
    assert not thread.is_alive()


def test_second_stop_during_shutdown_returns_false():
    server = demo()
    thread, _ = start(server, free_port())

    assert server.stop() is True
    assert server.stop() is False
    thread.join(timeout=20)
    assert server.stop() is False


def test_lifespan_teardown_runs():
    events: list[str] = []

    @asynccontextmanager
    async def lifespan(_: FastMCP) -> AsyncIterator[None]:
        events.append("up")
        yield
        events.append("down")

    server = FastMCP("demo", lifespan=lifespan)
    thread, errors = start(server, free_port())
    assert events == ["up"]

    server.stop()
    thread.join(timeout=20)

    assert errors == []
    assert events == ["up", "down"]


def test_stop_with_nothing_running_does_not_affect_a_later_run():
    server = demo()
    assert server.stop() is False

    thread, _ = start(server, free_port())
    time.sleep(0.3)
    assert thread.is_alive()
    assert server.is_running is True

    assert server.stop() is True
    thread.join(timeout=20)


def test_server_can_run_again_after_a_stop():
    server = demo()
    port = free_port()
    thread, _ = start(server, port)
    server.stop()
    thread.join(timeout=20)
    assert not thread.is_alive()

    thread, errors = start(server, port)
    assert server.is_running is True
    assert port_is_open(port)
    assert server.stop() is True
    thread.join(timeout=20)
    assert not thread.is_alive()
    assert errors == []


def test_stop_reaches_every_active_run():
    server = demo()
    first_port, second_port = free_port(), free_port()
    first, _ = start(server, first_port)
    second, _ = start(server, second_port)
    deadline = time.monotonic() + 20
    while not port_is_open(second_port) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert port_is_open(first_port) and port_is_open(second_port)

    assert server.stop() is True
    first.join(timeout=20)
    second.join(timeout=20)

    assert not first.is_alive() and not second.is_alive()
    assert server.is_running is False


def test_each_server_tracks_its_own_runs():
    running, idle = demo(), demo()
    thread, _ = start(running, free_port())

    assert idle.is_running is False
    assert idle.stop() is False
    assert running.is_running is True

    running.stop()
    thread.join(timeout=20)


def test_stop_from_inside_a_tool_lets_the_response_finish():
    server = FastMCP("demo")

    @server.tool
    def shutdown() -> bool:
        return server.stop()

    port = free_port()
    thread, errors = start(server, port)

    async def call() -> bool:
        async with Client(f"http://127.0.0.1:{port}/mcp") as client:
            return (await client.call_tool("shutdown", {})).data

    assert asyncio.run(call()) is True
    thread.join(timeout=20)
    assert not thread.is_alive()
    assert errors == []


def test_sse_transport_can_be_stopped_too():
    server = demo()
    port = free_port()
    thread, errors = start(server, port, transport="sse")
    assert server.stop() is True
    thread.join(timeout=20)
    assert not thread.is_alive()
    assert errors == []


def test_wait_until_stopped():
    server = demo()
    assert server.wait_until_stopped(timeout=0.05) is True

    port = free_port()
    thread, _ = start(server, port)
    assert server.wait_until_stopped(timeout=0.05) is False

    assert server.stop() is True
    assert server.wait_until_stopped(timeout=20) is True
    assert server.is_running is False
    assert not port_is_open(port)
    thread.join(timeout=20)
    assert not thread.is_alive()
