"""Hidden tests for state scoping of tools by their ToolRuntime[C, S] annotation."""

import asyncio
from dataclasses import replace
from typing import Annotated, Any

from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.types import Command
from typing_extensions import NotRequired, TypedDict

from langchain.agents import create_agent
from langchain.agents.middleware import AgentState, wrap_tool_call
from langchain.tools import InjectedState, ToolRuntime
from tests.unit_tests.agents.model import FakeToolCallingModel

SEEN: list = []


class MyState(AgentState):
    notes: NotRequired[list[str]]
    secret: NotRequired[str]
    count: NotRequired[int]


class NotesState(TypedDict):
    notes: list[str]


class Base(TypedDict):
    notes: list[str]


class Extended(Base, total=False):
    count: int


@tool
def save_note(text: str, runtime: ToolRuntime[None, NotesState]) -> str:
    """Save a note."""
    SEEN.append(("save_note", dict(runtime.state), runtime.tool_call_id))
    return "saved"


@tool
def counted(text: str, runtime: ToolRuntime[None, Extended]) -> str:
    """Use notes and count."""
    SEEN.append(("counted", dict(runtime.state)))
    return "ok"


@tool
def plain(text: str, runtime: ToolRuntime) -> str:
    """Unscoped runtime."""
    SEEN.append(("plain", sorted(runtime.state)))
    return "ok"


@tool
def full_agent_state(text: str, runtime: ToolRuntime[None, AgentState]) -> str:
    """Annotated with AgentState itself."""
    SEEN.append(("full_agent_state", sorted(runtime.state)))
    return "ok"


@tool
def any_state(text: str, runtime: ToolRuntime[None, Any]) -> str:
    """State type that is not a TypedDict."""
    SEEN.append(("any_state", sorted(runtime.state)))
    return "ok"


@tool
def with_injected(
    text: str,
    runtime: ToolRuntime[None, NotesState],
    whole: Annotated[dict, InjectedState],
) -> str:
    """Scoped tool that also takes InjectedState."""
    SEEN.append(("with_injected", dict(runtime.state), dict(whole)))
    return "ok"


@tool
async def async_note(text: str, runtime: ToolRuntime[None, NotesState]) -> str:
    """Async scoped tool."""
    SEEN.append(("async_note", dict(runtime.state)))
    return "ok"


@tool
def writes_secret(text: str, runtime: ToolRuntime[None, NotesState]) -> Command:
    """Scoped tool that updates a key outside its scope."""
    SEEN.append(("writes_secret", dict(runtime.state)))
    return Command(
        update={
            "secret": "rotated",
            "messages": [ToolMessage("done", tool_call_id=runtime.tool_call_id)],
        }
    )


def call(name: str, call_id: str = "c1") -> dict:
    return {"name": name, "args": {"text": "x"}, "id": call_id}


def run(tools, calls, *, middleware=(), state=None, use_async=False):
    SEEN.clear()
    model = FakeToolCallingModel(tool_calls=[calls, []])
    agent = create_agent(model, tools, middleware=list(middleware), state_schema=MyState)
    payload = {"messages": [HumanMessage("go")], "notes": ["a"], "secret": "s3cr3t"}
    payload.update(state or {})
    if use_async:
        return asyncio.run(agent.ainvoke(payload))
    return agent.invoke(payload)


def test_scoped_tool_sees_only_declared_keys():
    run([save_note], [call("save_note", "n1")])
    name, state, tool_call_id = SEEN[0]
    assert state == {"notes": ["a"]}, "scoped state"
    assert tool_call_id == "n1"


def test_inherited_and_optional_keys_and_absent_keys():
    run([counted], [call("counted")])
    assert SEEN[0][1] == {"notes": ["a"]}, "scoped state"
    run([counted], [call("counted")], state={"count": 3})
    assert SEEN[0][1] == {"notes": ["a"], "count": 3}, "scoped state"


def test_unscoped_tools_keep_the_full_state():
    run(
        [plain, full_agent_state, any_state, save_note],
        [call("plain", "p"), call("full_agent_state", "f"), call("any_state", "a"), call("save_note", "s")],
    )
    by_name = {entry[0]: entry for entry in SEEN}
    for name in ("plain", "full_agent_state", "any_state"):
        keys = by_name[name][1]
        assert "messages" in keys
        assert "secret" in keys
        assert "notes" in keys
    assert by_name["save_note"][1] == {"notes": ["a"]}, "scoped state"


def test_middleware_sees_full_state_and_its_changes_are_scoped():
    seen_by_middleware = []

    @wrap_tool_call
    def inject(request, handler):
        seen_by_middleware.append((sorted(request.state), sorted(request.runtime.state)))
        new_state = {**request.runtime.state, "notes": ["from middleware"]}
        return handler(request.override(runtime=replace(request.runtime, state=new_state)))

    run([save_note], [call("save_note")], middleware=[inject])
    full_keys, runtime_keys = seen_by_middleware[0]
    assert "messages" in full_keys
    assert "secret" in full_keys
    assert "secret" in runtime_keys
    assert SEEN[0][1] == {"notes": ["from middleware"]}, "scoped state"


def test_injected_state_reads_the_scoped_state():
    run([with_injected], [call("with_injected")])
    _, runtime_state, whole = SEEN[0]
    assert runtime_state == {"notes": ["a"]}, "scoped state"
    assert whole == {"notes": ["a"]}, "scoped state"


def test_async_scoped_tool():
    run([async_note], [call("async_note")], use_async=True)
    assert SEEN[0][1] == {"notes": ["a"]}, "scoped state"


def test_command_from_scoped_tool_updates_state_outside_scope():
    result = run([writes_secret], [call("writes_secret")])
    assert SEEN[0][1] == {"notes": ["a"]}, "scoped state"
    assert result["secret"] == "rotated"
    assert result["notes"] == ["a"]
