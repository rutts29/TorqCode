"""Hidden tests for opt-in provider listing caches, written from the task's prompt."""

import asyncio

import pytest

from fastmcp import Client, FastMCP
from fastmcp.prompts import Prompt
from fastmcp.resources import Resource, ResourceTemplate
from fastmcp.server.providers.aggregate import AggregateProvider
from fastmcp.server.providers.base import Provider
from fastmcp.server.transforms import Namespace
from fastmcp.tools import Tool


def make_tool(name: str) -> Tool:
    def fn() -> str:
        return f"ran {name}"

    return Tool.from_function(fn, name=name)


class Counting(Provider):
    """A provider whose listings are counted, and can be made slow or failing."""

    def __init__(self, names=("alpha",), **kwargs):
        super().__init__(**kwargs)
        self.names = list(names)
        self.calls = {"tools": 0, "resources": 0, "templates": 0, "prompts": 0}
        self.gate: asyncio.Event | None = None
        self.fail = False

    async def _list_tools(self):
        self.calls["tools"] += 1
        if self.gate is not None:
            await self.gate.wait()
        if self.fail:
            raise RuntimeError("catalog unavailable")
        return [make_tool(n) for n in self.names]

    async def _list_resources(self):
        self.calls["resources"] += 1

        def read() -> str:
            return "data"

        return [Resource.from_function(read, uri="data://one", name="one")]

    async def _list_resource_templates(self):
        self.calls["templates"] += 1

        def item(item_id: str) -> str:
            return item_id

        return [
            ResourceTemplate.from_function(
                item, uri_template="data://item/{item_id}", name="item"
            )
        ]

    async def _list_prompts(self):
        self.calls["prompts"] += 1

        def greet() -> str:
            return "hello"

        return [Prompt.from_function(greet, name="greet")]


async def tool_names(provider: Provider) -> list[str]:
    return sorted(t.name for t in await provider.list_tools())


async def test_listing_is_served_from_cache_until_it_expires():
    p = Counting(cache_ttl=0.4)
    assert await tool_names(p) == ["alpha"]
    p.names = ["beta"]
    assert await tool_names(p) == ["alpha"]
    assert await tool_names(p) == ["alpha"]
    assert p.calls["tools"] == 1
    await asyncio.sleep(0.6)
    assert await tool_names(p) == ["beta"]
    assert p.calls["tools"] == 2

    # The four listings are cached separately.
    for _ in range(3):
        await p.list_resources()
        await p.list_resource_templates()
        await p.list_prompts()
    assert p.calls["resources"] == 1
    assert p.calls["templates"] == 1
    assert p.calls["prompts"] == 1


async def test_no_caching_without_a_positive_ttl():
    for p in (Counting(cache_ttl=None), Counting(cache_ttl=0), Counting()):
        await p.list_tools()
        await p.list_tools()
        await p.list_prompts()
        await p.list_prompts()
        assert p.calls["tools"] == 2
        assert p.calls["prompts"] == 2


async def test_negative_ttl_is_rejected():
    ok = Counting(cache_ttl=1)
    assert await tool_names(ok) == ["alpha"]
    agg_ok = AggregateProvider(cache_ttl=2.5)
    assert await agg_ok.list_tools() == []
    with pytest.raises(ValueError):
        Counting(cache_ttl=-1)
    with pytest.raises(ValueError):
        AggregateProvider(cache_ttl=-0.5)


async def test_default_lookups_use_the_cached_listing_and_transforms_still_apply():
    p = Counting(cache_ttl=60)
    await p.list_tools()
    assert (await p.get_tool("alpha")).name == "alpha"
    assert await p.get_tool("missing") is None
    assert (await p.get_resource("data://one")) is not None
    assert (await p.get_resource_template("data://item/7")) is not None
    assert (await p.get_prompt("greet")) is not None
    await p.get_resource("data://one")
    await p.get_prompt("greet")
    assert p.calls == {"tools": 1, "resources": 1, "templates": 1, "prompts": 1}

    # A transform added to this provider applies at once.
    p.add_transform(Namespace("ns"))
    assert await tool_names(p) == ["ns_alpha"]
    assert (await p.get_tool("ns_alpha")).name == "ns_alpha"


async def test_concurrent_callers_share_one_load():
    p = Counting(cache_ttl=60)
    p.gate = asyncio.Event()
    waiters = [asyncio.create_task(p.list_tools()) for _ in range(5)]
    await asyncio.sleep(0.05)
    assert p.calls["tools"] == 1
    p.gate.set()
    results = await asyncio.gather(*waiters)
    assert all([t.name for t in r] == ["alpha"] for r in results)
    assert p.calls["tools"] == 1
    await p.list_tools()
    assert p.calls["tools"] == 1


async def test_a_failed_load_reaches_every_waiter_and_is_not_stored():
    p = Counting(cache_ttl=60)
    p.fail = True
    p.gate = asyncio.Event()
    waiters = [asyncio.create_task(p.list_tools()) for _ in range(3)]
    await asyncio.sleep(0.05)
    p.gate.set()
    results = await asyncio.gather(*waiters, return_exceptions=True)
    assert all(isinstance(r, RuntimeError) for r in results)
    assert p.calls["tools"] == 1

    p.fail = False
    p.gate = None
    assert await tool_names(p) == ["alpha"]
    assert p.calls["tools"] == 2
    assert await tool_names(p) == ["alpha"]
    assert p.calls["tools"] == 2


async def test_invalidate_during_a_load_discards_that_load():
    p = Counting(names=["old"], cache_ttl=60)
    p.gate = asyncio.Event()
    first = asyncio.create_task(p.list_tools())
    await asyncio.sleep(0.05)
    assert p.calls["tools"] == 1

    p.invalidate_cache()
    p.names = ["new"]
    second = asyncio.create_task(p.list_tools())
    await asyncio.sleep(0.05)
    # The caller after the invalidation did not join the old load.
    assert p.calls["tools"] == 2
    p.gate.set()
    first_result, second_result = await asyncio.gather(first, second)
    assert [t.name for t in second_result] == ["new"]
    assert len(first_result) == 1
    p.gate = None

    # What is stored is the second load, not the first.
    assert await tool_names(p) == ["new"]
    assert p.calls["tools"] == 2

    # And a plain invalidation forces a reload.
    p.names = ["newer"]
    p.invalidate_cache()
    assert await tool_names(p) == ["newer"]
    assert p.calls["tools"] == 3


async def test_aggregate_cache_and_invalidation_from_a_child():
    child = Counting(names=["a"])
    agg = AggregateProvider(cache_ttl=60)
    agg.add_provider(child, namespace="cat")
    assert await tool_names(agg) == ["cat_a"]
    assert await tool_names(agg) == ["cat_a"]
    assert child.calls["tools"] == 1

    child.names = ["a", "b"]
    assert await tool_names(agg) == ["cat_a"]
    child.invalidate_cache()
    assert await tool_names(agg) == ["cat_a", "cat_b"]
    assert child.calls["tools"] == 2

    # Adding a provider invalidates the aggregate.
    agg.add_provider(Counting(names=["z"]))
    assert await tool_names(agg) == ["cat_a", "cat_b", "z"]

    # A provider made with wrap_transform() passes invalidation up too.
    inner = Counting(names=["w"])
    outer = AggregateProvider(cache_ttl=60)
    outer.add_provider(inner.wrap_transform(Namespace("wrapped")))
    assert await tool_names(outer) == ["wrapped_w"]
    inner.names = ["w2"]
    inner.invalidate_cache()
    assert await tool_names(outer) == ["wrapped_w2"]


async def test_aggregate_does_not_store_a_listing_with_a_failed_child():
    good = Counting(names=["good"])
    bad = Counting(names=["bad"])
    bad.fail = True
    agg = AggregateProvider([good, bad], cache_ttl=60)
    assert await tool_names(agg) == ["good"]
    assert await tool_names(agg) == ["good"]
    assert good.calls["tools"] == 2
    bad.fail = False
    assert await tool_names(agg) == ["bad", "good"]
    assert await tool_names(agg) == ["bad", "good"]
    assert good.calls["tools"] == 3

    # The failing provider is nested inside a child aggregate.
    deep_bad = Counting(names=["deep"])
    deep_bad.fail = True
    middle = AggregateProvider([deep_bad])
    top = AggregateProvider([Counting(names=["top"]), middle], cache_ttl=60)
    assert await tool_names(top) == ["top"]
    deep_bad.fail = False
    assert await tool_names(top) == ["deep", "top"]
    assert deep_bad.calls["tools"] == 2


async def test_server_changes_reach_a_caching_aggregate_above_it():
    server = FastMCP("inner")

    @server.tool
    def ping() -> str:
        return "pong"

    agg = AggregateProvider(cache_ttl=60)
    agg.add_provider(server)
    assert await tool_names(agg) == ["ping"]

    @server.tool
    def pong() -> str:
        return "ping"

    assert await tool_names(agg) == ["ping", "pong"]
    server.local_provider.remove_tool("pong")
    assert await tool_names(agg) == ["ping"]
    server.disable(names={"ping"})
    assert await tool_names(agg) == []
    server.enable(names={"ping"})
    assert await tool_names(agg) == ["ping"]
    server.add_transform(Namespace("srv"))
    assert await tool_names(agg) == ["srv_ping"]


async def test_changes_in_a_mounted_server_reach_the_top_of_the_tree():
    child = FastMCP("child")

    @child.tool
    def ping() -> str:
        return "pong"

    parent = FastMCP("parent")
    parent.mount(child, namespace="c")
    top = AggregateProvider(cache_ttl=60)
    top.add_provider(parent)
    assert await tool_names(top) == ["c_ping"]

    child.add_tool(make_tool("extra"))
    assert await tool_names(top) == ["c_extra", "c_ping"]


@pytest.mark.timeout(30)
async def test_a_caching_provider_behind_a_server_serves_clients():
    catalog = Counting(names=["alpha", "beta"], cache_ttl=60)
    server = FastMCP("srv", cache_ttl=5)
    server.add_provider(catalog)
    async with Client(server) as client:
        assert sorted(t.name for t in await client.list_tools()) == ["alpha", "beta"]
        assert sorted(t.name for t in await client.list_tools()) == ["alpha", "beta"]
        result = await client.call_tool("alpha", {})
        assert result.content[0].text == "ran alpha"
    assert catalog.calls["tools"] == 1

    catalog.names = ["gamma"]
    catalog.invalidate_cache()
    async with Client(server) as client:
        assert [t.name for t in await client.list_tools()] == ["gamma"]
    assert catalog.calls["tools"] == 2
