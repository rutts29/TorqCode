"""Hidden tests: steering a live agent run (Agent.steer / asteer, RunSteeredEvent, agno.run.steering)."""

import json
from typing import Any, AsyncIterator, Callable, Iterator, List, Optional, Tuple

from agno.agent import Agent
from agno.models.base import Model
from agno.models.response import ModelResponse
from agno.run.base import RunContext
from agno.tools import tool


class _ScriptedModel(Model):
    """Turns: list of (tool_name, args), a final text, or a callable(kwargs) run before answering with a text."""

    def __init__(self, script: List[Any]):
        super().__init__(id="scripted", name="scripted", provider="test")
        self.script = list(script)
        self.calls = 0
        self.requests: List[List[Tuple[str, str, Optional[str]]]] = []

    def __deepcopy__(self, memo):
        return self

    def _next(self, kwargs) -> ModelResponse:
        self.requests.append(
            [
                (m.role, m.get_content_string() if m.content is not None else "", m.id)
                for m in kwargs.get("messages") or []
            ]
        )
        turn = self.script[min(self.calls, len(self.script) - 1)]
        self.calls += 1
        if isinstance(turn, tuple) and callable(turn[0]):
            hook, text = turn
            hook(kwargs)
            return ModelResponse(role="assistant", content=text)
        if isinstance(turn, str):
            return ModelResponse(role="assistant", content=turn)
        r = ModelResponse(role="assistant")
        r.tool_calls = [
            {
                "id": f"call-{self.calls}-{n}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
            for n, (name, args) in enumerate(turn)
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


def _steering_tool(results: List[bool], messages: List[str]) -> Callable:
    def search(city: str, run_context: RunContext) -> str:
        """Search the weather for a city."""
        for text in messages:
            results.append(Agent.steer(run_context.run_id, text))
        return f"Weather in {city}: mild"

    return search


def test_input_from_a_tool_is_delivered_before_the_next_request():
    assert Agent.steer("no-such-run-yet", "hello") is False
    accepted: List[bool] = []
    model = _ScriptedModel([[("search", {"city": "Paris"})], "Paris and London are both mild."])
    agent = Agent(
        model=model,
        tools=[_steering_tool(accepted, ["Also check London.", "And keep it short."])],
        telemetry=False,
    )
    out = agent.run("Weather in Paris?")

    assert accepted == [True, True]
    assert model.calls == 2
    second = model.requests[1]
    assert second[-2][:2] == ("user", "Also check London.")
    assert second[-1][:2] == ("user", "And keep it short.")
    assert second[-3][0] == "tool"
    roles_contents = [(m.role, m.content) for m in out.messages or []]
    assert ("user", "Also check London.") in roles_contents
    assert roles_contents.index(("user", "Also check London.")) < roles_contents.index(("user", "And keep it short."))

    assert Agent.steer(out.run_id, "too late") is False
    assert Agent.steer("no-such-run", "hello") is False


def test_pending_input_keeps_a_finishing_run_going():
    assert Agent.steer("no-such-run-yet", "hello") is False
    accepted: List[bool] = []

    def steer_now(kwargs):
        accepted.append(Agent.steer(kwargs["run_response"].run_id, "Keep it to one line."))

    model = _ScriptedModel([(steer_now, "A long draft answer."), "One line."])
    agent = Agent(model=model, telemetry=False)
    out = agent.run("Explain steering.")

    assert accepted == [True]
    assert model.calls == 2
    assert model.requests[1][-2][:2] == ("assistant", "A long draft answer.")
    assert model.requests[1][-1][:2] == ("user", "Keep it to one line.")
    assistant_texts = [m.content for m in out.messages or [] if m.role == "assistant"]
    assert assistant_texts[-1] == "One line."

    plain = _ScriptedModel(["only answer"])
    Agent(model=plain, telemetry=False).run("hi")
    assert plain.calls == 1


def test_pending_input_overrides_stop_after_tool_call():
    assert Agent.steer("no-such-run-yet", "hello") is False
    accepted: List[bool] = []

    @tool(stop_after_tool_call=True)
    def notify(run_context: RunContext) -> str:
        """Notify and stop."""
        accepted.append(Agent.steer(run_context.run_id, "Wait, notify the staging channel too."))
        return "notified"

    model = _ScriptedModel([[("notify", {})], "Done with staging too."])
    agent = Agent(model=model, tools=[notify], telemetry=False)
    agent.run("Notify the team.")
    assert accepted == [True]
    assert model.calls == 2
    assert model.requests[1][-1][:2] == ("user", "Wait, notify the staging channel too.")

    @tool(stop_after_tool_call=True)
    def quiet() -> str:
        """Stop without steering."""
        return "quiet"

    model2 = _ScriptedModel([[("quiet", {})], "never"])
    Agent(model=model2, tools=[quiet], telemetry=False).run("go")
    assert model2.calls == 1


def test_stream_emits_run_steered_events():
    from agno.run.agent import RunEvent, RunSteeredEvent

    assert RunEvent.run_steered.value == "RunSteered"
    accepted: List[bool] = []
    model = _ScriptedModel([[("search", {"city": "Rome"})], "done"])
    agent = Agent(model=model, tools=[_steering_tool(accepted, ["Also Milan."])], telemetry=False)
    events = list(agent.run("Weather in Rome?", stream=True, stream_events=True))

    steered = [e for e in events if isinstance(e, RunSteeredEvent)]
    assert len(steered) == 1
    assert steered[0].event == "RunSteered"
    assert steered[0].content == "Also Milan."
    delivered = [m for m in model.requests[1] if m[:2] == ("user", "Also Milan.")]
    assert delivered and steered[0].message_id == delivered[0][2]
    assert accepted == [True]


async def test_async_runs_and_asteer():
    assert await Agent.asteer("no-such-run-yet", "hello") is False
    accepted: List[bool] = []

    async def lookup(city: str, run_context: RunContext) -> str:
        """Look up a city."""
        accepted.append(await Agent.asteer(run_context.run_id, f"Compare {city} with Oslo."))
        return f"{city}: cold"

    model = _ScriptedModel([[("lookup", {"city": "Bergen"})], "Both cold."])
    agent = Agent(model=model, tools=[lookup], telemetry=False)
    out = await agent.arun("Bergen?")
    assert accepted == [True]
    assert model.requests[1][-1][:2] == ("user", "Compare Bergen with Oslo.")
    assert await Agent.asteer(out.run_id, "late") is False

    from agno.run.agent import RunSteeredEvent

    model2 = _ScriptedModel([[("lookup", {"city": "Tromso"})], "ok"])
    agent2 = Agent(model=model2, tools=[lookup], telemetry=False)
    events = [e async for e in agent2.arun("Tromso?", stream=True, stream_events=True)]
    assert [e.content for e in events if isinstance(e, RunSteeredEvent)] == ["Compare Tromso with Oslo."]
    assert model2.requests[1][-1][:2] == ("user", "Compare Tromso with Oslo.")


def test_steering_manager_is_pluggable():
    from agno.run.steering import (
        BaseSteeringManager,
        InMemorySteeringManager,
        get_steering_manager,
        set_steering_manager,
    )

    default = get_steering_manager()
    assert isinstance(default, InMemorySteeringManager)
    assert isinstance(default, BaseSteeringManager)

    calls: List[str] = []

    class Recording(InMemorySteeringManager):
        def open(self, run_id):
            calls.append("open")
            return super().open(run_id)

        def push(self, run_id, content):
            calls.append(f"push:{content}")
            return super().push(run_id, content)

        def close(self, run_id):
            calls.append("close")
            return super().close(run_id)

    manager = Recording()
    set_steering_manager(manager)
    try:
        assert get_steering_manager() is manager
        accepted: List[bool] = []
        model = _ScriptedModel([[("search", {"city": "Lima"})], "fine"])
        Agent(model=model, tools=[_steering_tool(accepted, ["Also Cusco."])], telemetry=False).run("Lima?")
        assert accepted == [True]
        assert calls[0] == "open"
        assert "push:Also Cusco." in calls
        assert calls[-1] == "close"
    finally:
        set_steering_manager(default)

    m = InMemorySteeringManager()
    assert m.push("r1", "x") is False
    m.open("r1")
    assert m.push("r1", "a") is True and m.push("r1", "b") is True
    assert m.take("r1") == ["a", "b"]
    assert m.take("r1", close_if_empty=True) == []
    assert m.push("r1", "late") is False
    m.close("r1")
    assert m.take("r1") == []


def _team_tool(results: List[bool], text: str) -> Callable:
    def lookup(topic: str, run_context: RunContext) -> str:
        """Look up a topic."""
        from agno.team import Team

        results.append(Team.steer(run_context.run_id, text))
        return f"{topic}: found"

    return lookup


def test_team_runs_can_be_steered():
    from agno.run.team import TeamRunSteeredEvent
    from agno.team import Team

    assert Team.steer("no-such-team-run", "hello") is False
    accepted: List[bool] = []
    model = _ScriptedModel([[("lookup", {"topic": "pricing"})], "Pricing, in one line."])
    team = Team(
        model=model,
        members=[Agent(id="member", model=_ScriptedModel(["member"]), telemetry=False)],
        tools=[_team_tool(accepted, "Keep it to one line.")],
        telemetry=False,
    )
    out = team.run("Tell me about pricing.")
    assert accepted == [True]
    assert model.calls == 2
    assert model.requests[1][-1][:2] == ("user", "Keep it to one line.")
    assert ("user", "Keep it to one line.") in [(m.role, m.content) for m in out.messages or []]
    assert Team.steer(out.run_id, "late") is False

    accepted2: List[bool] = []
    model2 = _ScriptedModel([[("lookup", {"topic": "plans"})], "done"])
    team2 = Team(
        model=model2,
        members=[Agent(id="member2", model=_ScriptedModel(["member"]), telemetry=False)],
        tools=[_team_tool(accepted2, "Mention the free plan.")],
        telemetry=False,
    )
    events = list(team2.run("Plans?", stream=True, stream_events=True))
    steered = [e for e in events if isinstance(e, TeamRunSteeredEvent)]
    assert [e.content for e in steered] == ["Mention the free plan."]
    assert steered[0].event == "TeamRunSteered"
    delivered = [m for m in model2.requests[1] if m[:2] == ("user", "Mention the free plan.")]
    assert delivered and steered[0].message_id == delivered[0][2]


async def test_team_async_steering_and_finishing_run():
    from agno.team import Team

    assert await Team.asteer("no-such-team-run", "hello") is False
    accepted: List[bool] = []

    def steer_now(kwargs):
        accepted.append(Team.steer(kwargs["run_response"].run_id, "Add a summary line."))

    model = _ScriptedModel([(steer_now, "Draft."), "Draft plus summary."])
    team = Team(model=model, members=[Agent(id="m3", model=_ScriptedModel(["x"]), telemetry=False)], telemetry=False)
    out = await team.arun("Write it.")
    assert accepted == [True]
    assert model.calls == 2
    assert model.requests[1][-1][:2] == ("user", "Add a summary line.")
    assert await Team.asteer(out.run_id, "late") is False

    accepted2: List[bool] = []
    model2 = _ScriptedModel([[("lookup", {"topic": "a"})], "ok"])
    team2 = Team(
        model=model2,
        members=[Agent(id="m4", model=_ScriptedModel(["x"]), telemetry=False)],
        tools=[_team_tool(accepted2, "Also b.")],
        telemetry=False,
    )
    [e async for e in team2.arun("a?", stream=True)]
    assert accepted2 == [True]
    assert model2.requests[1][-1][:2] == ("user", "Also b.")
