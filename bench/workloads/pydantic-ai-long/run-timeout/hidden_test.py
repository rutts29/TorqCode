"""Hidden tests: a whole agent run bounded by `timeout=`, `RunTimedOut`, `RunContext.deadline` and inheritance."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import anyio
import pytest

from pydantic_ai import Agent, RunCancelled, RunContext
from pydantic_ai import exceptions as exceptions_module
from pydantic_ai.exceptions import UserError
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

# A run that blocks forever on a model, tool or stream is stopped by its real timer. Work that must get done first
# (the first chunks of a stream, a short run) gets seconds of margin, so a loaded machine can't fail a correct solution.
SHORT_TIMEOUT = 1.0
LONG_TIMEOUT = 60


async def _never_returns(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
    await asyncio.Event().wait()
    raise AssertionError('unreachable')


async def _never_finishes_streaming(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
    yield 'partial '
    yield 'output'
    await asyncio.Event().wait()
    raise AssertionError('unreachable')


def _call_slow_tool(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
    if any(isinstance(part, ToolReturnPart) for message in messages for part in message.parts):
        return ModelResponse(parts=[TextPart('done')])
    return ModelResponse(parts=[ToolCallPart('slow_tool', {}, tool_call_id='call_slow')])


def _slow_tool_agent() -> Agent[None, str]:
    agent = Agent(FunctionModel(_call_slow_tool))

    @agent.tool_plain
    async def slow_tool() -> str:
        await asyncio.Event().wait()
        raise AssertionError('unreachable')

    return agent


async def test_a_run_times_out_during_a_model_request():
    from pydantic_ai import RunTimedOut
    agent = Agent(FunctionModel(_never_returns))
    with pytest.raises(RunTimedOut) as exc_info:
        await agent.run('go', timeout=SHORT_TIMEOUT)

    exc = exc_info.value
    assert exceptions_module.RunTimedOut is RunTimedOut
    assert isinstance(exc, RunCancelled)
    assert isinstance(exc, TimeoutError)
    assert str(exc) == 'The agent run timed out.'
    [request] = exc.all_messages()
    assert isinstance(request, ModelRequest)
    assert isinstance(request.parts[0], UserPromptPart) and request.parts[0].content == 'go'


async def test_a_timeout_during_a_tool_call_keeps_resumable_state():
    from pydantic_ai import RunTimedOut
    agent = _slow_tool_agent()
    with pytest.raises(RunTimedOut) as exc_info:
        await agent.run('go', timeout=SHORT_TIMEOUT)

    messages = exc_info.value.all_messages()
    assert [type(m).__name__ for m in messages] == ['ModelRequest', 'ModelResponse', 'ModelRequest']
    response = messages[1]
    assert isinstance(response, ModelResponse)
    assert response.parts == [ToolCallPart(tool_name='slow_tool', args={}, tool_call_id='call_slow')]
    interrupted = messages[2]
    assert isinstance(interrupted, ModelRequest) and interrupted.state == 'interrupted'
    assert exc_info.value.usage.requests == 1

    # The partial run resumes like any cancelled run.
    result = await agent.run(message_history=messages)
    assert result.output == 'done'


async def test_a_timed_out_stream_keeps_its_partial_response():
    from pydantic_ai import RunTimedOut
    agent = Agent(FunctionModel(stream_function=_never_finishes_streaming))
    chunks: list[str] = []
    with pytest.raises(RunTimedOut) as exc_info:
        async with agent.run_stream('go', timeout=SHORT_TIMEOUT) as result:
            async for chunk in result.stream_text(delta=True, debounce_by=None):
                chunks.append(chunk)

    assert chunks == ['partial ', 'output']
    response = exc_info.value.all_messages()[-1]
    assert isinstance(response, ModelResponse)
    assert response.state == 'interrupted'
    assert response.parts == [TextPart(content='partial output')]

    with pytest.raises(RunTimedOut) as exc_info:
        async with agent.run_stream_events('go', timeout=SHORT_TIMEOUT) as events:
            async for _event in events:
                pass
    response = exc_info.value.all_messages()[-1]
    assert isinstance(response, ModelResponse) and response.state == 'interrupted'

    with pytest.raises(RunTimedOut):
        async with _slow_tool_agent().iter('go', timeout=SHORT_TIMEOUT) as agent_run:
            async for _node in agent_run:
                pass


def test_sync_entry_points_time_out():
    from pydantic_ai import RunTimedOut
    with pytest.raises(RunTimedOut):
        _slow_tool_agent().run_sync('go', timeout=SHORT_TIMEOUT)

    agent = Agent(FunctionModel(stream_function=_never_finishes_streaming))
    chunks: list[str] = []
    with pytest.raises(RunTimedOut):
        with agent.run_stream_sync('go', timeout=SHORT_TIMEOUT) as result:
            for chunk in result.stream_text(delta=True, debounce_by=None):
                chunks.append(chunk)
    assert chunks == ['partial ', 'output']


async def test_an_expired_deadline_stops_the_run_before_its_first_request():
    from pydantic_ai import RunTimedOut
    requests = 0

    def model_func(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        nonlocal requests
        requests += 1
        return ModelResponse(parts=[TextPart('done')])

    agent = Agent(FunctionModel(model_func))
    with pytest.raises(RunTimedOut) as exc_info:
        await agent.run('go', timeout=0)
    assert requests == 0
    assert exc_info.value.usage.requests == 0

    # A run that finishes in time is unaffected.
    result = await agent.run('go', timeout=LONG_TIMEOUT)
    assert result.output == 'done'
    assert requests == 1


async def test_the_deadline_and_remaining_time_are_on_the_run_context():
    seen: list[tuple[datetime | None, float | None]] = []
    agent = Agent(TestModel())

    @agent.tool
    def check_deadline(ctx: RunContext[None]) -> str:
        seen.append((ctx.deadline, ctx.remaining_time()))
        return 'ok'

    before = datetime.now(UTC)
    await agent.run('go', timeout=LONG_TIMEOUT)
    [(deadline, remaining)] = seen
    assert deadline is not None and deadline.tzinfo is not None
    assert deadline.utcoffset() == timedelta(0)
    assert before + timedelta(seconds=LONG_TIMEOUT) <= deadline <= datetime.now(UTC) + timedelta(seconds=LONG_TIMEOUT)
    assert remaining is not None and 0 < remaining <= LONG_TIMEOUT

    seen.clear()
    await agent.run('go')
    assert seen == [(None, None)]


def _recording_sub_agent(seen: list[datetime | None]) -> Agent[None, str]:
    sub_agent = Agent(TestModel())

    @sub_agent.tool
    def record(ctx: RunContext[None]) -> str:
        seen.append(ctx.deadline)
        return 'ok'

    return sub_agent


async def test_a_sub_agent_inherits_and_may_only_shorten_the_deadline():
    seen: list[datetime | None] = []
    parent_deadlines: list[datetime | None] = []
    sub_agent = _recording_sub_agent(seen)
    agent = Agent(TestModel())

    @agent.tool
    async def delegate(ctx: RunContext[None]) -> str:
        parent_deadlines.append(ctx.deadline)
        return (await sub_agent.run('sub')).output

    await agent.run('go', timeout=LONG_TIMEOUT)
    assert parent_deadlines[0] is not None
    assert seen == parent_deadlines

    seen.clear()
    await sub_agent.run('sub')
    assert seen == [None]

    def delegating(sub_timeout: float) -> Agent[None, str]:
        outer = Agent(TestModel())

        @outer.tool
        async def delegate(ctx: RunContext[None]) -> str:
            return (await sub_agent.run('sub', timeout=sub_timeout)).output

        return outer

    seen.clear()
    await delegating(LONG_TIMEOUT * 10).run('go', timeout=LONG_TIMEOUT)
    await delegating(LONG_TIMEOUT / 10).run('go', timeout=LONG_TIMEOUT)
    now = datetime.now(UTC)
    capped, shortened = seen
    assert capped is not None and capped <= now + timedelta(seconds=LONG_TIMEOUT)
    assert shortened is not None and shortened <= now + timedelta(seconds=LONG_TIMEOUT / 10)


async def test_a_sub_agent_times_out_with_the_inherited_deadline():
    from pydantic_ai import RunTimedOut
    sub_agent = _slow_tool_agent()
    agent = Agent(TestModel())

    @agent.tool
    async def delegate(ctx: RunContext[None]) -> str:
        return (await sub_agent.run('sub')).output

    with pytest.raises(RunTimedOut) as exc_info:
        await agent.run('go', timeout=SHORT_TIMEOUT)

    # The outer run reports its own history, not the sub-agent's.
    request, response, *_ = exc_info.value.all_messages()
    assert isinstance(request, ModelRequest)
    assert isinstance(request.parts[0], UserPromptPart) and request.parts[0].content == 'go'
    assert isinstance(response, ModelResponse)
    assert isinstance(response.parts[0], ToolCallPart) and response.parts[0].tool_name == 'delegate'


async def test_a_sub_agents_own_timeout_is_a_failed_tool_call():
    sub_agent = _slow_tool_agent()
    agent = Agent(TestModel())

    @agent.tool
    async def delegate(ctx: RunContext[None]) -> str:
        return (await sub_agent.run('sub', timeout=SHORT_TIMEOUT)).output

    result = await agent.run('go')
    tool_return = result.all_messages()[2].parts[0]
    assert isinstance(tool_return, ToolReturnPart)
    assert tool_return.tool_name == 'delegate'
    assert tool_return.content == 'The sub-agent run was cancelled: The agent run timed out.'
    assert tool_return.outcome == 'failed'


async def test_a_nested_timeout_reaching_the_run_edge_keeps_its_type():
    from pydantic_ai import RunTimedOut
    agent = Agent(TestModel())
    sub_agent = Agent(FunctionModel(_never_returns))

    with pytest.raises(RunTimedOut) as exc_info:
        async with agent.iter('go') as agent_run:
            async for _node in agent_run:
                await sub_agent.run('sub', timeout=SHORT_TIMEOUT)

    assert str(exc_info.value) == 'The agent run timed out in a nested run.'
    nested = exc_info.value.__cause__
    assert isinstance(nested, RunTimedOut)
    assert exc_info.value.run_id != nested.run_id
    assert exc_info.value.all_messages() == []
    assert len(nested.all_messages()) == 1


async def test_a_cancel_before_expiry_stays_a_plain_cancellation():
    from pydantic_ai import RunTimedOut
    agent = Agent(TestModel())

    @agent.tool
    async def cancel_run(ctx: RunContext[None]) -> str:
        ctx.cancel()
        await asyncio.sleep(SHORT_TIMEOUT * 3)
        raise AssertionError('unreachable')

    with pytest.raises(RunCancelled) as exc_info:
        await agent.run('go', timeout=SHORT_TIMEOUT)
    assert not isinstance(exc_info.value, RunTimedOut)


async def test_running_out_of_time_does_not_trigger_a_fallback():
    from pydantic_ai import RunTimedOut
    fallback_calls = 0

    def fallback_model_func(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        nonlocal fallback_calls
        fallback_calls += 1
        return ModelResponse(parts=[TextPart('fallback')])

    agent = Agent(FallbackModel(FunctionModel(_never_returns), FunctionModel(fallback_model_func)))
    with pytest.raises(RunTimedOut):
        await agent.run('go', timeout=SHORT_TIMEOUT)
    assert fallback_calls == 0


def _run_on_trio(fn: Any, *args: Any) -> Any:
    """Run `fn` under the Trio backend in a thread of its own, away from any loop the test runner has."""
    outcome: dict[str, Any] = {}

    def target() -> None:
        try:
            outcome['value'] = anyio.run(fn, *args, backend='trio')
        except BaseException as exc:
            outcome['error'] = exc

    thread = threading.Thread(target=target)
    thread.start()
    thread.join(30)
    if 'error' in outcome:
        raise outcome['error']
    return outcome['value']


def test_timeout_needs_the_asyncio_event_loop():
    requests = 0

    def model_func(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        nonlocal requests
        requests += 1
        return ModelResponse(parts=[TextPart('done')])

    agent = Agent(FunctionModel(model_func))

    async def run(timeout: float | None) -> str:
        return (await agent.run('go', timeout=timeout)).output

    for timeout in (0, LONG_TIMEOUT):
        with pytest.raises(UserError, match='`timeout=` requires the asyncio event loop'):
            _run_on_trio(run, timeout)
    assert requests == 0


async def test_a_task_outliving_a_timed_run_does_not_inherit_its_deadline():
    agent = Agent(TestModel())
    sub_agent = Agent(TestModel())
    run_finished = asyncio.Event()
    background: list[asyncio.Task[datetime | None]] = []
    seen: list[datetime | None] = []

    @sub_agent.tool
    def record(ctx: RunContext[None]) -> str:
        seen.append(ctx.deadline)
        return 'ok'

    async def later_untimed_run() -> datetime | None:
        await run_finished.wait()
        await sub_agent.run('later')
        return seen[-1]

    @agent.tool_plain
    async def spawn() -> str:
        background.append(asyncio.create_task(later_untimed_run()))
        return 'spawned'

    await agent.run('go', timeout=2.0)
    await asyncio.sleep(2.5)  # the finished run's deadline has passed
    run_finished.set()
    assert await background[0] is None
