"""Hidden tests for per-component cache lifetimes, written from the task's prompt."""

import asyncio

import pytest

from fastmcp import Client, FastMCP
from fastmcp.server.middleware.caching import ResponseCachingMiddleware

# Lifetimes are in whole seconds, so a few of these wait for an entry to expire.
pytestmark = pytest.mark.timeout(30)


def counting_server(middleware: ResponseCachingMiddleware) -> tuple[FastMCP, dict[str, int]]:
    server = FastMCP("demo", middleware=[middleware])
    calls: dict[str, int] = {}

    def bump(key: str) -> str:
        calls[key] = calls.get(key, 0) + 1
        return f"{key}:{calls[key]}"

    @server.tool
    def short_lived() -> str:
        return bump("short_lived")

    @server.tool
    def long_lived() -> str:
        return bump("long_lived")

    @server.tool
    def search_web() -> str:
        return bump("search_web")

    @server.tool
    def never() -> str:
        return bump("never")

    @server.resource("config://fast")
    def fast_config() -> str:
        return bump("config")

    @server.resource("data://slow")
    def slow_data() -> str:
        return bump("data")

    @server.prompt
    def daily_note() -> str:
        return bump("daily_note")

    @server.prompt
    def other_note() -> str:
        return bump("other_note")

    return server, calls


async def call_twice(client: Client, name: str) -> tuple[str, str]:
    first = await client.call_tool(name, {})
    second = await client.call_tool(name, {})
    return first.data, second.data


async def test_exact_name_sets_a_shorter_lifetime_than_the_operation():
    server, _ = counting_server(
        ResponseCachingMiddleware(
            call_tool_settings={"ttl": 3600, "tool_ttls": {"short_lived": 1}}
        )
    )
    async with Client(server) as client:
        assert await call_twice(client, "short_lived") == ("short_lived:1", "short_lived:1")
        assert (await client.call_tool("long_lived", {})).data == "long_lived:1"
        await asyncio.sleep(1.3)
        assert (await client.call_tool("short_lived", {})).data == "short_lived:2"
        assert (await client.call_tool("long_lived", {})).data == "long_lived:1"


async def test_exact_name_can_be_longer_than_the_operation():
    server, _ = counting_server(
        ResponseCachingMiddleware(
            call_tool_settings={"ttl": 1, "tool_ttls": {"long_lived": 3600}}
        )
    )
    async with Client(server) as client:
        await client.call_tool("long_lived", {})
        await client.call_tool("short_lived", {})
        await asyncio.sleep(1.3)
        assert (await client.call_tool("long_lived", {})).data == "long_lived:1"
        assert (await client.call_tool("short_lived", {})).data == "short_lived:2"


async def test_pattern_matches_and_exact_beats_pattern():
    server, _ = counting_server(
        ResponseCachingMiddleware(
            call_tool_settings={"ttl": 3600, "tool_ttls": {"search_*": 1, "search_web": 3600}}
        )
    )
    async with Client(server) as client:
        await client.call_tool("search_web", {})
        await asyncio.sleep(1.3)
        assert (await client.call_tool("search_web", {})).data == "search_web:1"

    server, _ = counting_server(
        ResponseCachingMiddleware(call_tool_settings={"ttl": 3600, "tool_ttls": {"search_*": 1}})
    )
    async with Client(server) as client:
        await client.call_tool("search_web", {})
        await asyncio.sleep(1.3)
        assert (await client.call_tool("search_web", {})).data == "search_web:2"


async def test_first_matching_pattern_in_dictionary_order_wins():
    server, _ = counting_server(
        ResponseCachingMiddleware(
            call_tool_settings={"tool_ttls": {"sh*": 0, "short_*": 3600}}
        )
    )
    async with Client(server) as client:
        assert await call_twice(client, "short_lived") == ("short_lived:1", "short_lived:2")


async def test_patterns_are_case_sensitive():
    server, _ = counting_server(
        ResponseCachingMiddleware(call_tool_settings={"tool_ttls": {"NEVER": 0, "long_*": 0}})
    )
    async with Client(server) as client:
        assert await call_twice(client, "never") == ("never:1", "never:1")
        assert await call_twice(client, "long_lived") == ("long_lived:1", "long_lived:2")


async def test_zero_means_never_cached_for_that_tool_only():
    server, _ = counting_server(
        ResponseCachingMiddleware(call_tool_settings={"tool_ttls": {"never": 0}})
    )
    async with Client(server) as client:
        assert await call_twice(client, "never") == ("never:1", "never:2")
        assert await call_twice(client, "long_lived") == ("long_lived:1", "long_lived:1")


async def test_excluded_tool_stays_uncached_whatever_tool_ttls_says():
    server, _ = counting_server(
        ResponseCachingMiddleware(
            call_tool_settings={
                "excluded_tools": ["long_lived"],
                "tool_ttls": {"long_lived": 3600, "never": 0},
            }
        )
    )
    async with Client(server) as client:
        assert await call_twice(client, "long_lived") == ("long_lived:1", "long_lived:2")
        assert await call_twice(client, "never") == ("never:1", "never:2")
        assert await call_twice(client, "short_lived") == ("short_lived:1", "short_lived:1")


async def test_resource_ttls_match_the_uri():
    server, _ = counting_server(
        ResponseCachingMiddleware(read_resource_settings={"resource_ttls": {"config://*": 0}})
    )
    async with Client(server) as client:
        assert (await client.read_resource("config://fast"))[0].text == "config:1"
        assert (await client.read_resource("config://fast"))[0].text == "config:2"
        assert (await client.read_resource("data://slow"))[0].text == "data:1"
        assert (await client.read_resource("data://slow"))[0].text == "data:1"


async def test_prompt_ttls_match_the_name():
    server, _ = counting_server(
        ResponseCachingMiddleware(get_prompt_settings={"prompt_ttls": {"daily_*": 0}})
    )
    async with Client(server) as client:
        first = await client.get_prompt("daily_note")
        second = await client.get_prompt("daily_note")
        assert first.messages[0].content.text == "daily_note:1"
        assert second.messages[0].content.text == "daily_note:2"
        await client.get_prompt("other_note")
        again = await client.get_prompt("other_note")
        assert again.messages[0].content.text == "other_note:1"


def test_bad_values_are_rejected_by_the_constructor():
    for bad in (-1, 1.5, "60", None, True):
        for kwargs in (
            {"call_tool_settings": {"tool_ttls": {"t": bad}}},
            {"read_resource_settings": {"resource_ttls": {"r": bad}}},
            {"get_prompt_settings": {"prompt_ttls": {"p": bad}}},
        ):
            with pytest.raises(ValueError, match="(tool|resource|prompt)_ttls"):
                ResponseCachingMiddleware(**kwargs)


def test_resolve_ttl_reports_what_would_apply():
    middleware = ResponseCachingMiddleware(
        call_tool_settings={"ttl": 100, "tool_ttls": {"a": 5, "b*": 6, "off": 0}},
        read_resource_settings={"resource_ttls": {"config://*": 7}},
        get_prompt_settings={"ttl": 200, "prompt_ttls": {"p": 8}},
    )
    assert middleware.resolve_ttl("call_tool", "a") == 5
    assert middleware.resolve_ttl("call_tool", "beta") == 6
    assert middleware.resolve_ttl("call_tool", "off") == 0
    assert middleware.resolve_ttl("call_tool", "other") == 100
    assert middleware.resolve_ttl("read_resource", "config://x") == 7
    assert middleware.resolve_ttl("read_resource", "data://x") == 3600
    assert middleware.resolve_ttl("get_prompt", "p") == 8
    assert middleware.resolve_ttl("get_prompt", "q") == 200
    with pytest.raises(ValueError):
        middleware.resolve_ttl("list_tools", "a")


def test_resolve_ttl_reports_zero_for_a_disabled_or_excluded_tool():
    middleware = ResponseCachingMiddleware(
        call_tool_settings={"excluded_tools": ["no"], "tool_ttls": {"no": 50, "yes": 50}},
        read_resource_settings={"enabled": False},
    )
    assert middleware.resolve_ttl("call_tool", "no") == 0
    assert middleware.resolve_ttl("call_tool", "yes") == 50
    assert middleware.resolve_ttl("read_resource", "any://thing") == 0
