"""Hidden tests for wrapped middleware errors, written from the task's prompt."""

import pytest
from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command, interrupt

from langchain.agents import create_agent
from langchain.agents.middleware import ToolRetryMiddleware
from langchain.agents.middleware.types import AgentMiddleware
from tests.unit_tests.agents.model import FakeToolCallingModel


@tool
def search(query: str, secret: str = "") -> str:
    """Search."""
    return f"results for {query}"


@tool
def flaky(query: str) -> str:
    """Always fails."""
    msg = "tool blew up"
    raise KeyError(msg)


def one_tool_call(name="search"):
    return FakeToolCallingModel(
        tool_calls=[[{"name": name, "args": {"query": "q", "secret": "s3cret"}, "id": "c1"}], []]
    )


def raising_middleware(hook_name, name="Broken"):
    def hook(self, *args, **kwargs):
        msg = f"boom in {hook_name}"
        raise ValueError(msg)

    return type(name, (AgentMiddleware,), {hook_name: hook})()


def go(agent):
    return agent.invoke({"messages": [HumanMessage("hello there")]})


def wrap_agent(middleware, tools=(search,), model=None):
    return create_agent(
        model or one_tool_call(),
        list(tools),
        middleware=middleware,
        middleware_errors="wrap",
    )


def test_node_hooks_are_wrapped_and_say_where_they_failed():
    from langchain.agents.errors import MiddlewareError

    for hook in ("before_agent", "before_model", "after_model", "after_agent"):
        agent = wrap_agent([raising_middleware(hook)])
        with pytest.raises(MiddlewareError) as caught:
            go(agent)
        error = caught.value
        assert error.middleware_name == "Broken"
        assert error.hook == hook
        assert isinstance(error.original_error, ValueError)
        assert error.__cause__ is error.original_error
        assert str(error) == f"Middleware 'Broken' failed in hook '{hook}': boom in {hook}"
        assert isinstance(error.request_context["message_count"], int)
        assert error.request_context["message_count"] >= 1


def test_tool_hook_context_has_names_and_no_values():
    from langchain.agents.errors import MiddlewareError

    agent = wrap_agent([raising_middleware("wrap_tool_call")])
    with pytest.raises(MiddlewareError) as caught:
        go(agent)
    error = caught.value
    assert error.hook == "wrap_tool_call"
    assert error.request_context == {
        "tool_name": "search",
        "tool_args_keys": ["query", "secret"],
        "call_id": "c1",
    }
    assert "s3cret" not in str(error.request_context)


def test_model_hook_context_counts_messages_without_text():
    from langchain.agents.errors import MiddlewareError

    agent = wrap_agent([raising_middleware("wrap_model_call")])
    with pytest.raises(MiddlewareError) as caught:
        go(agent)
    error = caught.value
    assert error.hook == "wrap_model_call"
    assert error.request_context == {"message_count": 1}
    assert "hello there" not in str(error.request_context)


def test_default_and_explicit_raise_leave_the_exception_alone():
    from langchain.agents.errors import MiddlewareError

    for kwargs in ({}, {"middleware_errors": "raise"}):
        agent = create_agent(
            one_tool_call(), [search], middleware=[raising_middleware("before_model")], **kwargs
        )
        with pytest.raises(ValueError, match="boom in before_model") as caught:
            go(agent)
        assert not isinstance(caught.value, MiddlewareError)


def test_an_unknown_mode_is_refused():
    wrap_agent([])
    with pytest.raises(ValueError):
        create_agent(one_tool_call(), [search], middleware_errors="log")


def test_tool_failure_passing_through_a_hook_is_not_blamed_on_it():
    class Passthrough(AgentMiddleware):
        def wrap_tool_call(self, request, handler):
            return handler(request)

    agent = wrap_agent([Passthrough()], tools=[flaky], model=one_tool_call("flaky"))
    with pytest.raises(KeyError, match="tool blew up"):
        go(agent)


def test_model_failure_passing_through_a_hook_is_not_blamed_on_it():
    class FailingModel(FakeToolCallingModel):
        def _generate(self, messages, *args, **kwargs):
            msg = "provider down"
            raise ConnectionError(msg)

    class Passthrough(AgentMiddleware):
        def wrap_model_call(self, request, handler):
            return handler(request)

    agent = wrap_agent([Passthrough()], model=FailingModel())
    with pytest.raises(ConnectionError, match="provider down"):
        go(agent)


def test_retry_middleware_giving_up_reraises_the_tools_own_error():
    agent = wrap_agent(
        [ToolRetryMiddleware(max_retries=1, initial_delay=0, on_failure="error", jitter=False)],
        tools=[flaky],
        model=one_tool_call("flaky"),
    )
    with pytest.raises(KeyError, match="tool blew up"):
        go(agent)


def test_a_different_exception_built_from_the_handlers_is_the_hooks_own():
    from langchain.agents.errors import MiddlewareError

    class Translating(AgentMiddleware):
        def wrap_tool_call(self, request, handler):
            try:
                return handler(request)
            except KeyError as e:
                msg = f"translated {e}"
                raise RuntimeError(msg) from e

    agent = wrap_agent([Translating()], tools=[flaky], model=one_tool_call("flaky"))
    with pytest.raises(MiddlewareError) as caught:
        go(agent)
    assert caught.value.middleware_name == "Translating"
    assert caught.value.hook == "wrap_tool_call"
    assert isinstance(caught.value.original_error, RuntimeError)


def test_inner_failure_stays_attributed_to_the_inner_middleware():
    from langchain.agents.errors import MiddlewareError

    class Outer(AgentMiddleware):
        def wrap_tool_call(self, request, handler):
            return handler(request)

        def wrap_model_call(self, request, handler):
            return handler(request)

    for hook in ("wrap_tool_call", "wrap_model_call"):
        agent = wrap_agent([Outer(), raising_middleware(hook, name="Inner")])
        with pytest.raises(MiddlewareError) as caught:
            go(agent)
        assert caught.value.middleware_name == "Inner"
        assert isinstance(caught.value.original_error, ValueError)


def test_interrupts_in_hooks_still_work():
    from langchain.agents.errors import MiddlewareError

    class Asks(AgentMiddleware):
        def before_model(self, state, runtime):
            answer = interrupt("may I?")
            if answer != "yes":
                msg = "denied"
                raise ValueError(msg)

    agent = create_agent(
        one_tool_call(),
        [search],
        middleware=[Asks()],
        middleware_errors="wrap",
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "t"}}
    paused = agent.invoke({"messages": [HumanMessage("hi")]}, config)
    assert paused["__interrupt__"][0].value == "may I?"
    with pytest.raises(MiddlewareError) as caught:
        agent.invoke(Command(resume="no"), config)
    assert caught.value.middleware_name == "Asks"
    assert caught.value.hook == "before_model"


def test_healthy_middleware_is_unaffected_by_the_mode():
    class Fine(AgentMiddleware):
        def before_model(self, state, runtime):
            return None

        def wrap_tool_call(self, request, handler):
            return handler(request)

    result = go(wrap_agent([Fine()]))
    assert any(isinstance(m, ToolMessage) and m.content == "results for q" for m in result["messages"])


async def test_async_hooks_report_the_sync_hook_name():
    from langchain.agents.errors import MiddlewareError

    async def async_hook(self, *args, **kwargs):
        msg = "async boom"
        raise ValueError(msg)

    for async_name, hook in (
        ("abefore_agent", "before_agent"),
        ("abefore_model", "before_model"),
        ("aafter_model", "after_model"),
        ("aafter_agent", "after_agent"),
        ("awrap_model_call", "wrap_model_call"),
        ("awrap_tool_call", "wrap_tool_call"),
    ):
        middleware = type("AsyncBroken", (AgentMiddleware,), {async_name: async_hook})()
        agent = wrap_agent([middleware])
        with pytest.raises(MiddlewareError) as caught:
            await agent.ainvoke({"messages": [HumanMessage("hi")]})
        assert caught.value.hook == hook
        assert caught.value.middleware_name == "AsyncBroken"
        assert str(caught.value).endswith(": async boom")


async def test_async_handler_failures_are_not_blamed_on_the_hook():
    class Passthrough(AgentMiddleware):
        async def awrap_tool_call(self, request, handler):
            return await handler(request)

    agent = wrap_agent([Passthrough()], tools=[flaky], model=one_tool_call("flaky"))
    with pytest.raises(KeyError, match="tool blew up"):
        await agent.ainvoke({"messages": [HumanMessage("hi")]})
