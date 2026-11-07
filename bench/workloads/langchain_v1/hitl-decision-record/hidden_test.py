"""Hidden tests for recording the HITL decision on the tool result, written from the task's prompt."""

import sys

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from langchain.agents import create_agent
from langchain.agents.middleware import ToolErrorMiddleware
from langchain.agents.middleware.human_in_the_loop import HumanInTheLoopMiddleware
from langchain.tools import ToolRuntime
from tests.unit_tests.agents.model import FakeToolCallingModel

CONFIG = {"configurable": {"thread_id": "t"}}


@tool
def write_file(path: str) -> str:
    """Write a file."""
    return f"wrote {path}"


@tool
def read_file(path: str) -> str:
    """Read a file."""
    return f"read {path}"


@tool
def explode(path: str) -> str:
    """Always fails."""
    msg = f"cannot touch {path}"
    raise RuntimeError(msg)


@tool
def write_via_command(path: str, runtime: ToolRuntime) -> Command:
    """Write a file and report through a command."""
    return Command(
        update={
            "messages": [
                ToolMessage(
                    f"wrote {path}",
                    tool_call_id=runtime.tool_call_id,
                    response_metadata={"bytes": 3},
                )
            ]
        }
    )


def call(name="write_file", call_id="c1", **args):
    return {"name": name, "args": args or {"path": "/a"}, "id": call_id}


def build(turns, *, interrupt_on=None, mode="batched", extra=(), notice="default"):
    kwargs = {} if notice == "default" else {"edit_notice": notice}
    return create_agent(
        FakeToolCallingModel(tool_calls=[*turns, []]),
        [write_file, read_file, explode],
        middleware=[
            HumanInTheLoopMiddleware(
                interrupt_on=interrupt_on or {"write_file": True},
                interrupt_mode=mode,
                **kwargs,
            ),
            *extra,
        ],
        checkpointer=InMemorySaver(),
    )


def resume_with(agent, decision, mode):
    if mode == "batched":
        return agent.invoke(Command(resume={"decisions": [decision]}), CONFIG)
    return agent.invoke(Command(resume=decision), CONFIG)


def message_for(result, call_id="c1"):
    return next(
        m for m in result["messages"] if isinstance(m, ToolMessage) and m.tool_call_id == call_id
    )


EDIT = {
    "type": "edit",
    "edited_action": {"name": "write_file", "args": {"path": "/edited"}},
}


def run_one_decision(mode, decision):
    agent = build([[call()]], mode=mode)
    agent.invoke({"messages": [HumanMessage("go")]}, CONFIG)
    return message_for(resume_with(agent, decision, mode))


def test_approve_is_recorded_in_both_modes():
    for mode in ("batched", "per_call"):
        message = run_one_decision(mode, {"type": "approve"})
        assert message.content == "wrote /a"
        assert message.response_metadata["hitl"] == {"decision": "approve"}


def test_edit_is_recorded_in_both_modes_and_the_call_still_runs_edited():
    for mode in ("batched", "per_call"):
        message = run_one_decision(mode, EDIT)
        assert "wrote /edited" in message.content
        assert message.response_metadata["hitl"] == {"decision": "edit"}


def test_edit_is_recorded_with_the_notice_turned_off():
    for mode in ("batched", "per_call"):
        agent = build([[call()]], mode=mode, notice=None)
        agent.invoke({"messages": [HumanMessage("go")]}, CONFIG)
        message = message_for(resume_with(agent, EDIT, mode))
        assert message.content == "wrote /edited"
        assert message.response_metadata["hitl"] == {"decision": "edit"}


def test_redirected_edit_is_recorded():
    agent = build([[call()]])
    agent.invoke({"messages": [HumanMessage("go")]}, CONFIG)
    decision = {
        "type": "edit",
        "edited_action": {"name": "read_file", "args": {"path": "/other"}},
    }
    message = message_for(resume_with(agent, decision, "batched"))
    assert "read /other" in message.content
    assert message.response_metadata["hitl"] == {"decision": "edit"}


def test_reject_is_recorded_in_both_modes_and_stays_an_error():
    for mode in ("batched", "per_call"):
        message = run_one_decision(mode, {"type": "reject", "message": "no"})
        assert message.status == "error"
        assert "no" in message.content
        assert message.response_metadata["hitl"] == {"decision": "reject"}


def test_respond_is_recorded_in_both_modes_and_stays_a_success():
    for mode in ("batched", "per_call"):
        message = run_one_decision(mode, {"type": "respond", "message": "it is done"})
        assert message.status == "success"
        assert message.content == "it is done"
        assert message.response_metadata["hitl"] == {"decision": "respond"}


def test_calls_not_reviewed_in_the_same_turn_are_not_marked():
    turn = [call(call_id="gated"), call("read_file", "free")]
    for mode in ("batched", "per_call"):
        agent = build([turn], mode=mode)
        agent.invoke({"messages": [HumanMessage("go")]}, CONFIG)
        result = resume_with(agent, {"type": "approve"}, mode)
        assert message_for(result, "gated").response_metadata["hitl"] == {"decision": "approve"}
        assert "hitl" not in message_for(result, "free").response_metadata


def test_decision_does_not_leak_to_a_later_call_of_the_same_tool():
    # First turn is reviewed; in the second the predicate lets the same tool through.
    interrupt_on = {
        "write_file": {
            "allowed_decisions": ["approve", "reject"],
            "when": lambda req: req.tool_call["args"]["path"] == "/gated",
        }
    }
    turns = [[call(call_id="first", path="/gated")], [call(call_id="second", path="/open")]]
    agent = build(turns, interrupt_on=interrupt_on)
    agent.invoke({"messages": [HumanMessage("go")]}, CONFIG)
    result = resume_with(agent, {"type": "approve"}, "batched")
    assert message_for(result, "first").response_metadata["hitl"] == {"decision": "approve"}
    second = message_for(result, "second")
    assert second.content == "wrote /open"
    assert "hitl" not in second.response_metadata


def test_tool_returning_a_command_is_marked_and_keeps_its_metadata():
    for mode in ("batched", "per_call"):
        agent = create_agent(
            FakeToolCallingModel(tool_calls=[[call("write_via_command")], []]),
            [write_via_command],
            middleware=[
                HumanInTheLoopMiddleware(
                    interrupt_on={"write_via_command": True}, interrupt_mode=mode
                )
            ],
            checkpointer=InMemorySaver(),
        )
        agent.invoke({"messages": [HumanMessage("go")]}, CONFIG)
        message = message_for(resume_with(agent, {"type": "approve"}, mode))
        assert message.response_metadata["hitl"] == {"decision": "approve"}
        assert message.response_metadata["bytes"] == 3


def test_failed_tool_turned_into_a_message_inside_the_chain_is_marked():
    agent = build(
        [[call("explode")]],
        interrupt_on={"explode": True},
        extra=[ToolErrorMiddleware(on_error=lambda exc, request: f"failed: {exc}")],
    )
    agent.invoke({"messages": [HumanMessage("go")]}, CONFIG)
    message = message_for(resume_with(agent, {"type": "approve"}, "batched"))
    assert message.status == "error"
    assert message.response_metadata["hitl"] == {"decision": "approve"}


async def test_async_runs_record_the_decision():
    if sys.version_info < (3, 11):
        pytest.skip("async interrupts need Python 3.11")
    for mode, resume in (
        ("batched", {"decisions": [{"type": "approve"}]}),
        ("per_call", {"type": "approve"}),
    ):
        agent = build([[call()]], mode=mode)
        await agent.ainvoke({"messages": [HumanMessage("go")]}, CONFIG)
        result = await agent.ainvoke(Command(resume=resume), CONFIG)
        assert message_for(result).response_metadata["hitl"] == {"decision": "approve"}
        assert isinstance(result["messages"][-1], AIMessage)
