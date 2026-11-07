"""Hidden tests for EarlyReturnMiddleware, written from the task's prompt."""

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field

from langchain.agents import create_agent
from langchain.agents.middleware import ToolErrorMiddleware
from tests.unit_tests.agents.model import FakeToolCallingModel

FLAG = "return_tool_output"


class RecordingModel(FakeToolCallingModel):
    bound_tools: list = Field(default_factory=list)
    seen: list = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        self.bound_tools.append([getattr(t, "name", None) for t in tools])
        return super().bind_tools(tools, **kwargs)

    def _generate(self, messages, *args, **kwargs):
        self.seen.append(list(messages))
        return super()._generate(messages, *args, **kwargs)


@tool
def read_file(path: str) -> str:
    """Read a file."""
    return f"contents of {path}"


@tool
def run_query(sql: str) -> str:
    """Run a query."""
    return f"rows for {sql}"


@tool
def explode(path: str) -> str:
    """Always fails."""
    msg = f"cannot read {path}"
    raise RuntimeError(msg)


@tool
def read_blocks(path: str) -> list:
    """Read a file as content blocks."""
    return [{"type": "text", "text": f"block of {path}"}]


def read(call_id="r1", path="a.txt"):
    return {"name": "read_file", "args": {"path": path}, "id": call_id}


def flag(call_id="f1", name=FLAG):
    return {"name": name, "args": {}, "id": call_id}


def build(turns, **middleware_kwargs):
    from langchain.agents.middleware import EarlyReturnMiddleware

    model = RecordingModel(tool_calls=turns)
    agent = create_agent(
        model,
        [read_file, run_query, explode, read_blocks],
        middleware=[EarlyReturnMiddleware(**middleware_kwargs)],
    )
    return agent, model


def go(agent):
    return agent.invoke({"messages": [HumanMessage("open it")]})["messages"]


def test_flag_with_a_tool_makes_the_output_the_answer_and_skips_the_model():
    agent, model = build([[read(), flag()], []])
    messages = go(agent)
    last = messages[-1]
    assert isinstance(last, AIMessage)
    assert last.content == "contents of a.txt"
    assert last.tool_calls == []
    assert last.response_metadata["finish_reason"] == "early_return"
    assert model.index == 1
    assert any(isinstance(m, ToolMessage) and m.tool_call_id == "f1" for m in messages)


def test_without_the_flag_the_loop_is_unchanged():
    agent, model = build([[read()], []])
    last = go(agent)[-1]
    assert model.index == 2
    assert last.response_metadata.get("finish_reason") != "early_return"


def test_flag_is_bound_tools_and_explained_on_the_first_call_only_by_default():
    agent, model = build([[read()], [read("r2"), flag()], []])
    go(agent)
    assert FLAG in model.bound_tools[0]
    assert FLAG not in model.bound_tools[1]
    assert {"read_file", "run_query"} <= set(model.bound_tools[1])
    first_system = [m for m in model.seen[0] if isinstance(m, SystemMessage)]
    assert first_system
    assert FLAG in first_system[0].text
    assert not [m for m in model.seen[1] if isinstance(m, SystemMessage)]


def test_existing_system_prompt_is_kept():
    from langchain.agents.middleware import EarlyReturnMiddleware

    model = RecordingModel(tool_calls=[[read()], []])
    agent = create_agent(
        model,
        [read_file],
        system_prompt="You are terse.",
        middleware=[EarlyReturnMiddleware()],
    )
    go(agent)
    first = next(m for m in model.seen[0] if isinstance(m, SystemMessage))
    assert "You are terse." in first.text
    assert FLAG in first.text
    later = next(m for m in model.seen[1] if isinstance(m, SystemMessage))
    assert later.text == "You are terse."


def test_a_late_flag_is_not_honoured():
    agent, model = build([[read()], [read("r2"), flag()], []])
    last = go(agent)[-1]
    assert model.index == 3
    assert last.response_metadata.get("finish_reason") != "early_return"


def test_max_model_calls_widens_and_none_removes_the_window():
    agent, model = build([[read()], [read("r2", "b.txt"), flag()], []], max_model_calls=2)
    assert go(agent)[-1].content == "contents of b.txt"
    assert model.index == 2
    assert FLAG in model.bound_tools[1]

    turns = [[read(f"r{i}", f"{i}.txt")] for i in range(4)] + [[read("z", "z.txt"), flag()], []]
    agent, model = build(turns, max_model_calls=None)
    assert go(agent)[-1].content == "contents of z.txt"
    assert model.index == 5


def test_constructor_validates_the_window():
    from langchain.agents.middleware import EarlyReturnMiddleware

    assert EarlyReturnMiddleware(max_model_calls=1) is not None
    with pytest.raises(ValueError):
        EarlyReturnMiddleware(max_model_calls=0)


def test_a_failed_tool_hands_back_to_the_model():
    from langchain.agents.middleware import EarlyReturnMiddleware

    model = RecordingModel(
        tool_calls=[
            [{"name": "explode", "args": {"path": "x"}, "id": "e1"}, read(), flag()],
            [],
        ]
    )
    agent = create_agent(
        model,
        [read_file, explode],
        middleware=[
            EarlyReturnMiddleware(),
            ToolErrorMiddleware(on_error=lambda exc, request: f"failed: {exc}"),
        ],
    )
    last = go(agent)[-1]
    assert model.index == 2
    assert last.response_metadata.get("finish_reason") != "early_return"
    errors = [m for m in model.seen[1] if isinstance(m, ToolMessage) and m.status == "error"]
    assert [m.tool_call_id for m in errors] == ["e1"]


def test_the_flag_alone_goes_back_to_the_model():
    agent, model = build([[flag()], []])
    last = go(agent)[-1]
    assert model.index == 2
    assert last.response_metadata.get("finish_reason") != "early_return"
    answered = [m for m in model.seen[1] if isinstance(m, ToolMessage) and m.tool_call_id == "f1"]
    assert answered[0].status == "success"


def test_several_tools_join_in_call_order_without_the_flag_message():
    turn = [
        {"name": "run_query", "args": {"sql": "q"}, "id": "q1"},
        flag(),
        read("r1", "a.txt"),
    ]
    agent, _ = build([turn, []])
    assert go(agent)[-1].content == "rows for q\n\ncontents of a.txt"


def test_formatter_gets_the_tool_messages_in_call_order():
    received = []

    def fmt(messages):
        received.append(messages)
        return " | ".join(m.tool_call_id for m in messages)

    turn = [read("r2", "b"), read("r1", "a"), flag()]
    agent, _ = build([turn, []], formatter=fmt)
    assert go(agent)[-1].content == "r2 | r1"
    assert all(isinstance(m, ToolMessage) for m in received[0])
    assert len(received[0]) == 2


def test_list_content_gives_its_text():
    turn = [{"name": "read_blocks", "args": {"path": "p"}, "id": "b1"}, flag()]
    agent, _ = build([turn, []])
    assert go(agent)[-1].content == "block of p"


def test_custom_tool_name_is_the_flag():
    agent, model = build([[read(), flag(name="just_show_it")], []], tool_name="just_show_it")
    assert go(agent)[-1].content == "contents of a.txt"
    assert "just_show_it" in model.bound_tools[0]
    assert FLAG not in model.bound_tools[0]
    assert model.index == 1


def test_a_new_turn_in_the_thread_counts_again():
    from langchain.agents.middleware import EarlyReturnMiddleware

    model = RecordingModel(tool_calls=[[read("r1"), flag("f1")], [read("r2", "b.txt"), flag("f2")], []])
    agent = create_agent(
        model,
        [read_file],
        middleware=[EarlyReturnMiddleware()],
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "t"}}
    first = agent.invoke({"messages": [HumanMessage("one")]}, config)["messages"][-1]
    assert first.content == "contents of a.txt"
    second = agent.invoke({"messages": [HumanMessage("two")]}, config)["messages"][-1]
    assert second.content == "contents of b.txt"
    assert model.index == 2
    assert FLAG in model.bound_tools[1]


async def test_async_run_returns_early():
    agent, model = build([[read(), flag()], []])
    result = await agent.ainvoke({"messages": [HumanMessage("open it")]})
    assert result["messages"][-1].content == "contents of a.txt"
    assert model.index == 1
