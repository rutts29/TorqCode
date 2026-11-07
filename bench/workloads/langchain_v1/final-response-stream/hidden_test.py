"""Hidden tests for run.final_response, written from the task's prompt."""

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langchain_core.messages.tool import tool_call_chunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.tools import tool
from pydantic import BaseModel, Field

from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware, PIIMiddleware
from langchain.agents.middleware.internal_call_transformer import (
    InternalCallTransformer,
    internal_call_metadata,
)
from langchain.agents.middleware.types import AgentMiddleware
from langchain.agents.structured_output import ToolStrategy
from tests.unit_tests.agents.model import FakeToolCallingModel


class StreamingModel(BaseChatModel):
    """Streams the scripted messages word by word, with tool calls after the text."""

    script: list = Field(default_factory=list)
    index: int = 0
    failures: int | None = None

    @property
    def _llm_type(self) -> str:
        return "streaming-fake"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        message = self.script[self.index]
        self.index += 1
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        message = self.script[self.index]
        self.index += 1
        words = str(message.content).split(" ") if message.content else []
        for position, word in enumerate(words):
            if self.failures is not None and position == self.failures:
                msg = "provider went away"
                raise RuntimeError(msg)
            text = word if position == len(words) - 1 else f"{word} "
            yield ChatGenerationChunk(message=AIMessageChunk(content=text))
        for position, call in enumerate(message.tool_calls):
            yield ChatGenerationChunk(
                message=AIMessageChunk(
                    content="",
                    tool_call_chunks=[
                        tool_call_chunk(
                            name=call["name"],
                            args='{"text": "x"}',
                            id=call["id"],
                            index=position,
                        )
                    ],
                )
            )
        yield ChatGenerationChunk(message=AIMessageChunk(content="", chunk_position="last"))


@tool
def echo(text: str) -> str:
    """Return the text."""
    return text


@tool(return_direct=True)
def final_echo(text: str) -> str:
    """Return the text and stop."""
    return text


def calling(text="Let me check", name="echo", call_id="c1"):
    return AIMessage(text, tool_calls=[{"name": name, "args": {"text": "x"}, "id": call_id}])


def start(agent):
    return agent.stream_events({"messages": [HumanMessage("hi")]}, version="v3")


def test_only_the_final_turn_is_yielded_with_its_chunk_boundaries():
    agent = create_agent(StreamingModel(script=[calling(), AIMessage("The tide is high")]), [echo])
    chunks = list(start(agent).final_response)
    assert chunks == ["The ", "tide ", "is ", "high"]
    assert all(isinstance(c, str) for c in chunks)


def test_several_tool_turns_are_all_dropped_and_the_run_completes():
    script = [calling("first", call_id="a"), calling("second", call_id="b"), AIMessage("done now")]
    model = StreamingModel(script=script)
    agent = create_agent(model, [echo])
    run = start(agent)
    assert "".join(run.final_response) == "done now"
    assert model.index == 3
    assert run.extensions["final_response"] is run.final_response


def test_model_without_streaming_gives_one_chunk():
    agent = create_agent(
        FakeToolCallingModel(tool_calls=[[{"name": "echo", "args": {"text": "x"}, "id": "1"}], []]),
        [echo],
    )
    chunks = list(start(agent).final_response)
    assert len(chunks) == 1
    assert chunks[0].endswith("x")


def test_structured_output_tool_turn_yields_nothing():
    class Answer(BaseModel):
        text: str

    script = [
        AIMessage(
            "writing the answer",
            tool_calls=[{"name": "Answer", "args": {"text": "x"}, "id": "s1"}],
        )
    ]
    agent = create_agent(StreamingModel(script=script), [echo], response_format=ToolStrategy(Answer))
    assert list(start(agent).final_response) == []


def test_return_direct_and_middleware_notices_yield_nothing():
    agent = create_agent(
        StreamingModel(script=[calling("on it", name="final_echo")]), [final_echo]
    )
    assert list(start(agent).final_response) == []

    agent = create_agent(
        StreamingModel(script=[calling("working"), calling("still working", call_id="c2")]),
        [echo],
        middleware=[ModelCallLimitMiddleware(run_limit=1)],
    )
    assert list(start(agent).final_response) == []


def test_nested_agent_text_is_not_included():
    inner = create_agent(StreamingModel(script=[AIMessage("inner answer")]), name="inner")

    @tool
    def ask_inner(text: str) -> str:
        """Ask the inner agent."""
        return inner.invoke({"messages": [HumanMessage(text)]})["messages"][-1].text

    outer = create_agent(
        StreamingModel(script=[calling("asking", name="ask_inner"), AIMessage("outer answer")]),
        [ask_inner],
        name="outer",
    )
    assert "".join(start(outer).final_response) == "outer answer"


def test_internal_model_calls_are_not_included():
    side_model = StreamingModel(script=[AIMessage("internal thoughts")])

    class SideCall(AgentMiddleware):
        transformers = (InternalCallTransformer,)

        def wrap_model_call(self, request, handler):
            side_model.invoke("look", config={"metadata": internal_call_metadata()})
            return handler(request)

    agent = create_agent(
        StreamingModel(script=[AIMessage("real answer")]), [echo], middleware=[SideCall()]
    )
    assert "".join(start(agent).final_response) == "real answer"
    assert side_model.index == 1


def test_failed_model_call_releases_nothing_and_raises_to_the_reader():
    agent = create_agent(
        StreamingModel(script=[AIMessage("one two three four")], failures=2), [echo]
    )
    got = []
    with pytest.raises(RuntimeError, match="provider went away"):
        for chunk in start(agent).final_response:
            got.append(chunk)
    assert got == []


def test_redacted_text_is_what_comes_out():
    agent = create_agent(
        StreamingModel(script=[AIMessage("Reach me at alice@example.com today please")]),
        [echo],
        middleware=[PIIMiddleware("email", apply_to_output=True)],
    )
    text = "".join(start(agent).final_response)
    assert "alice@example.com" not in text
    assert text == "Reach me at [REDACTED_EMAIL] today please"


def test_other_projections_still_work_alongside_it():
    agent = create_agent(StreamingModel(script=[calling("thinking"), AIMessage("answer")]), [echo])
    run = start(agent)
    # Subscribe before driving the run from the other projection, as with any stream channel.
    final = iter(run.final_response)
    seen_messages = ["".join(message.text) for message in run.messages]
    assert [t.strip() for t in seen_messages] == ["thinking", "answer"]
    assert "".join(final) == "answer"


def test_caller_transformers_still_run():
    from langgraph.stream import StreamChannel, StreamTransformer

    class Count(StreamTransformer):
        _native = True

        def __init__(self, scope=()):
            super().__init__(scope)
            self.log = StreamChannel()

        def init(self):
            return {"count_events": self.log}

        def process(self, event):
            return True

    agent = create_agent(StreamingModel(script=[AIMessage("fine")]), [echo], transformers=[Count])
    run = start(agent)
    assert "count_events" in run.extensions
    assert list(run.final_response) == ["fine"]


async def test_async_iteration_under_astream_events():
    agent = create_agent(StreamingModel(script=[calling(), AIMessage("async answer")]), [echo])
    run = await agent.astream_events({"messages": [HumanMessage("hi")]}, version="v3")
    chunks = [chunk async for chunk in run.final_response]
    assert chunks == ["async ", "answer"]
