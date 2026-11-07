"""Hidden tests for answering HITL requests by tool call ID, written from the task's prompt."""

import sys

import pytest
from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from langchain.agents import create_agent
from langchain.agents.middleware.human_in_the_loop import HumanInTheLoopMiddleware
from tests.unit_tests.agents.model import FakeToolCallingModel

CONFIG = {"configurable": {"thread_id": "t"}}


def make_agent(interrupt_on=None, calls=None):
    ran = []

    @tool
    def delete_file(path: str) -> str:
        """Delete a file."""
        ran.append(("delete_file", path))
        return f"deleted {path}"

    @tool
    def send_email(to: str) -> str:
        """Send an email."""
        ran.append(("send_email", to))
        return f"sent to {to}"

    @tool
    def read_file(path: str) -> str:
        """Read a file."""
        ran.append(("read_file", path))
        return f"read {path}"

    turn = calls or [
        {"name": "delete_file", "args": {"path": "/a"}, "id": "delete-1"},
        {"name": "send_email", "args": {"to": "a@b.c"}, "id": "send-1"},
    ]
    agent = create_agent(
        FakeToolCallingModel(tool_calls=[turn, []]),
        [delete_file, send_email, read_file],
        middleware=[
            HumanInTheLoopMiddleware(
                interrupt_on=interrupt_on or {"delete_file": True, "send_email": True}
            )
        ],
        checkpointer=InMemorySaver(),
    )
    return agent, ran


def start(agent):
    return agent.invoke({"messages": [HumanMessage("go")]}, CONFIG)


def tool_message(result, tool_call_id):
    return next(
        m
        for m in result["messages"]
        if isinstance(m, ToolMessage) and m.tool_call_id == tool_call_id
    )


def test_action_requests_name_their_tool_calls_in_order():
    agent, _ = make_agent()
    request = start(agent)["__interrupt__"][0].value
    assert [a["tool_call_id"] for a in request["action_requests"]] == ["delete-1", "send-1"]
    assert [r["tool_call_id"] for r in request["review_configs"]] == ["delete-1", "send-1"]
    assert [r["action_name"] for r in request["review_configs"]] == ["delete_file", "send_email"]
    assert [a["name"] for a in request["action_requests"]] == ["delete_file", "send_email"]
    assert request["action_requests"][0]["args"] == {"path": "/a"}
    assert "description" in request["action_requests"][0]


def test_reordered_decisions_apply_to_the_calls_they_name():
    agent, ran = make_agent()
    start(agent)
    result = agent.invoke(
        Command(
            resume={
                "decisions": [
                    {"type": "reject", "message": "Do not send", "tool_call_id": "send-1"},
                    {"type": "approve", "tool_call_id": "delete-1"},
                ]
            }
        ),
        CONFIG,
    )
    assert ran == [("delete_file", "/a")]
    rejected = tool_message(result, "send-1")
    assert rejected.status == "error"
    assert "Do not send" in rejected.content
    assert tool_message(result, "delete-1").content == "deleted /a"


def test_edit_and_respond_by_id_land_on_the_right_call():
    agent, ran = make_agent()
    start(agent)
    result = agent.invoke(
        Command(
            resume={
                "decisions": [
                    {
                        "type": "edit",
                        "edited_action": {"name": "send_email", "args": {"to": "x@y.z"}},
                        "tool_call_id": "send-1",
                    },
                    {"type": "respond", "message": "already gone", "tool_call_id": "delete-1"},
                ]
            }
        ),
        CONFIG,
    )
    assert ran == [("send_email", "x@y.z")]
    answered = tool_message(result, "delete-1")
    assert answered.content == "already gone"
    assert answered.status == "success"


def test_positional_answers_still_work_alongside_the_new_request_field():
    agent, ran = make_agent()
    request = start(agent)["__interrupt__"][0].value
    assert request["action_requests"][1]["tool_call_id"] == "send-1"
    result = agent.invoke(
        Command(resume={"decisions": [{"type": "approve"}, {"type": "reject", "message": "no"}]}),
        CONFIG,
    )
    assert ran == [("delete_file", "/a")]
    assert tool_message(result, "send-1").status == "error"


def test_mixed_decisions_are_refused_and_nothing_runs():
    agent, ran = make_agent()
    start(agent)
    with pytest.raises(ValueError):
        agent.invoke(
            Command(
                resume={"decisions": [{"type": "approve", "tool_call_id": "send-1"}, {"type": "approve"}]}
            ),
            CONFIG,
        )
    assert ran == []


def test_duplicate_id_is_refused_and_named():
    agent, ran = make_agent()
    start(agent)
    with pytest.raises(ValueError, match="send-1|delete-1"):
        agent.invoke(
            Command(
                resume={
                    "decisions": [
                        {"type": "approve", "tool_call_id": "send-1"},
                        {"type": "reject", "tool_call_id": "send-1"},
                    ]
                }
            ),
            CONFIG,
        )
    assert ran == []


def test_unknown_id_is_refused_and_named():
    agent, ran = make_agent()
    start(agent)
    with pytest.raises(ValueError, match="nope-9|send-1"):
        agent.invoke(
            Command(
                resume={
                    "decisions": [
                        {"type": "approve", "tool_call_id": "delete-1"},
                        {"type": "approve", "tool_call_id": "nope-9"},
                    ]
                }
            ),
            CONFIG,
        )
    assert ran == []


def test_an_auto_approved_call_cannot_be_answered_and_is_left_to_run():
    three = [
        {"name": "read_file", "args": {"path": "/r"}, "id": "read-1"},
        {"name": "delete_file", "args": {"path": "/a"}, "id": "delete-1"},
        {"name": "send_email", "args": {"to": "a@b.c"}, "id": "send-1"},
    ]
    agent, ran = make_agent(calls=three)
    request = start(agent)["__interrupt__"][0].value
    assert [a["tool_call_id"] for a in request["action_requests"]] == ["delete-1", "send-1"]
    with pytest.raises(ValueError, match="read-1|delete-1"):
        agent.invoke(
            Command(
                resume={
                    "decisions": [
                        {"type": "approve", "tool_call_id": "read-1"},
                        {"type": "approve", "tool_call_id": "send-1"},
                    ]
                }
            ),
            CONFIG,
        )
    assert ran == []

    agent, ran = make_agent(calls=three)
    start(agent)
    result = agent.invoke(
        Command(
            resume={
                "decisions": [
                    {"type": "reject", "tool_call_id": "send-1"},
                    {"type": "approve", "tool_call_id": "delete-1"},
                ]
            }
        ),
        CONFIG,
    )
    assert sorted(ran) == [("delete_file", "/a"), ("read_file", "/r")]
    assert tool_message(result, "send-1").status == "error"
    ai = next(m for m in result["messages"] if getattr(m, "tool_calls", None))
    assert [c["id"] for c in ai.tool_calls] == ["read-1", "delete-1", "send-1"]


def test_a_call_that_falls_out_of_review_on_resume_cannot_be_answered():
    gated = {"read_file", "delete_file"}
    interrupt_on = {
        name: {
            "allowed_decisions": ["approve", "reject"],
            "when": lambda req: req.tool_call["name"] in gated,
        }
        for name in ("read_file", "delete_file", "send_email")
    }
    three = [
        {"name": "read_file", "args": {"path": "/r"}, "id": "read-1"},
        {"name": "delete_file", "args": {"path": "/a"}, "id": "delete-1"},
        {"name": "send_email", "args": {"to": "a@b.c"}, "id": "send-1"},
    ]
    agent, ran = make_agent(interrupt_on=interrupt_on, calls=three)
    request = start(agent)["__interrupt__"][0].value
    assert [a["tool_call_id"] for a in request["action_requests"]] == ["read-1", "delete-1"]

    # The count still matches, so only the ID shows the answer is about another call.
    gated.clear()
    gated.update({"delete_file", "send_email"})
    with pytest.raises(ValueError, match="read-1|send-1"):
        agent.invoke(
            Command(
                resume={
                    "decisions": [
                        {"type": "approve", "tool_call_id": "read-1"},
                        {"type": "reject", "tool_call_id": "delete-1"},
                    ]
                }
            ),
            CONFIG,
        )
    assert ran == []


def test_calls_the_ids_cannot_tell_apart_are_refused_by_id_but_not_by_position():
    twins = [
        {"name": "delete_file", "args": {"path": "/a"}, "id": "same"},
        {"name": "delete_file", "args": {"path": "/b"}, "id": "same"},
    ]
    agent, ran = make_agent(calls=twins)
    start(agent)
    with pytest.raises(ValueError, match="same"):
        agent.invoke(
            Command(
                resume={
                    "decisions": [
                        {"type": "approve", "tool_call_id": "same"},
                        {"type": "reject", "tool_call_id": "same"},
                    ]
                }
            ),
            CONFIG,
        )
    assert ran == []

    agent, ran = make_agent(calls=twins)
    request = start(agent)["__interrupt__"][0].value
    assert [a["tool_call_id"] for a in request["action_requests"]] == ["same", "same"]
    agent.invoke(
        Command(resume={"decisions": [{"type": "reject"}, {"type": "reject"}]}), CONFIG
    )
    assert ran == []


def test_allowed_decisions_are_those_of_the_matched_tool():
    interrupt_on = {
        "delete_file": {"allowed_decisions": ["approve", "reject"]},
        "send_email": True,
    }
    agent, ran = make_agent(interrupt_on=interrupt_on)
    start(agent)
    edit = {"name": "send_email", "args": {"to": "x@y.z"}}
    # The edit comes first but belongs to send_email, which allows it.
    agent.invoke(
        Command(
            resume={
                "decisions": [
                    {"type": "edit", "edited_action": edit, "tool_call_id": "send-1"},
                    {"type": "approve", "tool_call_id": "delete-1"},
                ]
            }
        ),
        CONFIG,
    )
    assert sorted(ran) == [("delete_file", "/a"), ("send_email", "x@y.z")]

    agent, ran = make_agent(interrupt_on=interrupt_on)
    start(agent)
    with pytest.raises(ValueError):
        agent.invoke(
            Command(
                resume={
                    "decisions": [
                        {"type": "approve", "tool_call_id": "send-1"},
                        {
                            "type": "edit",
                            "edited_action": {"name": "delete_file", "args": {"path": "/z"}},
                            "tool_call_id": "delete-1",
                        },
                    ]
                }
            ),
            CONFIG,
        )
    assert ran == []


async def test_async_resume_matches_by_id():
    if sys.version_info < (3, 11):
        pytest.skip("async interrupts need Python 3.11")
    agent, ran = make_agent()
    await agent.ainvoke({"messages": [HumanMessage("go")]}, CONFIG)
    result = await agent.ainvoke(
        Command(
            resume={
                "decisions": [
                    {"type": "reject", "message": "no", "tool_call_id": "send-1"},
                    {"type": "approve", "tool_call_id": "delete-1"},
                ]
            }
        ),
        CONFIG,
    )
    assert ran == [("delete_file", "/a")]
    assert tool_message(result, "send-1").status == "error"
