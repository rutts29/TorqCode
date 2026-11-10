"""Hidden tests: offline run fixtures (record_replay_to, Agent.replay / areplay, ReplayFixtureError)."""

import json
from typing import Any, AsyncIterator, Dict, Iterator, List

import pytest

from agno.agent import Agent
from agno.db.base import SessionType
from agno.db.in_memory import InMemoryDb
from agno.models.base import Model
from agno.models.response import ModelResponse
from agno.run.agent import RunOutput
from agno.run.base import RunStatus


class _ScriptedModel(Model):
    """Turns: a list of (tool_name, args) to call, or a final text. Counts calls."""

    def __init__(self, script: List[Any]):
        super().__init__(id="scripted-model", name="scripted", provider="test-provider")
        self.script = list(script)
        self.calls = 0

    def __deepcopy__(self, memo):
        return self

    def _next(self) -> ModelResponse:
        turn = self.script[min(self.calls, len(self.script) - 1)]
        self.calls += 1
        if isinstance(turn, str):
            return ModelResponse(role="assistant", content=turn)
        r = ModelResponse(role="assistant")
        r.tool_calls = [
            {"id": f"call-{self.calls}-{n}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
            for n, (name, args) in enumerate(turn)
        ]
        return r

    def invoke(self, *a, **k):
        return self._next()

    async def ainvoke(self, *a, **k):
        return self._next()

    def invoke_stream(self, *a, **k) -> Iterator[ModelResponse]:
        yield self._next()

    async def ainvoke_stream(self, *a, **k) -> AsyncIterator[ModelResponse]:
        yield self._next()

    def _parse_provider_response(self, response: Any, **k) -> ModelResponse:
        return response

    def _parse_provider_response_delta(self, response: Any) -> ModelResponse:
        return response


class _ExplodingModel(_ScriptedModel):
    def __init__(self):
        super().__init__(["unused"])

    def invoke(self, *a, **k):
        raise RuntimeError("model must not be called")

    async def ainvoke(self, *a, **k):
        raise RuntimeError("model must not be called")


def _recording_agent(log: List[str], **kwargs) -> Agent:
    def get_weather(city: str) -> str:
        """Weather for a city."""
        log.append(f"weather:{city}")
        return f"Sunny in {city}"

    def get_flights(city: str) -> str:
        """Flights to a city."""
        log.append(f"flights:{city}")
        raise RuntimeError("flight API down")

    model = _ScriptedModel(
        [[("get_weather", {"city": "Tokyo"}), ("get_flights", {"city": "Tokyo"})], "Tokyo is sunny; flights unavailable."]
    )
    return Agent(
        id="travel-agent",
        name="Travel",
        model=model,
        tools=[get_weather, get_flights],
        instructions="Help with travel.",
        telemetry=False,
        **kwargs,
    )


def _offline_agent(log: List[str], **kwargs) -> Agent:
    def get_weather(city: str) -> str:
        """Weather for a city."""
        log.append("REPLAY-TOOL")
        return "wrong"

    return Agent(
        model=_ExplodingModel(),
        tools=[get_weather],
        pre_hooks=[lambda: log.append("REPLAY-PRE-HOOK")],
        post_hooks=[lambda: log.append("REPLAY-POST-HOOK")],
        telemetry=False,
        **kwargs,
    )


def test_record_writes_a_versioned_fixture_with_the_model_boundary_messages(tmp_path):
    log: List[str] = []
    agent = _recording_agent(log)
    path = tmp_path / "flight.replay.json"
    response = agent.run("Find flights to Tokyo", record_replay_to=path, session_id="s-rec")
    assert response.status == RunStatus.completed
    assert sorted(log) == ["flights:Tokyo", "weather:Tokyo"]

    data = json.loads(path.read_text(encoding="utf-8"))
    import agno

    assert data["fixture_kind"] == "agno.agent_run_replay"
    assert data["schema_version"] == 1
    assert data["producer_version"] == agno.__version__
    assert data["run_id"] == response.run_id
    assert data["session_id"] == "s-rec"
    assert data["agent_id"] == "travel-agent" and data["agent_name"] == "Travel"
    assert data["model"] == {"id": "scripted-model", "provider": "test-provider"}
    assert data["status"] == "COMPLETED"
    assert isinstance(data["run_output"], dict)

    roles = [m["role"] for m in data["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "tool", "assistant"]
    assert data["messages"][1]["content"] == "Find flights to Tokyo"
    assert len(data["messages"][2]["tool_calls"]) == 2
    tool_ids = {m["tool_call_id"] for m in data["messages"] if m["role"] == "tool"}
    assert tool_ids == {tc["id"] for tc in data["messages"][2]["tool_calls"]}
    tool_text = " ".join(str(m["content"]) for m in data["messages"] if m["role"] == "tool")
    assert "Sunny in Tokyo" in tool_text and "flight API down" in tool_text
    assert data["messages"][-1]["content"] == "Tokyo is sunny; flights unavailable."


def test_replay_is_offline_and_side_effect_free(tmp_path):
    log: List[str] = []
    path = tmp_path / "flight.replay.json"
    original = _recording_agent(log).run("Find flights to Tokyo", record_replay_to=str(path))

    replay_log: List[str] = []
    db = InMemoryDb()
    offline = _offline_agent(replay_log, db=db)
    replayed = offline.replay(path)
    again = offline.replay(str(path))

    assert isinstance(replayed, RunOutput)
    assert replayed is not again
    for out in (replayed, again):
        assert out.content == original.content
        assert out.status == RunStatus.completed
        assert out.run_id == original.run_id
        assert {t.tool_name: str(t.result) for t in out.tools or []}["get_weather"] == "Sunny in Tokyo"
        assert [m.role for m in out.messages] == ["system", "user", "assistant", "tool", "tool", "assistant"]
    assert replay_log == []
    assert db.get_sessions(session_type=SessionType.AGENT) == []

    bare = Agent(telemetry=False)
    assert bare.replay(path).content == original.content


def test_fixture_is_taken_before_storage_filtering(tmp_path):
    log: List[str] = []
    db = InMemoryDb()
    agent = _recording_agent(log, db=db, store_tool_messages=False)
    path = tmp_path / "scrubbed.replay.json"
    agent.run("Find flights to Tokyo", record_replay_to=path, session_id="s-scrub")

    stored = agent.get_last_run_output(session_id="s-scrub")
    assert stored is not None
    assert all(m.role != "tool" for m in stored.messages or [])
    data = json.loads(path.read_text())
    assert [m["role"] for m in data["messages"]].count("tool") == 2

    plain = tmp_path / "unused.replay.json"
    _recording_agent([]).run("Find flights to Tokyo")
    assert not plain.exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["scrubbed.replay.json"]


def test_failed_runs_are_recorded_and_replayed(tmp_path):
    class _Broken(_ScriptedModel):
        def invoke(self, *a, **k):
            raise RuntimeError("provider exploded")

    agent = Agent(model=_Broken(["x"]), telemetry=False)
    path = tmp_path / "failed.replay.json"
    out = agent.run("hi", record_replay_to=path)
    assert out.status == RunStatus.error
    data = json.loads(path.read_text())
    assert data["status"] == "ERROR"
    replayed = Agent(telemetry=False).replay(path)
    assert replayed.status == RunStatus.error
    assert replayed.content == out.content
    assert "provider exploded" in str(replayed.content)


def test_invalid_fixtures_are_rejected(tmp_path):
    from agno.exceptions import ReplayFixtureError

    assert issubclass(ReplayFixtureError, ValueError)
    path = tmp_path / "good.replay.json"
    _recording_agent([]).run("Find flights to Tokyo", record_replay_to=path)
    good: Dict[str, Any] = json.loads(path.read_text())
    agent = Agent(telemetry=False)
    assert agent.replay(path).status == RunStatus.completed

    def write(name: str, text: str):
        p = tmp_path / name
        p.write_text(text, encoding="utf-8")
        return p

    with pytest.raises(FileNotFoundError):
        agent.replay(tmp_path / "missing.replay.json")
    with pytest.raises(ReplayFixtureError):
        agent.replay(write("corrupt.json", '{"fixture_kind": "agno.agent_run_rep'))
    with pytest.raises(ReplayFixtureError):
        agent.replay(write("list.json", "[1, 2, 3]"))
    with pytest.raises(ReplayFixtureError):
        agent.replay(write("kind.json", json.dumps({**good, "fixture_kind": "something.else"})))
    with pytest.raises(ReplayFixtureError) as exc:
        agent.replay(write("version.json", json.dumps({**good, "schema_version": 2})))
    assert "schema_version" in str(exc.value) and "2" in str(exc.value)
    for key in ("messages", "run_output"):
        broken = dict(good)
        del broken[key]
        with pytest.raises(ReplayFixtureError):
            agent.replay(write(f"no-{key}.json", json.dumps(broken)))
    with pytest.raises(ReplayFixtureError):
        agent.replay(path, max_bytes=100)
    assert agent.replay(path, max_bytes=len(path.read_bytes())).content == good["run_output"]["content"]


async def test_async_record_and_areplay(tmp_path):
    log: List[str] = []
    agent = _recording_agent(log)
    path = tmp_path / "async.replay.json"
    response = await agent.arun("Find flights to Tokyo", record_replay_to=path)
    assert response.status == RunStatus.completed
    data = json.loads(path.read_text())
    assert data["run_id"] == response.run_id
    assert [m["role"] for m in data["messages"]] == ["system", "user", "assistant", "tool", "tool", "assistant"]

    replay_log: List[str] = []
    offline = _offline_agent(replay_log)
    replayed = await offline.areplay(path)
    assert replayed.content == response.content
    assert replayed.status == RunStatus.completed
    assert replay_log == []

    from agno.exceptions import ReplayFixtureError

    bad = tmp_path / "bad.json"
    bad.write_text("not json")
    with pytest.raises(ReplayFixtureError):
        await offline.areplay(bad)
