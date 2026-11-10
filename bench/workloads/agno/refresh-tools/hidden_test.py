"""Hidden tests: refresh_tools_per_step (re-resolve an agent's tools between model steps) and Model(tools_resolver=...)."""

import json
from typing import Any, AsyncIterator, Dict, Iterator, List, Set

from agno.agent import Agent
from agno.models.base import Model
from agno.models.message import Message
from agno.models.response import ModelResponse
from agno.run.base import RunContext
from agno.tools import tool
from agno.tools.function import Function


class _ScriptedModel(Model):
    """Each turn is a list of tool names to call (no arguments) or a final text. Records the tools offered."""

    def __init__(self, script: List[Any]):
        super().__init__(id="scripted", name="scripted", provider="test")
        self.script = list(script)
        self.i = 0
        self.offered: List[Set[str]] = []
        self.requests: List[List[Message]] = []

    def __deepcopy__(self, memo):
        return self

    def _next(self, kwargs) -> ModelResponse:
        self.offered.append({(t.get("function") or t).get("name") for t in (kwargs.get("tools") or [])})
        self.requests.append(list(kwargs.get("messages") or []))
        turn = self.script[min(self.i, len(self.script) - 1)]
        self.i += 1
        if isinstance(turn, str):
            return ModelResponse(role="assistant", content=turn)
        r = ModelResponse(role="assistant")
        r.tool_calls = [
            {"id": f"c{self.i}-{n}", "type": "function", "function": {"name": name, "arguments": json.dumps({})}}
            for n, name in enumerate(turn)
        ]
        return r

    def invoke(self, *a, **k):
        return self._next(k)

    async def ainvoke(self, *a, **k):
        return self._next(k)

    def invoke_stream(self, *a, **k) -> Iterator[ModelResponse]:
        yield self._next(k)

    async def ainvoke_stream(self, *a, **k) -> AsyncIterator[ModelResponse]:
        yield self._next(k)

    def _parse_provider_response(self, response: Any, **k) -> ModelResponse:
        return response

    def _parse_provider_response_delta(self, response: Any) -> ModelResponse:
        return response


def _unlock_setup():
    state: Dict[str, Any] = {"unlocked": False, "second_calls": 0}

    def unlock_tool() -> str:
        """Unlock more tools."""
        state["unlocked"] = True
        return "ok"

    def second_tool() -> str:
        """A tool that only exists after unlocking."""
        state["second_calls"] += 1
        return "now available"

    def tools_factory():
        return [unlock_tool, second_tool] if state["unlocked"] else [unlock_tool]

    return state, tools_factory


def _results(response) -> Dict[str, str]:
    return {t.tool_name: str(t.result) for t in response.tools or []}


def test_factory_is_re_resolved_after_each_tool_batch():
    state, factory = _unlock_setup()
    model = _ScriptedModel([["unlock_tool"], ["second_tool"], "done"])
    agent = Agent(model=model, tools=factory, cache_callables=False, refresh_tools_per_step=True, telemetry=False)
    response = agent.run("go")

    assert model.offered[0] == {"unlock_tool"}
    assert model.offered[1] == {"unlock_tool", "second_tool"}
    assert state["second_calls"] == 1
    assert _results(response)["second_tool"] == "now available"
    assert response.content == "done"


def test_default_keeps_the_run_start_snapshot():
    state, factory = _unlock_setup()
    model = _ScriptedModel([["unlock_tool"], ["second_tool"], "done"])
    agent = Agent(model=model, tools=factory, cache_callables=False, refresh_tools_per_step=False, telemetry=False)
    agent.run("go")
    assert model.offered[0] == {"unlock_tool"}
    assert model.offered[1] == {"unlock_tool"}
    assert state["second_calls"] == 0


def test_factory_sees_session_state_changed_by_a_tool():
    def activate(run_context: RunContext) -> str:
        """Activate the billing skill."""
        run_context.session_state["skill"] = "billing"
        return "activated"

    billed: List[str] = []

    def refund() -> str:
        """Issue a refund."""
        billed.append("refund")
        return "refunded"

    def factory(session_state):
        return [activate, refund] if session_state.get("skill") == "billing" else [activate]

    model = _ScriptedModel([["activate"], ["refund"], "all set"])
    agent = Agent(model=model, tools=factory, cache_callables=False, refresh_tools_per_step=True, telemetry=False)
    response = agent.run("refund me", session_state={})
    assert model.offered[0] == {"activate"}
    assert "refund" in model.offered[1]
    assert billed == ["refund"]
    assert response.content == "all set"


def test_tools_added_and_removed_during_the_run():
    calls: List[str] = []
    holder: Dict[str, Agent] = {}

    def extra() -> str:
        """Extra tool."""
        calls.append("extra")
        return "extra ran"

    def grow() -> str:
        """Add the extra tool."""
        holder["agent"].add_tool(extra)
        return "grown"

    def doomed() -> str:
        """A tool that gets removed."""
        calls.append("doomed")
        return "doomed ran"

    def shrink() -> str:
        """Remove the doomed tool."""
        holder["agent"].set_tools([grow, shrink, extra])
        return "shrunk"

    model = _ScriptedModel([["grow"], ["extra", "shrink"], ["doomed"], "end"])
    agent = Agent(model=model, tools=[grow, shrink, doomed], refresh_tools_per_step=True, telemetry=False)
    holder["agent"] = agent
    agent.run("go")

    assert "extra" not in model.offered[0]
    assert "extra" in model.offered[1]
    assert "doomed" in model.offered[1]
    assert "doomed" not in model.offered[2]
    assert calls == ["extra"]
    last_tool_messages = [m for m in model.requests[3] if m.role == "tool"]
    assert "does not exist or is not available" in str(last_tool_messages[-1].content)


async def test_async_and_streaming_runs_refresh_too():
    for mode in ("arun", "arun_stream", "run_stream"):
        state, factory = _unlock_setup()
        model = _ScriptedModel([["unlock_tool"], ["second_tool"], "done"])
        agent = Agent(model=model, tools=factory, cache_callables=False, refresh_tools_per_step=True, telemetry=False)
        if mode == "arun":
            await agent.arun("go")
        elif mode == "arun_stream":
            [e async for e in agent.arun("go", stream=True)]
        else:
            list(agent.run("go", stream=True))
        assert model.offered[1] == {"unlock_tool", "second_tool"}, mode
        assert state["second_calls"] == 1, mode


def test_model_response_calls_the_resolver_before_later_requests():
    seen: List[str] = []

    def alpha() -> str:
        """Alpha."""
        seen.append("alpha")
        return "a"

    def beta() -> str:
        """Beta."""
        seen.append("beta")
        return "b"

    resolver_calls: List[int] = []

    def resolver():
        resolver_calls.append(1)
        return [Function.from_callable(alpha), Function.from_callable(beta)] if len(resolver_calls) == 1 else None

    model = _ScriptedModel([["alpha"], ["beta"], "fin"])
    result = model.response(
        messages=[Message(role="user", content="hi")],
        tools=[Function.from_callable(alpha)],
        tools_resolver=resolver,
    )
    assert result.content == "fin"
    assert len(resolver_calls) == 2
    assert model.offered == [{"alpha"}, {"alpha", "beta"}, {"alpha", "beta"}]
    assert seen == ["alpha", "beta"]

    plain = _ScriptedModel([["alpha"], "fin"])
    plain.response(messages=[Message(role="user", content="hi")], tools=[Function.from_callable(alpha)])
    assert plain.offered == [{"alpha"}, {"alpha"}]


async def test_model_aresponse_accepts_an_async_resolver():
    def gamma() -> str:
        """Gamma."""
        return "g"

    def delta() -> str:
        """Delta."""
        return "d"

    async def resolver():
        return [Function.from_callable(gamma), Function.from_callable(delta)]

    model = _ScriptedModel([["gamma"], ["delta"], "fin"])
    result = await model.aresponse(
        messages=[Message(role="user", content="hi")],
        tools=[Function.from_callable(gamma)],
        tools_resolver=resolver,
    )
    assert result.content == "fin"
    assert model.offered[0] == {"gamma"}
    assert model.offered[1] == {"gamma", "delta"}

    stream_model = _ScriptedModel([["gamma"], "fin"])
    events = [
        e
        async for e in stream_model.aresponse_stream(
            messages=[Message(role="user", content="hi")],
            tools=[Function.from_callable(gamma)],
            tools_resolver=resolver,
        )
    ]
    assert events
    assert stream_model.offered == [{"gamma"}, {"gamma", "delta"}]


def _hitl_setup():
    state, factory = _unlock_setup()

    @tool(requires_confirmation=True)
    def approve() -> str:
        """Needs a human."""
        return "approved"

    def hitl_factory():
        return [approve] + factory()

    return state, hitl_factory


def test_continue_run_refreshes_too():
    state, factory = _hitl_setup()
    model = _ScriptedModel([["approve"], ["unlock_tool"], ["second_tool"], "done"])
    agent = Agent(model=model, tools=factory, cache_callables=False, refresh_tools_per_step=True, telemetry=False)
    paused = agent.run("go")
    assert paused.is_paused
    for requirement in paused.active_requirements:
        requirement.confirm()
    out = agent.continue_run(run_response=paused)
    assert "second_tool" not in model.offered[1]
    assert "second_tool" in model.offered[2]
    assert state["second_calls"] == 1
    assert out.content is not None and "done" in out.content


async def test_acontinue_run_refreshes_too():
    state, factory = _hitl_setup()
    model = _ScriptedModel([["approve"], ["unlock_tool"], ["second_tool"], "done"])
    agent = Agent(model=model, tools=factory, cache_callables=False, refresh_tools_per_step=True, telemetry=False)
    paused = await agent.arun("go")
    for requirement in paused.active_requirements:
        requirement.confirm()
    await agent.acontinue_run(run_response=paused)
    assert "second_tool" in model.offered[2]
    assert state["second_calls"] == 1
