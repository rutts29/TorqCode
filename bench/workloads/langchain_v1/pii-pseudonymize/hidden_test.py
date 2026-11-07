"""Hidden tests for the reversible pseudonymize strategy, written from the task's prompt."""

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field

from langchain.agents import create_agent
from langchain.agents.middleware import PIIMiddleware
from tests.unit_tests.agents.model import FakeToolCallingModel

ANN = "ann@school.org"
BOB = "bob@school.org"
CAROL = "carol@school.org"


class ScriptedModel(FakeToolCallingModel):
    """Replies with the scripted messages in turn, and records what it was sent."""

    replies: list = Field(default_factory=list)
    seen: list = Field(default_factory=list)

    def _generate(self, messages, *args, **kwargs):
        self.seen.append(list(messages))
        reply = self.replies[self.index] if self.index < len(self.replies) else AIMessage("done")
        self.index += 1
        return ChatResult(generations=[ChatGeneration(message=reply)])


def sent_text(model, call=0):
    """Everything the model was sent on one call, as a string."""
    parts = []
    for m in model.seen[call]:
        parts.append(str(m.content))
        parts.extend(str(c["args"]) for c in getattr(m, "tool_calls", []))
    return "\n".join(parts)


received = []


@tool
def send_email(to: str, note: str = "") -> str:
    """Send an email."""
    received.append(to)
    return f"sent to {to}"


@tool
def lookup_guardian(student: str) -> str:
    """Find a student's guardian."""
    return f"guardian of {student} is {CAROL}"


@tool
def post(payload: dict) -> str:
    """Post a nested payload."""
    received.append(payload)
    return "ok"


def build(replies, **pii):
    model = ScriptedModel(replies=replies)
    pii.setdefault("strategy", "pseudonymize")
    agent = create_agent(
        model, [send_email, lookup_guardian, post], middleware=[PIIMiddleware("email", **pii)]
    )
    return agent, model


def call_tool(name, call_id="c1", **args):
    return AIMessage("", tool_calls=[{"name": name, "args": args, "id": call_id}])


def test_model_sees_placeholders_and_state_keeps_the_original():
    agent, model = build([AIMessage("noted")])
    result = agent.invoke({"messages": [HumanMessage(f"Compare {ANN} with {BOB}")]})
    assert model.seen[0][0].content == "Compare <EMAIL_1> with <EMAIL_2>"
    assert result["messages"][0].content == f"Compare {ANN} with {BOB}"


def test_same_value_same_placeholder_in_order_of_first_appearance():
    agent, model = build([AIMessage("noted")])
    agent.invoke({"messages": [HumanMessage(f"{BOB}, {ANN}, {BOB} again")]})
    assert model.seen[0][0].content == "<EMAIL_1>, <EMAIL_2>, <EMAIL_1> again"


def test_reply_is_restored_before_it_enters_state():
    agent, _ = build([AIMessage("<EMAIL_2> attends more than <EMAIL_1>")])
    result = agent.invoke({"messages": [HumanMessage(f"Compare {ANN} with {BOB}")]})
    assert result["messages"][-1].content == f"{BOB} attends more than {ANN}"


def test_tool_gets_the_real_value_and_history_stays_hidden_from_the_model():
    received.clear()
    agent, model = build([call_tool("send_email", to="<EMAIL_1>"), AIMessage("sent")])
    result = agent.invoke({"messages": [HumanMessage(f"Mail {ANN}")]})

    assert received == [ANN]
    ai = next(m for m in result["messages"] if isinstance(m, AIMessage) and m.tool_calls)
    assert ai.tool_calls[0]["args"]["to"] == ANN

    # The tool echoed the address and apply_to_tool_results is off: it is known, so it is replaced.
    second = sent_text(model, 1)
    assert ANN not in second
    assert "sent to <EMAIL_1>" in second
    assert "'to': '<EMAIL_1>'" in second
    tool_message = next(m for m in result["messages"] if isinstance(m, ToolMessage))
    assert tool_message.content == f"sent to {ANN}"


def test_nested_tool_arguments_are_restored():
    received.clear()
    agent, _ = build(
        [
            call_tool("post", payload={"to": ["<EMAIL_1>", {"cc": "<EMAIL_2>"}], "n": 1}),
            AIMessage("ok"),
        ]
    )
    agent.invoke({"messages": [HumanMessage(f"{ANN} and {BOB}")]})
    assert received == [{"to": [ANN, {"cc": BOB}], "n": 1}]


def test_values_first_seen_in_tool_results_get_the_next_number_when_enabled():
    agent, model = build(
        [call_tool("lookup_guardian", student="<EMAIL_1>"), AIMessage("<EMAIL_2> is the guardian")],
        apply_to_tool_results=True,
    )
    result = agent.invoke({"messages": [HumanMessage(f"Who looks after {ANN}?")]})
    second = sent_text(model, 1)
    assert CAROL not in second
    assert "guardian of <EMAIL_1> is <EMAIL_2>" in second
    assert result["messages"][-1].content == f"{CAROL} is the guardian"
    tool_message = next(m for m in result["messages"] if isinstance(m, ToolMessage))
    assert CAROL in tool_message.content


def test_tool_results_are_not_scanned_for_new_values_unless_enabled():
    agent, model = build([call_tool("lookup_guardian", student="<EMAIL_1>"), AIMessage("done")])
    agent.invoke({"messages": [HumanMessage(f"Who looks after {ANN}?")]})
    second = sent_text(model, 1)
    assert CAROL in second
    assert ANN not in second


def test_input_scanning_can_be_turned_off():
    agent, model = build(
        [call_tool("lookup_guardian", student="x"), AIMessage("done")],
        apply_to_input=False,
        apply_to_tool_results=True,
    )
    agent.invoke({"messages": [HumanMessage(f"Who looks after {ANN}?")]})
    assert ANN in sent_text(model, 0)
    second = sent_text(model, 1)
    assert CAROL not in second
    assert "is <EMAIL_1>" in second


def test_placeholders_hold_across_the_turns_of_a_thread():
    model = ScriptedModel(replies=[AIMessage("<EMAIL_1> noted"), AIMessage("<EMAIL_2> noted")])
    agent = create_agent(
        model,
        [send_email],
        middleware=[PIIMiddleware("email", strategy="pseudonymize")],
        checkpointer=InMemorySaver(),
    )
    config = {"configurable": {"thread_id": "t"}}
    first = agent.invoke({"messages": [HumanMessage(f"First {ANN}")]}, config)
    assert first["messages"][-1].content == f"{ANN} noted"

    second = agent.invoke({"messages": [HumanMessage(f"Then {BOB} and {ANN}")]}, config)
    sent = [m.content for m in model.seen[1]]
    assert sent == ["First <EMAIL_1>", "<EMAIL_1> noted", "Then <EMAIL_2> and <EMAIL_1>"]
    assert second["messages"][-1].content == f"{BOB} noted"
    stored = agent.get_state(config).values["messages"]
    assert all("<EMAIL_" not in str(m.content) for m in stored)


def test_unassigned_placeholder_stays_as_it_is():
    agent, _ = build([AIMessage("<EMAIL_1> and <EMAIL_99>")])
    result = agent.invoke({"messages": [HumanMessage(f"About {ANN}")]})
    assert result["messages"][-1].content == f"{ANN} and <EMAIL_99>"


def test_custom_and_multiword_types_and_two_instances_together():
    model = ScriptedModel(replies=[AIMessage("<API_KEY_1> from <IP_ADDRESS_1> by <EMAIL_1>")])
    agent = create_agent(
        model,
        [send_email],
        middleware=[
            PIIMiddleware("email", strategy="pseudonymize"),
            PIIMiddleware("api_key", detector=r"sk-[a-z0-9]{8}", strategy="pseudonymize"),
            PIIMiddleware("ip_address", detector=r"\d+\.\d+\.\d+\.\d+", strategy="pseudonymize"),
        ],
    )
    text = f"{ANN} used sk-abcd1234 from 10.0.0.7"
    result = agent.invoke({"messages": [HumanMessage(text)]})
    assert model.seen[0][0].content == "<EMAIL_1> used <API_KEY_1> from <IP_ADDRESS_1>"
    assert result["messages"][-1].content == f"sk-abcd1234 from 10.0.0.7 by {ANN}"


def test_block_list_content_is_handled_and_other_blocks_left_alone():
    image = {"type": "image", "url": "https://img.test/a.png"}
    agent, model = build(
        [AIMessage([{"type": "text", "text": "about <EMAIL_1>"}])],
    )
    human = HumanMessage([{"type": "text", "text": f"Who is {ANN}?"}, image])
    result = agent.invoke({"messages": [human]})
    sent = model.seen[0][0].content
    assert sent[0]["text"] == "Who is <EMAIL_1>?"
    assert sent[1] == image
    assert result["messages"][0].content[0]["text"] == f"Who is {ANN}?"
    assert result["messages"][-1].content[0]["text"] == f"about {ANN}"


def test_apply_to_output_is_refused_and_one_instance_serves_two_threads():
    PIIMiddleware("email", strategy="redact", apply_to_output=True)
    with pytest.raises(ValueError):
        PIIMiddleware("email", strategy="pseudonymize", apply_to_output=True)

    model = ScriptedModel(replies=[AIMessage("a"), AIMessage("b")])
    agent = create_agent(
        model,
        [send_email],
        middleware=[PIIMiddleware("email", strategy="pseudonymize")],
        checkpointer=InMemorySaver(),
    )
    agent.invoke({"messages": [HumanMessage(ANN)]}, {"configurable": {"thread_id": "1"}})
    agent.invoke({"messages": [HumanMessage(BOB)]}, {"configurable": {"thread_id": "2"}})
    assert model.seen[0][0].content == "<EMAIL_1>"
    assert model.seen[1][0].content == "<EMAIL_1>"


def test_apply_strategy_refuses_the_strategy():
    from langchain.agents.middleware._redaction import apply_strategy, detect_email

    PIIMiddleware("email", strategy="pseudonymize")
    with pytest.raises(ValueError):
        apply_strategy(ANN, detect_email(ANN), "pseudonymize")
    agent, model = build([AIMessage("x")])
    agent.invoke({"messages": [HumanMessage(ANN)]})
    assert model.seen[0][0].content == "<EMAIL_1>"


async def test_async_run_behaves_the_same():
    received.clear()
    agent, model = build([call_tool("send_email", to="<EMAIL_1>"), AIMessage("<EMAIL_1> done")])
    result = await agent.ainvoke({"messages": [HumanMessage(f"Mail {ANN}")]})
    assert model.seen[0][0].content == "Mail <EMAIL_1>"
    assert received == [ANN]
    assert result["messages"][-1].content == f"{ANN} done"
