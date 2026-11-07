"""Hidden tests for machine-readable limit messages, written from the task's prompt."""

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from langchain.agents import create_agent
from langchain.agents.middleware.model_call_limit import (
    ModelCallLimitExceededError,
    ModelCallLimitMiddleware,
)
from langchain.agents.middleware.tool_call_limit import ToolCallLimitMiddleware
from tests.unit_tests.agents.model import FakeToolCallingModel


@tool
def search(query: str) -> str:
    """Search for something."""
    return f"results for {query}"


def looping_model() -> FakeToolCallingModel:
    return FakeToolCallingModel(
        tool_calls=[[{"name": "search", "args": {"query": "x"}, "id": f"c{i}"}] for i in range(30)]
    )


def run_cut_off(**limiter_kwargs):
    agent = create_agent(
        looping_model(),
        [search],
        middleware=[ModelCallLimitMiddleware(**limiter_kwargs)],
    )
    return agent.invoke({"messages": [HumanMessage("go")]})["messages"][-1]


def test_model_limit_message_carries_marker_and_keeps_its_text():
    last = run_cut_off(run_limit=2)
    assert last.response_metadata["finish_reason"] == "model_call_limit"
    assert last.response_metadata["limit"] == {
        "thread_count": 2,
        "run_count": 2,
        "thread_limit": None,
        "run_limit": 2,
    }
    assert last.content == "Model call limits exceeded: run limit (2/2)"


def test_helper_tells_a_cut_off_run_from_a_model_answer_with_the_same_words():
    from langchain.agents.middleware.model_call_limit import limit_exit_reason

    cut_off = run_cut_off(run_limit=1)
    assert limit_exit_reason(cut_off) == "model_call_limit"

    words = "Model call limits exceeded: run limit (1/1)"
    assert cut_off.content == words
    assert limit_exit_reason(AIMessage(words)) is None
    assert limit_exit_reason(AIMessage(words, response_metadata={"finish_reason": "stop"})) is None
    assert limit_exit_reason(HumanMessage(words)) is None
    assert limit_exit_reason(ToolMessage(words, tool_call_id="1")) is None


def test_on_limit_exceeded_string_replaces_only_the_text():
    last = run_cut_off(run_limit=1, on_limit_exceeded="Out of budget.")
    assert last.content == "Out of budget."
    assert last.response_metadata["finish_reason"] == "model_call_limit"
    assert last.response_metadata["limit"]["run_count"] == 1


def test_on_limit_exceeded_callable_gets_the_counts_once():
    seen = []

    def word(info):
        seen.append(dict(info))
        return f"stopped at {info['run_count']} of {info['run_limit']}"

    last = run_cut_off(run_limit=3, thread_limit=10, on_limit_exceeded=word)
    assert last.content == "stopped at 3 of 3"
    assert seen == [{"thread_count": 3, "run_count": 3, "thread_limit": 10, "run_limit": 3}]
    assert isinstance(last, AIMessage)


def test_thread_counts_in_the_marker_cover_earlier_runs_and_survive_a_checkpointer():
    from langchain.agents.middleware.model_call_limit import limit_exit_reason

    agent = create_agent(
        FakeToolCallingModel(tool_calls=[[]]),
        [search],
        middleware=[ModelCallLimitMiddleware(thread_limit=2)],
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "t"}}
    first = agent.invoke({"messages": [HumanMessage("one")]}, config)["messages"][-1]
    assert limit_exit_reason(first) is None
    agent.invoke({"messages": [HumanMessage("two")]}, config)
    third = agent.invoke({"messages": [HumanMessage("three")]}, config)["messages"][-1]

    assert third.response_metadata["limit"]["thread_count"] == 2
    assert third.response_metadata["limit"]["thread_limit"] == 2
    stored = agent.get_state(config).values["messages"][-1]
    assert limit_exit_reason(stored) == "model_call_limit"


def test_tool_limit_marks_the_final_message_and_not_the_tool_messages():
    from langchain.agents.middleware.model_call_limit import limit_exit_reason

    agent = create_agent(
        looping_model(),
        [search],
        middleware=[
            ToolCallLimitMiddleware(tool_name="search", run_limit=1, exit_behavior="end")
        ],
    )
    messages = agent.invoke({"messages": [HumanMessage("go")]})["messages"]
    last = messages[-1]
    assert last.response_metadata["finish_reason"] == "tool_call_limit"
    limit = last.response_metadata["limit"]
    assert set(limit) == {"tool_name", "thread_count", "run_count", "thread_limit", "run_limit"}
    assert limit["tool_name"] == "search"
    assert limit["run_count"] == 2
    assert limit["thread_limit"] is None
    assert limit["run_limit"] == 1
    assert "run limit exceeded (2/1 calls)" in last.content
    assert limit_exit_reason(last) == "tool_call_limit"
    tool_messages = [m for m in messages if isinstance(m, ToolMessage)]
    assert tool_messages
    assert all("limit" not in m.response_metadata for m in tool_messages)
    assert all(limit_exit_reason(m) is None for m in tool_messages)


def test_tool_limit_for_all_tools_reports_no_tool_name():
    agent = create_agent(
        looping_model(),
        [search],
        middleware=[ToolCallLimitMiddleware(run_limit=1, exit_behavior="end")],
    )
    last = agent.invoke({"messages": [HumanMessage("go")]})["messages"][-1]
    assert last.response_metadata["finish_reason"] == "tool_call_limit"
    assert last.response_metadata["limit"]["tool_name"] is None


def test_constructor_rejects_bad_options():
    limiter = ModelCallLimitMiddleware(run_limit=1, on_limit_exceeded="fine")
    assert limiter.run_limit == 1
    ModelCallLimitMiddleware(run_limit=1, on_limit_exceeded=lambda info: "fine")
    with pytest.raises(TypeError):
        ModelCallLimitMiddleware(run_limit=1, on_limit_exceeded=42)
    with pytest.raises(ValueError):
        ModelCallLimitMiddleware(run_limit=1, exit_behavior="error", on_limit_exceeded="no")


def test_error_mode_still_raises_with_its_own_text():
    agent = create_agent(
        looping_model(),
        [search],
        middleware=[ModelCallLimitMiddleware(run_limit=1, exit_behavior="error")],
    )
    with pytest.raises(ModelCallLimitExceededError, match="run limit"):
        agent.invoke({"messages": [HumanMessage("go")]})
    # The helper is part of the same feature: an exception writes no message to mark.
    from langchain.agents.middleware.model_call_limit import limit_exit_reason

    assert limit_exit_reason(AIMessage("anything")) is None


async def test_async_run_gets_the_marker_and_custom_text():
    agent = create_agent(
        looping_model(),
        [search],
        middleware=[ModelCallLimitMiddleware(run_limit=1, on_limit_exceeded="async stop")],
    )
    result = await agent.ainvoke({"messages": [HumanMessage("go")]})
    last = result["messages"][-1]
    assert last.content == "async stop"
    assert last.response_metadata["finish_reason"] == "model_call_limit"
