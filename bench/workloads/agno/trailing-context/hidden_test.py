"""Hidden tests: dynamic context (time, location) as a trailing message (dynamic_context_as_message)."""

from datetime import datetime
from typing import Any, AsyncIterator, Iterator, List, Optional, Tuple
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import httpx

from agno.agent import Agent
from agno.db.in_memory import InMemoryDb
from agno.models.base import Model
from agno.models.message import Message
from agno.models.response import ModelResponse
from agno.team import Team

FMT = "%Y-%m-%d"
TZ = "Etc/UTC"


class _RecordingModel(Model):
    """Offline model that answers with fixed text and records every request's messages."""

    def __init__(self, reply: str = "ok"):
        super().__init__(id="recording", name="recording", provider="test")
        self.reply = reply
        self.requests: List[List[Tuple[str, str]]] = []

    def __deepcopy__(self, memo):
        return self

    def _next(self, kwargs) -> ModelResponse:
        msgs = kwargs.get("messages") or []
        self.requests.append([(m.role, m.get_content_string() if m.content is not None else "") for m in msgs])
        return ModelResponse(role="assistant", content=self.reply)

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


def _today_options() -> List[str]:
    # Computed around the run, so a run across midnight UTC still matches one of them.
    return [datetime.now(ZoneInfo(TZ)).strftime(FMT)]


def _expected(time_text: Optional[str], location: Optional[str]) -> str:
    lines = []
    if time_text is not None:
        lines.append(f"The current time is {time_text}.")
    if location is not None:
        lines.append(f"Your approximate location is: {location}.")
    return "<dynamic_context>\n" + "\n".join(lines) + "\n</dynamic_context>"


def _system(request: List[Tuple[str, str]]) -> str:
    """Content of the system message, or "" when the request has none."""
    return "".join(c for r, c in request if r == "system")


def _dynamic(request: List[Tuple[str, str]]) -> List[int]:
    return [i for i, (_, c) in enumerate(request) if c.startswith("<dynamic_context>")]


def _patch_location(monkeypatch, ok: bool = True) -> None:
    if ok:
        ip_response = Mock()
        ip_response.json.return_value = {"ip": "203.0.113.7"}
        location_response = Mock(status_code=200)
        location_response.json.return_value = {"city": "Paris", "region": "Ile-de-France", "country": "France"}
        monkeypatch.setattr(httpx, "get", Mock(side_effect=[ip_response, location_response] * 10))
    else:
        monkeypatch.setattr(httpx, "get", Mock(side_effect=httpx.ConnectError("offline")))


def _agent(model: Model, **kwargs) -> Agent:
    return Agent(
        model=model,
        dynamic_context_as_message=True,
        add_datetime_to_context=True,
        datetime_format=FMT,
        timezone_identifier=TZ,
        telemetry=False,
        **kwargs,
    )


def test_agent_sends_time_as_trailing_message_not_in_system_message():
    model = _RecordingModel()
    agent = _agent(model, instructions="Be brief.")
    before = _today_options()
    agent.run("What day is it?")
    after = _today_options()

    request = model.requests[0]
    assert request[0][0] == "system"
    assert "Be brief." in request[0][1]
    assert "The current time is" not in request[0][1]
    assert request[-1] == ("user", "What day is it?")
    idx = _dynamic(request)
    assert idx == [len(request) - 2]
    assert request[idx[0]][0] == "user"
    assert request[idx[0]][1] in {_expected(t, None) for t in before + after}


def test_custom_system_message_keeps_the_dynamic_context():
    model = _RecordingModel()
    agent = _agent(model, system_message="You are a calendar bot.")
    agent.run("hi")
    request = model.requests[0]
    assert request[0] == ("system", "You are a calendar bot.")
    idx = _dynamic(request)
    assert len(idx) == 1 and idx[0] == len(request) - 2
    assert "The current time is" in request[idx[0]][1]

    model2 = _RecordingModel()
    agent2 = _agent(model2, system_message=Message(role="system", content="Fixed system."))
    agent2.run("hi")
    assert model2.requests[0][0] == ("system", "Fixed system.")
    assert len(_dynamic(model2.requests[0])) == 1


def test_location_line_order_and_failed_lookup(monkeypatch):
    _patch_location(monkeypatch, ok=True)
    model = _RecordingModel()
    agent = _agent(model, add_location_to_context=True)
    agent.run("hi")
    request = model.requests[0]
    content = request[_dynamic(request)[0]][1]
    lines = content.split("\n")
    assert lines[0] == "<dynamic_context>"
    assert lines[1].startswith("The current time is ")
    assert lines[2] == "Your approximate location is: Paris, Ile-de-France, France."
    assert lines[3] == "</dynamic_context>"
    assert "Your approximate location is" not in _system(request)

    _patch_location(monkeypatch, ok=False)
    model2 = _RecordingModel()
    agent2 = _agent(model2, add_location_to_context=True)
    agent2.run("hi")
    content2 = model2.requests[0][_dynamic(model2.requests[0])[0]][1]
    assert "location" not in content2 and "The current time is" in content2

    model3 = _RecordingModel()
    agent3 = Agent(model=model3, dynamic_context_as_message=True, add_location_to_context=True, telemetry=False)
    agent3.run("hi")
    assert _dynamic(model3.requests[0]) == []
    assert model3.requests[0][-1] == ("user", "hi")


def test_dynamic_context_is_not_kept_in_output_or_history():
    db = InMemoryDb()
    model = _RecordingModel(reply="noted")
    agent = _agent(
        model,
        db=db,
        add_history_to_context=True,
        additional_input=[Message(role="user", content="EXAMPLE"), Message(role="assistant", content="EXAMPLE REPLY")],
    )
    first = agent.run("first question", session_id="s-dyn")
    assert all(not (m.get_content_string() or "").startswith("<dynamic_context>") for m in first.messages or [])
    assert any(m.role == "user" and m.get_content_string() == "first question" for m in first.messages or [])

    agent.run("second question", session_id="s-dyn")
    request = model.requests[1]
    idx = _dynamic(request)
    assert len(idx) == 1, request
    contents = [c for _, c in request]
    assert idx[0] == len(request) - 2
    assert contents.index("first question") < idx[0]
    assert contents.index("noted") < idx[0]
    assert contents.index("EXAMPLE") < idx[0]
    assert request[-1] == ("user", "second question")

    stored = agent.get_session_messages(session_id="s-dyn")
    assert stored
    assert all("<dynamic_context>" not in (m.get_content_string() or "") for m in stored)


def test_default_is_unchanged_and_setting_round_trips():
    model = _RecordingModel()
    agent = Agent(
        model=model,
        dynamic_context_as_message=False,
        add_datetime_to_context=True,
        datetime_format=FMT,
        timezone_identifier=TZ,
        telemetry=False,
    )
    agent.run("hi")
    request = model.requests[0]
    assert "The current time is" in request[0][1]
    assert _dynamic(request) == []

    on = Agent(id="a-dyn", dynamic_context_as_message=True)
    config = on.to_dict()
    assert config["dynamic_context_as_message"] is True
    assert Agent.from_dict(config).dynamic_context_as_message is True
    off = Agent(id="a-dyn-off")
    assert "dynamic_context_as_message" not in off.to_dict()
    assert Agent.from_dict(off.to_dict()).dynamic_context_as_message is False

    team = Team(id="t-dyn", members=[Agent(id="m")], dynamic_context_as_message=True)
    tconfig = team.to_dict()
    assert tconfig["dynamic_context_as_message"] is True
    assert Team.from_dict(tconfig).dynamic_context_as_message is True
    assert "dynamic_context_as_message" not in Team(id="t2", members=[Agent(id="m2")]).to_dict()


async def test_agent_async_and_streaming_paths():
    model = _RecordingModel()
    agent = _agent(model)
    await agent.arun("async hi")
    [_ async for _ in agent.arun("async stream", stream=True)]
    list(agent.run("sync stream", stream=True))
    assert len(model.requests) == 3
    for request, text in zip(model.requests, ["async hi", "async stream", "sync stream"]):
        assert "The current time is" not in _system(request)
        idx = _dynamic(request)
        assert idx == [len(request) - 2]
        assert request[-1] == ("user", text)


def test_team_sends_dynamic_context_as_trailing_message():
    model = _RecordingModel(reply="team answer")
    team = Team(
        model=model,
        members=[Agent(id="member", model=_RecordingModel())],
        dynamic_context_as_message=True,
        add_datetime_to_context=True,
        datetime_format=FMT,
        timezone_identifier=TZ,
        telemetry=False,
    )
    out = team.run("team question")
    request = model.requests[0]
    assert request[0][0] == "system"
    assert "The current time is" not in request[0][1]
    idx = _dynamic(request)
    assert idx == [len(request) - 2]
    assert request[-1] == ("user", "team question")
    assert all("<dynamic_context>" not in (m.get_content_string() or "") for m in out.messages or [])


async def test_team_async_and_default_team_unchanged():
    model = _RecordingModel(reply="team answer")
    team = Team(
        model=model,
        members=[Agent(id="member", model=_RecordingModel())],
        dynamic_context_as_message=True,
        add_datetime_to_context=True,
        datetime_format=FMT,
        timezone_identifier=TZ,
        telemetry=False,
    )
    await team.arun("async team")
    request = model.requests[0]
    assert "The current time is" not in request[0][1]
    assert _dynamic(request) == [len(request) - 2]

    model2 = _RecordingModel(reply="x")
    plain = Team(
        model=model2,
        members=[Agent(id="member2", model=_RecordingModel())],
        dynamic_context_as_message=False,
        add_datetime_to_context=True,
        telemetry=False,
    )
    await plain.arun("plain")
    assert "The current time is" in model2.requests[0][0][1]
    assert _dynamic(model2.requests[0]) == []
