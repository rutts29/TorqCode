"""Hidden tests: on_output_parse_error ("ignore" | "error" | "raise") for Agent and Team, and OutputParseError."""

from typing import Any, AsyncIterator, Iterator, List, Optional

import pytest
from pydantic import BaseModel

from agno.agent import Agent
from agno.db.in_memory import InMemoryDb
from agno.models.base import Model
from agno.models.response import ModelResponse
from agno.run.base import RunStatus
from agno.team import Team
from agno.tools import tool


class Ticket(BaseModel):
    category: str
    priority: int


GOOD = '{"category": "hardware", "priority": 2}'


class _ReplyModel(Model):
    """Offline model replying with a scripted sequence of texts (the last one repeats)."""

    def __init__(self, replies: List[Optional[str]]):
        super().__init__(id="replies", name="replies", provider="test")
        self.replies = list(replies)
        self.calls = 0

    def __deepcopy__(self, memo):
        return self

    def _next(self) -> ModelResponse:
        reply = self.replies[min(self.calls, len(self.replies) - 1)]
        self.calls += 1
        return ModelResponse(role="assistant", content=reply)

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


def _agent(replies, mode: str, **kwargs) -> Agent:
    kwargs.setdefault("output_schema", Ticket)
    return Agent(model=_ReplyModel(replies), on_output_parse_error=mode, telemetry=False, **kwargs)


def _last_assistant_text(out) -> Optional[str]:
    texts = [m.content for m in (out.messages or []) if m.role == "assistant"]
    return texts[-1] if texts else None


def test_error_mode_ends_the_run_with_error_status():
    out = _agent(["Sorry, I can't classify that."], "error").run("classify")
    assert out.status == RunStatus.error
    assert isinstance(out.content, str)
    assert out.content.startswith("Response did not match output_schema 'Ticket'")
    assert out.content_type == "str"
    assert _last_assistant_text(out) == "Sorry, I can't classify that."


def test_raise_mode_raises_typed_error_and_stores_failed_run():
    from agno.exceptions import OutputParseError

    db = InMemoryDb()
    agent = _agent(['{"category": "'], "raise", db=db)
    with pytest.raises(OutputParseError) as exc:
        agent.run("classify", session_id="s-raise")
    err = exc.value
    assert err.content == '{"category": "'
    assert err.schema_name == "Ticket"
    assert str(err).startswith("Response did not match output_schema 'Ticket'")

    stored = agent.get_last_run_output(session_id="s-raise")
    assert stored is not None
    assert stored.status == RunStatus.error


def test_empty_none_and_dict_schema_replies_count_as_failures():
    from agno.exceptions import OutputParseError

    for reply in ["", None, '{"category": "']:
        out = _agent([reply], "error").run("classify")
        assert out.status == RunStatus.error, reply
        assert out.content.startswith("Response did not match output_schema 'Ticket'")

    schema = {"type": "object", "properties": {"category": {"type": "string"}}, "required": ["category"]}
    out = _agent(["not json at all"], "error", output_schema=schema).run("classify")
    assert out.status == RunStatus.error
    assert out.content.startswith("Response did not match output_schema 'dict'")

    with pytest.raises(OutputParseError) as exc:
        _agent(["still not json"], "raise", output_schema=schema).run("classify")
    assert exc.value.schema_name == "dict"

    ok = _agent(['{"category": "x"}'], "error", output_schema=schema).run("classify")
    assert ok.status == RunStatus.completed
    assert ok.content == {"category": "x"}


def test_retries_call_the_model_again():
    agent = _agent(["truncated {", GOOD], "error", retries=1, delay_between_retries=0)
    out = agent.run("classify")
    assert out.status == RunStatus.completed
    assert isinstance(out.content, Ticket) and out.content.priority == 2
    assert agent.model.calls == 2

    agent2 = _agent(["bad", "worse"], "error", retries=1, delay_between_retries=0)
    out2 = agent2.run("classify")
    assert out2.status == RunStatus.error
    assert agent2.model.calls == 2


def test_default_is_unchanged_and_bad_values_are_rejected():
    out = _agent(["Sorry, I can't classify that."], "ignore").run("classify")
    assert out.status == RunStatus.completed
    assert out.content == "Sorry, I can't classify that."
    assert Agent(telemetry=False).on_output_parse_error == "ignore"

    unparsed = _agent(["plain text"], "raise", parse_response=False).run("classify")
    assert unparsed.status == RunStatus.completed
    assert unparsed.content == "plain text"

    with pytest.raises(ValueError):
        Agent(on_output_parse_error="explode")
    with pytest.raises(ValueError):
        Team(members=[Agent(id="m")], on_output_parse_error="explode")


def test_schema_passed_to_run_and_good_reply():
    agent = Agent(model=_ReplyModel(["nope"]), on_output_parse_error="error", telemetry=False)
    out = agent.run("classify", output_schema=Ticket)
    assert out.status == RunStatus.error
    assert out.content.startswith("Response did not match output_schema 'Ticket'")

    good = _agent([GOOD], "raise").run("classify")
    assert good.status == RunStatus.completed
    assert good.content == Ticket(category="hardware", priority=2)


async def test_async_agent_error_and_raise():
    from agno.exceptions import OutputParseError

    out = await _agent(["nope"], "error").arun("classify")
    assert out.status == RunStatus.error
    assert out.content.startswith("Response did not match output_schema 'Ticket'")
    with pytest.raises(OutputParseError):
        await _agent([""], "raise").arun("classify")
    agent = _agent(["bad", GOOD], "raise", retries=1, delay_between_retries=0)
    good = await agent.arun("classify")
    assert isinstance(good.content, Ticket)


def _team(replies, mode: str, **kwargs) -> Team:
    return Team(
        model=_ReplyModel(replies),
        members=[Agent(id="member", model=_ReplyModel(["member"]), telemetry=False)],
        output_schema=Ticket,
        on_output_parse_error=mode,
        telemetry=False,
        **kwargs,
    )


def test_team_error_and_raise():
    from agno.exceptions import OutputParseError

    out = _team(["I cannot do that."], "error").run("classify")
    assert out.status == RunStatus.error
    assert out.content.startswith("Response did not match output_schema 'Ticket'")
    with pytest.raises(OutputParseError) as exc:
        _team(['{"category"'], "raise").run("classify")
    assert exc.value.content == '{"category"'

    plain = _team(["I cannot do that."], "ignore").run("classify")
    assert plain.status == RunStatus.completed
    assert plain.content == "I cannot do that."


async def test_team_async_and_retries():
    from agno.exceptions import OutputParseError

    out = await _team(["nah"], "error").arun("classify")
    assert out.status == RunStatus.error
    with pytest.raises(OutputParseError):
        await _team([None], "raise").arun("classify")
    team = _team(["bad", GOOD], "error", retries=1, delay_between_retries=0)
    good = await team.arun("classify")
    assert good.status == RunStatus.completed
    assert isinstance(good.content, Ticket)


def test_streaming_runs_fail_the_same_way():
    from agno.exceptions import OutputParseError
    from agno.run.agent import RunErrorEvent

    events = list(_agent(["not a ticket"], "error").run("classify", stream=True, stream_events=True))
    errors = [e for e in events if isinstance(e, RunErrorEvent)]
    assert errors
    assert str(errors[-1].content).startswith("Response did not match output_schema 'Ticket'")

    with pytest.raises(OutputParseError):
        for _ in _agent(["not a ticket"], "raise").run("classify", stream=True):
            pass


@tool(requires_confirmation=True)
def file_ticket(title: str) -> str:
    """File a ticket."""
    return f"filed {title}"


class _ToolThenReplyModel(_ReplyModel):
    def _next(self) -> ModelResponse:
        self.calls += 1
        if self.calls == 1:
            r = ModelResponse(role="assistant")
            r.tool_calls = [
                {
                    "id": "call-file",
                    "type": "function",
                    "function": {"name": "file_ticket", "arguments": '{"title": "x"}'},
                }
            ]
            return r
        return ModelResponse(role="assistant", content=self.replies[0])


async def test_continue_run_fails_the_same_way():
    from agno.exceptions import OutputParseError

    for mode in ("error", "raise"):
        agent = Agent(
            model=_ToolThenReplyModel(["still not a ticket"]),
            tools=[file_ticket],
            output_schema=Ticket,
            on_output_parse_error=mode,
            telemetry=False,
        )
        paused = agent.run("file it")
        assert paused.is_paused
        for requirement in paused.active_requirements:
            requirement.confirm()
        if mode == "error":
            done = agent.continue_run(run_response=paused)
            assert done.status == RunStatus.error
            assert done.content.startswith("Response did not match output_schema 'Ticket'")
        else:
            with pytest.raises(OutputParseError):
                agent.continue_run(run_response=paused)

    agent = Agent(
        model=_ToolThenReplyModel(["nope"]),
        tools=[file_ticket],
        output_schema=Ticket,
        on_output_parse_error="raise",
        telemetry=False,
    )
    paused = await agent.arun("file it")
    for requirement in paused.active_requirements:
        requirement.confirm()
    with pytest.raises(OutputParseError):
        await agent.acontinue_run(run_response=paused)


async def test_team_streaming_runs_fail_the_same_way():
    from agno.exceptions import OutputParseError
    from agno.run.team import RunErrorEvent as TeamRunErrorEvent

    events = list(_team(["not a ticket"], "error").run("classify", stream=True, stream_events=True))
    errors = [e for e in events if isinstance(e, TeamRunErrorEvent)]
    assert errors
    assert str(errors[-1].content).startswith("Response did not match output_schema 'Ticket'")

    with pytest.raises(OutputParseError):
        for _ in _team(["not a ticket"], "raise").run("classify", stream=True):
            pass
    with pytest.raises(OutputParseError):
        async for _ in _team([""], "raise").arun("classify", stream=True):
            pass
