"""Hidden tests for create_agent(invalid_tool_call_retries=...)."""

import asyncio
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from pydantic import Field

from langchain.agents import create_agent
from langchain.agents.middleware import ToolErrorMiddleware, wrap_model_call

RUNS: list = []


@tool
def read_file(file_path: str) -> str:
    """Read a file."""
    RUNS.append(file_path)
    return f"contents of {file_path}"


@tool
def explode(file_path: str) -> str:
    """Always fails while running."""
    msg = "disk on fire"
    raise RuntimeError(msg)


class Scripted(BaseChatModel):
    replies: list = Field(default_factory=list)
    seen: list = Field(default_factory=list)

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        self.seen.append(list(messages))
        reply = self.replies[len(self.seen) - 1]
        return ChatResult(generations=[ChatGeneration(message=reply)])

    async def _agenerate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        return self._generate(messages)

    def bind_tools(self, tools: Any, **kwargs: Any) -> "Scripted":
        return self

    @property
    def _llm_type(self) -> str:
        return "scripted-retry-test"


def bad(call_id: str = "b1", name: str = "read_file") -> AIMessage:
    return AIMessage("", tool_calls=[{"name": name, "args": {"path": "a.txt"}, "id": call_id}])


def good(call_id: str = "g1") -> AIMessage:
    return AIMessage("", tool_calls=[{"name": "read_file", "args": {"file_path": "a.txt"}, "id": call_id}])


def text(words: str) -> AIMessage:
    return AIMessage(words)


def reminder(names: str) -> str:
    return (
        f"Your last tool call ({names}) had invalid arguments and was not run. "
        "Call the tool again with corrected arguments instead of answering in text."
    )


def run(replies, retries, *, tools=(read_file,), middleware=(), use_async=False):
    RUNS.clear()
    model = Scripted(replies=replies)
    agent = create_agent(
        model, list(tools), middleware=list(middleware), invalid_tool_call_retries=retries
    )
    payload = {"messages": [HumanMessage("open a.txt")]}
    if use_async:
        result = asyncio.run(agent.ainvoke(payload))
    else:
        result = agent.invoke(payload)
    return model, result["messages"]


def test_text_answer_after_invalid_call_is_retried_with_reminder():
    model, messages = run([bad(), text("here is the call"), good(), text("done")], 1)
    assert len(model.seen) == 4
    retry_input = model.seen[2]
    assert isinstance(retry_input[-1], HumanMessage)
    assert retry_input[-1].content == reminder("`read_file`")
    assert retry_input[-2].text == "here is the call"
    assert RUNS == ["a.txt"]
    assert messages[-1].text == "done"
    assert [m.text for m in messages if isinstance(m, AIMessage) and not m.tool_calls] == [
        "here is the call",
        "done",
    ]
    assert not any(
        isinstance(m, HumanMessage) and "invalid arguments" in m.text for m in messages
    )
    assert all("invalid arguments" not in m[-1].text for m in (model.seen[0], model.seen[1], model.seen[3]))


def test_zero_retries_keeps_todays_behaviour():
    model, messages = run([bad(), text("here is the call"), good()], 0)
    assert len(model.seen) == 2
    assert messages[-1].text == "here is the call"
    assert RUNS == []


def test_retries_are_bounded():
    replies = [bad(), text("t1"), text("t2"), text("t3"), text("never")]
    model, messages = run(replies, 2)
    assert len(model.seen) == 4
    assert model.seen[2][-1].content == reminder("`read_file`")
    assert model.seen[3][-1].content == reminder("`read_file`")
    assert messages[-1].text == "t3"


def test_tool_that_raised_is_not_an_invalid_call():
    middleware = ToolErrorMiddleware(lambda exc, req: f"failed: {type(exc).__name__}")
    replies = [
        AIMessage("", tool_calls=[{"name": "explode", "args": {"file_path": "a"}, "id": "e1"}]),
        text("sorry"),
        text("never"),
    ]
    model, messages = run(replies, 3, tools=(read_file, explode), middleware=[middleware])
    assert any(isinstance(m, ToolMessage) and m.status == "error" for m in messages)
    assert len(model.seen) == 2
    assert messages[-1].text == "sorry"


def test_unknown_tool_and_several_invalid_calls_are_named_in_order():
    first = AIMessage(
        "",
        tool_calls=[
            {"name": "read_file", "args": {"path": "x"}, "id": "c1"},
            {"name": "nope", "args": {}, "id": "c2"},
            {"name": "read_file", "args": {"file_path": "ok.txt"}, "id": "c3"},
        ],
    )
    model, messages = run([first, text("hmm"), text("final")], 1)
    assert len(model.seen) == 3
    assert model.seen[2][-1].content == reminder("`read_file`, `nope`")
    assert RUNS == ["ok.txt"]
    assert messages[-1].text == "final"


def test_each_failed_round_gets_its_own_retries():
    replies = [bad("b1"), text("t1"), bad("b2"), text("t2"), text("t3"), text("never")]
    model, messages = run(replies, 1)
    assert len(model.seen) == 5
    assert model.seen[2][-1].content == reminder("`read_file`")
    assert model.seen[4][-1].content == reminder("`read_file`")
    assert messages[-1].text == "t3"


def test_middleware_does_not_see_the_reminder_and_async_matches():
    seen_last = []

    @wrap_model_call
    def spy(request, handler):
        seen_last.append(request.messages[-1])
        return handler(request)

    model, messages = run([bad(), text("t1"), good(), text("done")], 1, middleware=[spy])
    assert len(model.seen) == 4
    assert seen_last[2].text == "t1"
    assert isinstance(seen_last[2], AIMessage)
    assert model.seen[2][-1].content == reminder("`read_file`")

    model, messages = run([bad(), text("t1"), good(), text("done")], 1, use_async=True)
    assert len(model.seen) == 4
    assert model.seen[2][-1].content == reminder("`read_file`")
    assert messages[-1].text == "done"


def test_negative_retries_rejected():
    agent = create_agent(Scripted(replies=[text("x")]), [read_file], invalid_tool_call_retries=1)
    assert agent is not None
    with pytest.raises(ValueError):
        create_agent(Scripted(replies=[text("x")]), [read_file], invalid_tool_call_retries=-1)
