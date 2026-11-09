"""Hidden tests for LLMToolSelectorMiddleware(select_per=...)."""

import asyncio
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field

from langchain.agents import create_agent
from langchain.agents.middleware import LLMToolSelectorMiddleware
from langchain.messages import AIMessage
from tests.unit_tests.agents.model import FakeToolCallingModel


@tool
def get_weather(location: str) -> str:
    """Get current weather for a location."""
    return f"sunny in {location}"


@tool
def search_web(query: str) -> str:
    """Search the web."""
    return f"results for {query}"


@tool
def calculate(expression: str) -> str:
    """Do math."""
    return "42"


@tool
def send_email(to: str) -> str:
    """Send an email."""
    return "sent"


TOOLS = [get_weather, search_web, calculate, send_email]


class Selector(BaseChatModel):
    """Selection model: returns its picks in order, then repeats the last one."""

    picks: list = Field(default_factory=list)
    calls: int = 0

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=AIMessage(""))])

    @property
    def _llm_type(self) -> str:
        return "selector-test"

    def with_structured_output(self, schema: Any, **kwargs: Any) -> Any:
        def pick(_messages: Any) -> dict:
            choice = self.picks[min(self.calls, len(self.picks) - 1)]
            self.calls += 1
            return {"tools": list(choice)}

        return RunnableLambda(pick)


class Main(FakeToolCallingModel):
    bound: list = Field(default_factory=list)

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        self.bound.append([t.name for t in tools if not isinstance(t, dict)])
        return super().bind_tools(tools, **kwargs)


def main_model() -> Main:
    return Main(
        tool_calls=[
            [{"name": "get_weather", "args": {"location": "sf"}, "id": "w1"}],
            [{"name": "search_web", "args": {"query": "q"}, "id": "s1"}],
            [],
        ]
    )


def test_turn_mode_selects_once_and_reuses_the_choice():
    selector = Selector(picks=[["get_weather", "search_web"], ["calculate"]])
    model = main_model()
    mw = LLMToolSelectorMiddleware(model=selector, select_per="turn")
    agent = create_agent(model, TOOLS, middleware=[mw])
    agent.invoke({"messages": [HumanMessage("weather and news")]})
    assert selector.calls == 1
    assert model.bound == [["get_weather", "search_web"]] * 3


def test_model_call_mode_is_unchanged():
    selector = Selector(picks=[["get_weather", "search_web"], ["search_web"], ["calculate"]])
    model = main_model()
    mw = LLMToolSelectorMiddleware(model=selector, select_per="model_call")
    agent = create_agent(model, TOOLS, middleware=[mw])
    agent.invoke({"messages": [HumanMessage("weather and news")]})
    assert selector.calls == 3
    assert model.bound == [["get_weather", "search_web"], ["search_web"], ["calculate"]]


def test_new_turn_selects_again_with_checkpointer():
    selector = Selector(picks=[["get_weather", "search_web"], ["calculate", "search_web"], ["send_email"]])
    model = main_model()
    mw = LLMToolSelectorMiddleware(model=selector, select_per="turn")
    agent = create_agent(model, TOOLS, middleware=[mw], checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "t1"}}
    agent.invoke({"messages": [HumanMessage("first")]}, config)
    agent.invoke({"messages": [HumanMessage("second")]}, config)
    assert selector.calls == 2
    assert model.bound[:3] == [["get_weather", "search_web"]] * 3
    assert model.bound[3:] == [["search_web", "calculate"]] * 3


def test_always_include_and_max_tools_are_kept_on_reused_calls():
    selector = Selector(picks=[["search_web", "get_weather", "calculate"], ["calculate"]])
    model = main_model()
    mw = LLMToolSelectorMiddleware(
        model=selector, select_per="turn", max_tools=2, always_include=["send_email"]
    )
    agent = create_agent(model, TOOLS, middleware=[mw])
    agent.invoke({"messages": [HumanMessage("hi")]})
    assert selector.calls == 1
    assert len(model.bound) == 3
    for names in model.bound:
        assert sorted(names) == ["get_weather", "search_web", "send_email"]


def test_separate_threads_keep_separate_selections():
    selector = Selector(picks=[["get_weather"], ["search_web"], ["calculate"]])
    model = main_model()
    mw = LLMToolSelectorMiddleware(model=selector, select_per="turn")
    agent = create_agent(model, TOOLS, middleware=[mw], checkpointer=InMemorySaver())
    agent.invoke({"messages": [HumanMessage("same words")]}, {"configurable": {"thread_id": "a"}})
    agent.invoke({"messages": [HumanMessage("same words")]}, {"configurable": {"thread_id": "b"}})
    assert selector.calls == 2
    assert model.bound == [["get_weather"]] * 3 + [["search_web"]] * 3


def test_async_turn_mode():
    selector = Selector(picks=[["search_web"], ["calculate"]])
    model = main_model()
    mw = LLMToolSelectorMiddleware(model=selector, select_per="turn")
    agent = create_agent(model, TOOLS, middleware=[mw])
    asyncio.run(agent.ainvoke({"messages": [HumanMessage("news")]}))
    assert selector.calls == 1
    assert model.bound == [["search_web"]] * 3


def test_invalid_select_per_rejected():
    mw = LLMToolSelectorMiddleware(select_per="turn")
    assert isinstance(mw, LLMToolSelectorMiddleware)
    for bad in ("per_turn", "call", ""):
        with pytest.raises(ValueError):
            LLMToolSelectorMiddleware(select_per=bad)
