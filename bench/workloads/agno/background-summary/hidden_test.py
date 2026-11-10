"""Hidden tests: session summaries created in the background (session_summary_in_background)."""

import asyncio
import threading
from typing import Any, AsyncIterator, Iterator, Optional

from agno.agent import Agent
from agno.db.base import SessionType
from agno.db.in_memory import InMemoryDb
from agno.models.base import Model
from agno.models.response import ModelResponse
from agno.run.agent import RunCompletedEvent, SessionSummaryCompletedEvent, SessionSummaryStartedEvent
from agno.run.base import RunStatus
from agno.session.summary import SessionSummaryManager
from agno.tools import tool

SUMMARY_JSON = '{"summary": "talked about cats", "topics": ["cats"]}'
WAIT_S = 5


class _ReplyModel(Model):
    def __init__(self, reply: str = "answer"):
        super().__init__(id="reply", name="reply", provider="test")
        self.reply = reply

    def __deepcopy__(self, memo):
        return self

    def invoke(self, *a, **k):
        return ModelResponse(role="assistant", content=self.reply)

    async def ainvoke(self, *a, **k):
        return ModelResponse(role="assistant", content=self.reply)

    def invoke_stream(self, *a, **k) -> Iterator[ModelResponse]:
        yield ModelResponse(role="assistant", content=self.reply)

    async def ainvoke_stream(self, *a, **k) -> AsyncIterator[ModelResponse]:
        yield ModelResponse(role="assistant", content=self.reply)

    def _parse_provider_response(self, response: Any, **k) -> ModelResponse:
        return response

    def _parse_provider_response_delta(self, response: Any) -> ModelResponse:
        return response


class _GatedSummaryModel(_ReplyModel):
    """Summary model that blocks until the test opens its gate (bounded, so a wrong implementation fails, not hangs)."""

    def __init__(self, fail: bool = False):
        super().__init__(SUMMARY_JSON)
        self.started = threading.Event()
        self.gate = threading.Event()
        self.agate: Optional[asyncio.Event] = None
        self.fail = fail
        self.calls = 0

    def invoke(self, *a, **k):
        self.calls += 1
        self.started.set()
        self.gate.wait(WAIT_S)
        if self.fail:
            raise RuntimeError("summary model down")
        return ModelResponse(role="assistant", content=self.reply)

    async def ainvoke(self, *a, **k):
        self.calls += 1
        self.started.set()
        if self.agate is None:
            self.agate = asyncio.Event()
        try:
            await asyncio.wait_for(self.agate.wait(), WAIT_S)
        except asyncio.TimeoutError:
            pass
        return ModelResponse(role="assistant", content=self.reply)


def _agent(summary_model: Model, db: InMemoryDb, background: bool = True) -> Agent:
    return Agent(
        model=_ReplyModel(),
        db=db,
        enable_session_summaries=True,
        session_summary_manager=SessionSummaryManager(model=summary_model),
        session_summary_in_background=background,
        telemetry=False,
    )


def _stored(db: InMemoryDb, session_id: str):
    return db.get_session(session_id=session_id, session_type=SessionType.AGENT)


def test_sync_run_returns_before_the_summary_is_ready():
    db = InMemoryDb()
    summary_model = _GatedSummaryModel()
    agent = _agent(summary_model, db)
    out = agent.run("tell me about cats", session_id="s1")
    assert out.status == RunStatus.completed
    assert out.content == "answer"
    assert summary_model.started.wait(WAIT_S), "the summary must have been started"
    stored = _stored(db, "s1")
    assert stored is not None and stored.summary is None

    summary_model.gate.set()
    assert agent.wait_for_session_summaries() is True
    stored = _stored(db, "s1")
    assert stored.summary is not None
    assert stored.summary.summary == "talked about cats"


def test_sync_stream_emits_run_completed_without_summary_events():
    db = InMemoryDb()
    summary_model = _GatedSummaryModel()
    agent = _agent(summary_model, db)
    events = []
    for event in agent.run("cats", session_id="s2", stream=True, stream_events=True):
        if isinstance(event, RunCompletedEvent):
            assert not summary_model.gate.is_set()
        events.append(event)
    assert any(isinstance(e, RunCompletedEvent) for e in events)
    assert not any(isinstance(e, (SessionSummaryStartedEvent, SessionSummaryCompletedEvent)) for e in events)
    summary_model.gate.set()
    assert agent.wait_for_session_summaries() is True
    assert _stored(db, "s2").summary.summary == "talked about cats"


def test_background_summary_does_not_clobber_later_session_changes():
    db = InMemoryDb()
    summary_model = _GatedSummaryModel()
    agent = _agent(summary_model, db)
    agent.run("first", session_id="s3", session_state={"step": 1})
    assert summary_model.started.wait(WAIT_S)
    agent.run("second", session_id="s3", session_state={"step": 2, "extra": "kept"})

    summary_model.gate.set()
    assert agent.wait_for_session_summaries() is True
    stored = _stored(db, "s3")
    assert stored.summary is not None and stored.summary.summary == "talked about cats"
    state = (stored.session_data or {}).get("session_state") or {}
    assert state.get("step") == 2
    assert state.get("extra") == "kept"
    runs = agent.get_session(session_id="s3").runs or []
    assert len(runs) == 2


def test_timeouts_and_errors_in_the_background():
    db = InMemoryDb()
    summary_model = _GatedSummaryModel(fail=True)
    agent = _agent(summary_model, db)
    assert agent.wait_for_session_summaries(timeout=0.1) is True

    out = agent.run("cats", session_id="s4")
    assert out.status == RunStatus.completed
    assert summary_model.started.wait(WAIT_S)
    assert agent.wait_for_session_summaries(timeout=0.2) is False

    summary_model.gate.set()
    assert agent.wait_for_session_summaries(timeout=WAIT_S) is True
    assert out.status == RunStatus.completed
    assert _stored(db, "s4").summary is None
    assert agent.wait_for_session_summaries(timeout=0) is True


async def test_async_run_returns_before_the_summary_is_ready():
    db = InMemoryDb()
    summary_model = _GatedSummaryModel()
    summary_model.agate = asyncio.Event()
    agent = _agent(summary_model, db)
    out = await agent.arun("tell me about cats", session_id="a1")
    assert out.status == RunStatus.completed
    for _ in range(50):
        if summary_model.started.is_set():
            break
        await asyncio.sleep(0.01)
    assert summary_model.started.is_set()
    assert _stored(db, "a1").summary is None
    assert await agent.await_session_summaries(timeout=0.05) is False

    summary_model.agate.set()
    assert await agent.await_session_summaries() is True
    assert _stored(db, "a1").summary.summary == "talked about cats"


async def test_async_stream_has_no_summary_events_and_awaits_sync_jobs_too():
    db = InMemoryDb()
    summary_model = _GatedSummaryModel()
    summary_model.agate = asyncio.Event()
    agent = _agent(summary_model, db)
    events = [e async for e in agent.arun("cats", session_id="a2", stream=True, stream_events=True)]
    assert any(isinstance(e, RunCompletedEvent) for e in events)
    assert not any(isinstance(e, (SessionSummaryStartedEvent, SessionSummaryCompletedEvent)) for e in events)
    summary_model.agate.set()
    assert await agent.await_session_summaries() is True
    assert _stored(db, "a2").summary.summary == "talked about cats"

    sync_model = _GatedSummaryModel()
    sync_agent = _agent(sync_model, InMemoryDb())
    await asyncio.to_thread(sync_agent.run, "cats", session_id="a3")
    assert sync_model.started.wait(WAIT_S)
    sync_model.gate.set()
    assert await sync_agent.await_session_summaries() is True
    assert _stored(sync_agent.db, "a3").summary.summary == "talked about cats"


def test_default_stays_inline_with_events():
    db = InMemoryDb()
    summary_model = _ReplyModel(SUMMARY_JSON)
    agent = _agent(summary_model, db, background=False)
    assert agent.session_summary_in_background is False
    events = list(agent.run("cats", session_id="d1", stream=True, stream_events=True))
    assert any(isinstance(e, SessionSummaryStartedEvent) for e in events)
    assert any(isinstance(e, SessionSummaryCompletedEvent) for e in events)
    assert _stored(db, "d1").summary.summary == "talked about cats"
    assert agent.wait_for_session_summaries() is True


class _ToolThenAnswerModel(_ReplyModel):
    """First asks for a tool that needs confirmation, then answers."""

    def __init__(self):
        super().__init__("deleted")
        self.calls = 0

    def _turn(self) -> ModelResponse:
        self.calls += 1
        if self.calls == 1:
            r = ModelResponse(role="assistant")
            r.tool_calls = [
                {
                    "id": "call-del",
                    "type": "function",
                    "function": {"name": "delete_file", "arguments": '{"path": "a"}'},
                }
            ]
            return r
        return ModelResponse(role="assistant", content="deleted")

    def invoke(self, *a, **k):
        return self._turn()

    async def ainvoke(self, *a, **k):
        return self._turn()


@tool(requires_confirmation=True)
def delete_file(path: str) -> str:
    """Delete a file."""
    return f"Deleted {path}"


def _hitl_agent(summary_model: Model, db: InMemoryDb) -> Agent:
    return Agent(
        model=_ToolThenAnswerModel(),
        tools=[delete_file],
        db=db,
        enable_session_summaries=True,
        session_summary_manager=SessionSummaryManager(model=summary_model),
        session_summary_in_background=True,
        telemetry=False,
    )


def test_continue_run_creates_the_summary_in_the_background():
    db = InMemoryDb()
    summary_model = _GatedSummaryModel()
    agent = _hitl_agent(summary_model, db)
    paused = agent.run("delete a", session_id="h1")
    assert paused.status == RunStatus.paused
    for requirement in paused.active_requirements:
        requirement.confirm()
    done = agent.continue_run(run_response=paused, session_id="h1")
    assert done.status == RunStatus.completed
    assert summary_model.started.wait(WAIT_S)
    assert _stored(db, "h1").summary is None

    summary_model.gate.set()
    assert agent.wait_for_session_summaries() is True
    assert _stored(db, "h1").summary.summary == "talked about cats"


async def test_acontinue_run_creates_the_summary_in_the_background():
    db = InMemoryDb()
    summary_model = _GatedSummaryModel()
    summary_model.agate = asyncio.Event()
    agent = _hitl_agent(summary_model, db)
    paused = await agent.arun("delete a", session_id="h2")
    assert paused.status == RunStatus.paused
    for requirement in paused.active_requirements:
        requirement.confirm()
    done = await agent.acontinue_run(run_response=paused, session_id="h2")
    assert done.status == RunStatus.completed
    assert _stored(db, "h2").summary is None
    assert await agent.await_session_summaries(timeout=0.05) is False

    summary_model.agate.set()
    assert await agent.await_session_summaries() is True
    assert _stored(db, "h2").summary.summary == "talked about cats"
