"""Hidden tests for a callable create_agent(response_format=...)."""

import asyncio
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel, Field
from typing_extensions import NotRequired

from langchain.agents import create_agent
from langchain.agents.middleware import AgentState, wrap_model_call
from langchain.agents.structured_output import AutoStrategy, ProviderStrategy, ToolStrategy


class QuickAnswer(BaseModel):
    """A short answer."""

    answer: str


class DetailedReport(BaseModel):
    """A detailed report."""

    title: str
    points: list[str]


class ModeState(AgentState):
    mode: NotRequired[str]


@tool
def get_weather(city: str) -> str:
    """Get the weather."""
    return f"sunny in {city}"


class Scripted(BaseChatModel):
    replies: list = Field(default_factory=list)
    seen: list = Field(default_factory=list)
    binds: list = Field(default_factory=list)

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        self.seen.append(list(messages))
        return ChatResult(generations=[ChatGeneration(message=self.replies[len(self.seen) - 1])])

    async def _agenerate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        return self._generate(messages)

    def bind_tools(self, tools: Any, **kwargs: Any) -> "Scripted":
        names = [t.name if hasattr(t, "name") else t.get("name") for t in tools]
        self.binds.append({"tools": names, **kwargs})
        return self

    @property
    def _llm_type(self) -> str:
        return "scripted-format-test"


def structured_call(name: str, args: dict, call_id: str = "s1") -> AIMessage:
    return AIMessage("", tool_calls=[{"name": name, "args": args, "id": call_id}])


def pick(state, runtime):
    mode = state.get("mode")
    if mode == "detailed":
        return DetailedReport
    if mode == "quick":
        return ToolStrategy(QuickAnswer)
    return None


def test_tool_strategy_schema_not_known_at_build_time():
    model = Scripted(replies=[structured_call("QuickAnswer", {"answer": "42"})])
    agent = create_agent(model, [get_weather], response_format=pick, state_schema=ModeState)
    result = agent.invoke({"messages": [HumanMessage("q")], "mode": "quick"})
    assert result["structured_response"] == QuickAnswer(answer="42")
    assert len(model.seen) == 1
    assert "QuickAnswer" in model.binds[0]["tools"]
    assert "get_weather" in model.binds[0]["tools"]
    assert model.binds[0].get("tool_choice") == "any"


def test_raw_schema_from_callable_and_switching_modes():
    model = Scripted(
        replies=[
            structured_call("DetailedReport", {"title": "t", "points": ["a", "b"]}),
            structured_call("QuickAnswer", {"answer": "short"}, "s2"),
        ]
    )
    agent = create_agent(model, [get_weather], response_format=pick, state_schema=ModeState)
    first = agent.invoke({"messages": [HumanMessage("q")], "mode": "detailed"})
    assert first["structured_response"] == DetailedReport(title="t", points=["a", "b"])
    assert "DetailedReport" in model.binds[0]["tools"]
    assert "QuickAnswer" not in model.binds[0]["tools"]
    second = agent.invoke({"messages": [HumanMessage("q")], "mode": "quick"})
    assert second["structured_response"] == QuickAnswer(answer="short")
    assert "DetailedReport" not in model.binds[1]["tools"]


def test_callable_gets_state_and_runtime_on_every_model_call():
    calls = []

    def recorder(state, runtime):
        calls.append((state.get("mode"), len(state["messages"]), hasattr(runtime, "context")))
        return None

    model = Scripted(
        replies=[
            AIMessage("", tool_calls=[{"name": "get_weather", "args": {"city": "sf"}, "id": "w"}]),
            AIMessage("it is sunny"),
        ]
    )
    agent = create_agent(model, [get_weather], response_format=recorder, state_schema=ModeState)
    result = agent.invoke({"messages": [HumanMessage("weather?")], "mode": "chat"})
    assert calls == [("chat", 1, True), ("chat", 3, True)]
    assert result["messages"][-1].text == "it is sunny"
    assert result.get("structured_response") is None
    for bound in model.binds:
        assert bound["tools"] == ["get_weather"]
        assert bound.get("tool_choice") != "any"


def test_provider_strategy_from_callable():
    model = Scripted(replies=[AIMessage('{"answer": "native"}')])
    agent = create_agent(
        model, [get_weather], response_format=lambda state, runtime: ProviderStrategy(QuickAnswer)
    )
    result = agent.invoke({"messages": [HumanMessage("q")]})
    assert result["structured_response"] == QuickAnswer(answer="native")
    assert "response_format" in model.binds[0]


def test_middleware_sees_resolved_format_and_can_override():
    seen = []

    @wrap_model_call
    def spy(request, handler):
        seen.append(request.response_format)
        return handler(request.override(response_format=ToolStrategy(QuickAnswer)))

    model = Scripted(replies=[structured_call("QuickAnswer", {"answer": "overridden"})])
    agent = create_agent(
        model, [get_weather], response_format=pick, state_schema=ModeState, middleware=[spy]
    )
    result = agent.invoke({"messages": [HumanMessage("q")], "mode": "detailed"})
    assert isinstance(seen[0], AutoStrategy)
    assert seen[0].schema is DetailedReport
    assert result["structured_response"] == QuickAnswer(answer="overridden")


def test_validation_retry_and_text_end_without_other_tools():
    model = Scripted(
        replies=[
            structured_call("QuickAnswer", {"wrong": 1}, "s1"),
            structured_call("QuickAnswer", {"answer": "fixed"}, "s2"),
        ]
    )
    agent = create_agent(model, [], response_format=pick, state_schema=ModeState)
    result = agent.invoke({"messages": [HumanMessage("q")], "mode": "quick"})
    assert len(model.seen) == 2
    assert result["structured_response"] == QuickAnswer(answer="fixed")
    assert any(isinstance(m, ToolMessage) and m.tool_call_id == "s1" for m in result["messages"])

    model = Scripted(replies=[AIMessage("just chatting"), AIMessage("never")])
    agent = create_agent(model, [], response_format=pick, state_schema=ModeState)
    result = agent.invoke({"messages": [HumanMessage("hi")], "mode": "chat"})
    assert len(model.seen) == 1
    assert result["messages"][-1].text == "just chatting"
    assert result.get("structured_response") is None


def test_structured_response_does_not_linger_across_turns():
    model = Scripted(
        replies=[structured_call("QuickAnswer", {"answer": "one"}), AIMessage("plain")]
    )
    agent = create_agent(
        model, [get_weather], response_format=pick, state_schema=ModeState, checkpointer=InMemorySaver()
    )
    config = {"configurable": {"thread_id": "t"}}
    first = agent.invoke({"messages": [HumanMessage("q")], "mode": "quick"}, config)
    assert first["structured_response"] == QuickAnswer(answer="one")
    second = agent.invoke({"messages": [HumanMessage("hi")], "mode": "chat"}, config)
    assert second.get("structured_response") is None
    assert second["messages"][-1].text == "plain"


def test_async_tool_strategy_from_callable():
    model = Scripted(replies=[structured_call("QuickAnswer", {"answer": "async"})])
    agent = create_agent(model, [get_weather], response_format=pick, state_schema=ModeState)
    result = asyncio.run(agent.ainvoke({"messages": [HumanMessage("q")], "mode": "quick"}))
    assert result["structured_response"] == QuickAnswer(answer="async")
