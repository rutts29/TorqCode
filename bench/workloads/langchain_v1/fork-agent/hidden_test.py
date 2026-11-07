"""Hidden tests for fork_agent, written from the task's prompt."""

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, MessagesState, StateGraph
from pydantic import Field
from typing_extensions import NotRequired

from langchain.agents import AgentState, create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware
from langchain.tools import ToolRuntime
from tests.unit_tests.agents.model import FakeToolCallingModel

FORK_NOTE = "This call forked the agent; its result is not available here."


class RecordingModel(FakeToolCallingModel):
    seen: list = Field(default_factory=list)

    def _generate(self, messages, *args, **kwargs):
        self.seen.append(list(messages))
        return super()._generate(messages, *args, **kwargs)


class TopicState(AgentState):
    topic: NotRequired[str]


@tool
def search(query: str) -> str:
    """Search for something."""
    return f"results for {query}"


def parent_messages():
    return [
        HumanMessage("question"),
        AIMessage("", tool_calls=[{"name": "search", "args": {"query": "x"}, "id": "open"}]),
    ]


def system_text(messages):
    return next((m.text for m in messages if isinstance(m, SystemMessage)), None)


def test_child_uses_the_parents_arguments_and_returns_its_state():
    from langchain.agents import fork_agent

    model = RecordingModel(tool_calls=[[{"name": "search", "args": {"query": "q"}, "id": "s1"}], []])
    parent = create_agent(model, [search], system_prompt="Parent prompt.")
    result = fork_agent(parent, parent_messages=[HumanMessage("hi")])

    assert system_text(model.seen[0]) == "Parent prompt."
    assert any(isinstance(m, ToolMessage) and m.content == "results for q" for m in result["messages"])
    assert isinstance(result["messages"][-1], AIMessage)
    assert model.index == 2


def test_overrides_replace_only_what_they_name():
    from langchain.agents import fork_agent

    parent_model = RecordingModel(tool_calls=[[]])
    child_model = RecordingModel(tool_calls=[[]])
    parent = create_agent(parent_model, [search], system_prompt="Parent prompt.")

    fork_agent(parent, parent_messages=[HumanMessage("hi")], system_prompt="Child prompt.")
    assert system_text(parent_model.seen[-1]) == "Child prompt."

    fork_agent(parent, parent_messages=[HumanMessage("hi")], model=child_model)
    assert len(child_model.seen) == 1
    assert system_text(child_model.seen[0]) == "Parent prompt."


def test_unknown_override_and_a_checkpointer_are_refused_before_any_model_call():
    from langchain.agents import fork_agent

    model = RecordingModel(tool_calls=[[]])
    parent = create_agent(model, [search])
    with pytest.raises(TypeError):
        fork_agent(parent, parent_messages=[HumanMessage("hi")], temperature=1)
    with pytest.raises(TypeError):
        fork_agent(parent, parent_messages=[HumanMessage("hi")], checkpointer=InMemorySaver())
    assert model.seen == []


def test_a_graph_not_made_by_create_agent_is_refused():
    from langchain.agents import fork_agent

    builder = StateGraph(MessagesState)
    builder.add_node("noop", lambda state: {})
    builder.add_edge(START, "noop")
    with pytest.raises(ValueError):
        fork_agent(builder.compile(), parent_messages=[HumanMessage("hi")])


def test_with_config_keeps_working_and_is_not_carried_over():
    from langchain.agents import fork_agent

    model = RecordingModel(tool_calls=[[]])
    configured = create_agent(model, [search], system_prompt="P.").with_config(
        {"tags": ["parent-only"], "metadata": {"who": "parent"}}
    )
    configured.with_config({"tags": ["again"]})
    assert configured.invoke({"messages": [HumanMessage("direct")]})["messages"]
    fork_agent(configured, parent_messages=[HumanMessage("hi")])
    assert system_text(model.seen[-1]) == "P."


def test_unanswered_tool_calls_get_the_stated_message_and_are_not_run():
    from langchain.agents import fork_agent

    ran = []

    @tool
    def side_effect(query: str) -> str:
        """Record a call."""
        ran.append(query)
        return "ran"

    answered = [
        HumanMessage("question"),
        AIMessage(
            "",
            tool_calls=[
                {"name": "side_effect", "args": {"query": "a"}, "id": "done"},
                {"name": "side_effect", "args": {"query": "b"}, "id": "open"},
            ],
        ),
        ToolMessage("already answered", tool_call_id="done"),
    ]
    model = RecordingModel(tool_calls=[[]])
    parent = create_agent(model, [side_effect])
    fork_agent(parent, parent_messages=answered)

    assert ran == []
    first_request = model.seen[0]
    position = next(i for i, m in enumerate(first_request) if isinstance(m, AIMessage))
    synthetic = [
        m for m in first_request if isinstance(m, ToolMessage) and m.tool_call_id == "open"
    ]
    assert len(synthetic) == 1
    assert synthetic[0].content == FORK_NOTE
    assert synthetic[0].status == "success"
    ids_after_ai = [m.tool_call_id for m in first_request[position + 1 :] if isinstance(m, ToolMessage)]
    assert sorted(ids_after_ai) == ["done", "open"]
    assert sum(isinstance(m, ToolMessage) and m.tool_call_id == "done" for m in first_request) == 1


def test_synthetic_message_sits_directly_after_its_ai_message_mid_history():
    from langchain.agents import fork_agent

    history = [*parent_messages(), HumanMessage("later")]
    model = RecordingModel(tool_calls=[[]])
    fork_agent(create_agent(model, [search]), parent_messages=history)
    kinds = [type(m).__name__ for m in model.seen[0]]
    assert kinds == ["HumanMessage", "AIMessage", "ToolMessage", "HumanMessage"]


def test_inputs_are_not_changed_by_the_child():
    from langchain.agents import fork_agent

    history = parent_messages()
    before = list(history)
    result = fork_agent(create_agent(RecordingModel(tool_calls=[[]]), [search]), parent_messages=history)
    assert history == before
    assert len(history) == 2
    assert len(result["messages"]) > len(history)


def test_parent_state_carries_custom_fields_but_not_private_counters():
    from langchain.agents import fork_agent

    seen_topics = []

    @tool
    def read_topic(runtime: ToolRuntime) -> str:
        """Read the topic."""
        seen_topics.append(runtime.state.get("topic"))
        return "ok"

    model = RecordingModel(tool_calls=[[{"name": "read_topic", "args": {}, "id": "t1"}], []])
    parent = create_agent(
        model,
        [read_topic],
        state_schema=TopicState,
        middleware=[ModelCallLimitMiddleware(thread_limit=2)],
    )
    state = {
        "topic": "tides",
        "messages": [HumanMessage("ignored")],
        "thread_model_call_count": 99,
        "not_in_any_schema": 1,
    }
    result = fork_agent(parent, parent_messages=[HumanMessage("kept")], parent_state=state)

    assert seen_topics == ["tides"]
    assert model.seen[0][0].text == "kept"
    assert all(m.text != "ignored" for m in result["messages"])
    # The thread limit of 2 starts from zero: two real model calls happened.
    assert model.index == 2


def test_context_is_passed_to_the_child():
    from dataclasses import dataclass

    from langchain.agents import fork_agent

    @dataclass
    class Ctx:
        user: str

    seen = []

    @tool
    def who(runtime: ToolRuntime[Ctx]) -> str:
        """Say who the context is for."""
        seen.append(runtime.context)
        return "ok"

    model = RecordingModel(tool_calls=[[{"name": "who", "args": {}, "id": "w1"}], []])
    parent = create_agent(model, [who], context_schema=Ctx)
    fork_agent(parent, parent_messages=[HumanMessage("hi")], context=Ctx("ann"))
    assert seen == [Ctx("ann")]


def test_fork_from_a_real_tool_call_with_a_checkpointed_parent_stays_out_of_its_thread():
    from langchain.agents import fork_agent

    holder = {}
    child_model = RecordingModel(tool_calls=[[]])

    @tool
    def explore(idea: str, runtime: ToolRuntime) -> str:
        """Explore an idea in a copy of this agent."""
        result = fork_agent(
            holder["agent"],
            parent_messages=list(runtime.state["messages"]),
            model=child_model,
            tools=[search],
            system_prompt="Explore " + idea,
        )
        return "child said: " + result["messages"][-1].text

    parent_model = RecordingModel(
        tool_calls=[[{"name": "explore", "args": {"idea": "tides"}, "id": "x1"}], []]
    )
    holder["agent"] = create_agent(parent_model, [explore], checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "t"}}
    result = holder["agent"].invoke({"messages": [HumanMessage("go")]}, config)

    assert system_text(child_model.seen[0]) == "Explore tides"
    answered = [m for m in child_model.seen[0] if isinstance(m, ToolMessage)]
    assert [m.tool_call_id for m in answered] == ["x1"]
    assert answered[0].content == FORK_NOTE

    tool_message = next(m for m in result["messages"] if isinstance(m, ToolMessage))
    assert tool_message.content.startswith("child said: ")
    assert parent_model.index == 2
    # Human, the AI turn with the tool call, its result, the final AI message: nothing from the child.
    stored = holder["agent"].get_state(config).values["messages"]
    assert [type(m).__name__ for m in stored] == [
        "HumanMessage",
        "AIMessage",
        "ToolMessage",
        "AIMessage",
    ]


def test_depth_is_limited_and_siblings_do_not_count_against_each_other():
    from langchain.agents import fork_agent
    from langchain.agents.fork import ForkDepthExceededError

    holder = {}
    depths = []

    @tool
    def recurse(runtime: ToolRuntime) -> str:
        """Fork again."""
        depths.append(len(depths))
        fork_agent(
            holder["agent"],
            parent_messages=[HumanMessage("deeper")],
            max_depth=2,
        )
        return "ok"

    model = RecordingModel(tool_calls=[[{"name": "recurse", "args": {}, "id": "r"}]])
    holder["agent"] = create_agent(model, [recurse])
    with pytest.raises(ForkDepthExceededError):
        fork_agent(holder["agent"], parent_messages=[HumanMessage("start")], max_depth=2)
    # Depth 1 and depth 2 ran; their forks were to depths 2 and 3, and 3 was refused.
    assert len(depths) == 2

    plain = create_agent(RecordingModel(tool_calls=[[]]), [search])
    for _ in range(5):
        assert fork_agent(plain, parent_messages=[HumanMessage("sibling")], max_depth=1)["messages"]


async def test_afork_agent_runs_the_child_asynchronously():
    from langchain.agents import afork_agent

    model = RecordingModel(tool_calls=[[{"name": "search", "args": {"query": "q"}, "id": "s1"}], []])
    parent = create_agent(model, [search], system_prompt="Async parent.")
    result = await afork_agent(parent, parent_messages=parent_messages())
    assert system_text(model.seen[0]) == "Async parent."
    assert any(isinstance(m, ToolMessage) and m.content == FORK_NOTE for m in model.seen[0])
    assert any(isinstance(m, ToolMessage) and m.content == "results for q" for m in result["messages"])
