"""Hidden tests: `ModelSettings['request_timeout']`, one framework-enforced deadline over one request to one model."""

from __future__ import annotations

import asyncio
import pickle
from collections.abc import AsyncGenerator, AsyncIterable, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import anyio
import pytest

from pydantic_ai import Agent, AgentStreamEvent, ModelMessage, ModelResponse, TextPart, capture_run_messages
from pydantic_ai import exceptions as exceptions_module
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.direct import model_request, model_request_stream
from pydantic_ai.exceptions import FallbackExceptionGroup, ModelAPIError
from pydantic_ai.messages import ModelRequest
from pydantic_ai.models import Model, ModelRequestContext, ModelRequestParameters, StreamedResponse
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings
from pydantic_ai.tools import RunContext

SHORT_TIMEOUT = 0.05
LONG_TIMEOUT = 10


@dataclass
class Clock:
    """The event loop's clock, which a test moves forward to make a deadline pass exactly when it wants."""

    offset: float = 0

    def advance(self, seconds: float = LONG_TIMEOUT) -> None:
        self.offset += seconds


@pytest.fixture
async def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    loop = asyncio.get_running_loop()
    real_time = loop.time
    monkeypatch.setattr(loop, 'time', lambda: real_time() + clock.offset)
    return clock


async def hang(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    await anyio.sleep_forever()
    raise AssertionError('unreachable')


async def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    return ModelResponse(parts=[TextPart('answer')])


async def stream_answer(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
    yield 'answer'


@dataclass
class StreamThatHangs:
    """Streams one chunk, then waits for the next one forever, recording whether the stream was torn down."""

    clock: Clock | None = None
    closed: bool = False

    async def __call__(self, messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        try:
            yield 'partial '
            if self.clock is not None:
                self.clock.advance()
            await anyio.sleep_forever()
            yield 'unreachable'
        finally:
            self.closed = True


async def test_an_expired_request_raises_model_request_timeout():
    from pydantic_ai import ModelRequestTimeout
    agent = Agent(FunctionModel(hang, model_name='slow'), model_settings={'request_timeout': SHORT_TIMEOUT})
    with pytest.raises(ModelRequestTimeout) as exc_info:
        await agent.run('hello')

    error = exc_info.value
    assert exceptions_module.ModelRequestTimeout is ModelRequestTimeout
    assert isinstance(error, ModelAPIError)
    assert error.model_name == 'slow'
    assert error.timeout == SHORT_TIMEOUT
    assert str(error) == "Request to model 'slow' timed out after 0.05 seconds"
    copy = pickle.loads(pickle.dumps(error))
    assert (type(copy), copy.model_name, copy.timeout, str(copy)) == (
        ModelRequestTimeout,
        'slow',
        SHORT_TIMEOUT,
        str(error),
    )

    # Set on the model itself, it applies too; a request that finishes in time is unaffected.
    with pytest.raises(ModelRequestTimeout):
        await Agent(FunctionModel(hang, settings={'request_timeout': SHORT_TIMEOUT})).run('hello')
    result = await Agent(FunctionModel(answer), model_settings={'request_timeout': LONG_TIMEOUT}).run('hello')
    assert result.output == 'answer'


async def test_a_capability_can_recover_from_a_request_timeout():
    from pydantic_ai import ModelRequestTimeout
    errors: list[Exception] = []

    class RecoverTimeout(AbstractCapability[Any]):
        async def on_model_request_error(
            self, ctx: RunContext[Any], *, request_context: ModelRequestContext, error: Exception
        ) -> ModelResponse:
            errors.append(error)
            return ModelResponse(parts=[TextPart('recovered')])

    agent = Agent(
        FunctionModel(hang), model_settings={'request_timeout': SHORT_TIMEOUT}, capabilities=[RecoverTimeout()]
    )
    result = await agent.run('hello')
    assert result.output == 'recovered'
    assert [type(error) for error in errors] == [ModelRequestTimeout]


async def test_an_outer_cancellation_is_not_a_request_timeout():
    from pydantic_ai import ModelRequestTimeout
    agent = Agent(FunctionModel(hang), model_settings={'request_timeout': LONG_TIMEOUT})
    with anyio.move_on_after(SHORT_TIMEOUT) as scope:
        await agent.run('hello')
    assert scope.cancelled_caught

    # And the setting is enforced by the framework: without it, nothing times out the hanging model.
    with anyio.move_on_after(SHORT_TIMEOUT * 4) as scope:
        await Agent(FunctionModel(hang)).run('hello')
    assert scope.cancelled_caught
    with pytest.raises(ModelRequestTimeout):
        await Agent(FunctionModel(hang)).run('hello', model_settings={'request_timeout': SHORT_TIMEOUT})


async def test_a_streamed_request_times_out_mid_stream(clock: Clock):
    from pydantic_ai import ModelRequestTimeout
    stream = StreamThatHangs(clock)
    agent = Agent(
        FunctionModel(stream_function=stream, model_name='slow'), model_settings={'request_timeout': LONG_TIMEOUT}
    )
    received: list[str] = []
    with capture_run_messages() as messages, pytest.raises(ModelRequestTimeout):
        async with agent.run_stream('hello') as result:
            async for text in result.stream_text(delta=True, debounce_by=None):
                received.append(text)

    assert received == ['partial ']
    assert stream.closed
    response = messages[-1]
    assert isinstance(response, ModelResponse)
    assert (response.parts, response.model_name, response.state) == ([TextPart(content='partial ')], 'slow', 'interrupted')


async def test_run_with_an_event_stream_handler_is_covered(clock: Clock):
    from pydantic_ai import ModelRequestTimeout
    stream = StreamThatHangs(clock)
    events: list[AgentStreamEvent] = []

    async def handler(ctx: RunContext[Any], stream_events: AsyncIterable[AgentStreamEvent]) -> None:
        async for event in stream_events:
            events.append(event)

    agent = Agent(FunctionModel(stream_function=stream), model_settings={'request_timeout': LONG_TIMEOUT})
    with pytest.raises(ModelRequestTimeout):
        await agent.run('hello', event_stream_handler=handler)
    assert stream.closed
    assert events


async def test_consumer_time_counts_until_the_last_chunk(clock: Clock):
    from pydantic_ai import ModelRequestTimeout
    async def two_chunks(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        yield 'one '
        yield 'two'

    slow_reader = Agent(FunctionModel(stream_function=two_chunks), model_settings={'request_timeout': SHORT_TIMEOUT})
    with pytest.raises(ModelRequestTimeout):
        async with slow_reader.run_stream('hello') as result:
            async for _ in result.stream_text(delta=True, debounce_by=None):
                await anyio.sleep(SHORT_TIMEOUT * 4)

    # Once the stream has been read through its last chunk, the consumer can take as long as it likes.
    agent = Agent(FunctionModel(stream_function=stream_answer), model_settings={'request_timeout': LONG_TIMEOUT})
    async with agent.run_stream('hello') as result:
        output = await result.get_output()
        clock.advance()
        await anyio.lowlevel.checkpoint()
    assert output == 'answer'


async def test_a_stream_deadline_starts_when_the_request_is_made():
    from pydantic_ai import ModelRequestTimeout
    agent = Agent(FunctionModel(stream_function=stream_answer), model_settings={'request_timeout': SHORT_TIMEOUT})
    with pytest.raises(ModelRequestTimeout):
        async with agent.iter('hello') as run:
            first_node = run.next_node
            assert Agent.is_user_prompt_node(first_node)
            node = await run.next(first_node)
            assert Agent.is_model_request_node(node)
            async with node.stream(run.ctx) as stream:
                await anyio.sleep(SHORT_TIMEOUT * 4)
                async for _ in stream:
                    pass


async def test_a_fallback_gives_each_model_a_fresh_deadline():
    timeout = 0.2
    for wrapped in (False, True):
        time_left: list[float] = []

        async def record_time_left(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            time_left.append(anyio.current_effective_deadline() - anyio.current_time())
            return ModelResponse(parts=[TextPart('fallback answer')])

        model: Model = FallbackModel(
            FunctionModel(hang, model_name='primary'), FunctionModel(record_time_left, model_name='fallback')
        )
        if wrapped:
            model = WrapperModel(model)
        result = await Agent(model, model_settings={'request_timeout': timeout}).run('hello')
        assert result.output == 'fallback answer', wrapped
        # The primary used up a whole `request_timeout` of its own; the fallback started with a fresh one.
        assert time_left[0] > timeout / 2, wrapped


async def test_a_fallback_times_out_each_model_on_its_own_settings():
    from pydantic_ai import ModelRequestTimeout
    every = FallbackModel(FunctionModel(hang, model_name='primary'), FunctionModel(hang, model_name='fallback'))
    with pytest.raises(FallbackExceptionGroup) as exc_info:
        await Agent(every, model_settings={'request_timeout': SHORT_TIMEOUT}).run('hello')
    assert [(type(e), e.model_name) for e in exc_info.value.exceptions if isinstance(e, ModelAPIError)] == [
        (ModelRequestTimeout, 'primary'),
        (ModelRequestTimeout, 'fallback'),
    ]

    own = FallbackModel(
        FunctionModel(hang, model_name='primary', settings={'request_timeout': SHORT_TIMEOUT}),
        FunctionModel(answer, model_name='fallback'),
    )
    assert (await Agent(own).run('hello')).output == 'answer'

    inner = FallbackModel(
        FunctionModel(hang, model_name='inner-primary', settings={'request_timeout': SHORT_TIMEOUT}),
        FunctionModel(answer, model_name='inner'),
    )
    result = await Agent(FallbackModel(inner, FunctionModel(answer, model_name='outer'))).run('hello')
    response = result.all_messages()[-1]
    assert isinstance(response, ModelResponse) and response.model_name == 'inner'


async def test_a_fallback_moves_on_when_opening_a_stream_times_out(clock: Clock):
    from pydantic_ai import ModelRequestTimeout
    async def never_opens(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        await anyio.sleep_forever()
        yield 'unreachable'

    model = FallbackModel(
        FunctionModel(stream_function=never_opens, model_name='primary', settings={'request_timeout': SHORT_TIMEOUT}),
        FunctionModel(stream_function=stream_answer, model_name='fallback'),
    )
    async with Agent(model).run_stream('hello') as result:
        output = await result.get_output()
    assert output == 'answer'
    response = result.all_messages()[-1]
    assert isinstance(response, ModelResponse) and response.model_name == 'fallback'

    # Once a model's stream is open there is no falling back, and its own deadline still covers reading it.
    stream = StreamThatHangs(clock)
    opened = FallbackModel(
        FunctionModel(stream_function=stream, model_name='primary'),
        FunctionModel(stream_function=stream_answer, model_name='fallback'),
    )
    with pytest.raises(ModelRequestTimeout) as exc_info:
        async with Agent(opened, model_settings={'request_timeout': LONG_TIMEOUT}).run_stream('hello') as result:
            await result.get_output()
    assert exc_info.value.model_name == 'primary'
    assert stream.closed


class PollsForever(Model):
    """A background job that is still running at every poll; once a poll is cancelled, the model is unavailable."""

    poll_time = SHORT_TIMEOUT / 5

    def __init__(self) -> None:
        super().__init__()
        self.cancelled = False
        self.polls = 0

    @property
    def model_name(self) -> str:
        return 'polls-forever'

    @property
    def system(self) -> str:
        return 'test'

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        if self.cancelled:
            raise ModelAPIError(self.model_name, 'unavailable')
        self.polls += 1
        try:
            await anyio.sleep(self.poll_time)
        except anyio.get_cancelled_exc_class():
            self.cancelled = True
            raise
        return ModelResponse(
            parts=[TextPart('working')], model_name=self.model_name, provider_response_id='job', state='suspended'
        )


class PausesOnce(Model):
    """Pauses its response once, then completes it."""

    @property
    def model_name(self) -> str:
        return 'pauses-once'

    @property
    def system(self) -> str:
        return 'test'

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        last = messages[-1]
        state = 'complete' if isinstance(last, ModelResponse) and last.state == 'suspended' else 'suspended'
        return ModelResponse(parts=[TextPart(state)], model_name=self.model_name, state=state)


async def test_the_picked_models_deadline_carries_across_continuations():
    job = PollsForever()
    model = FallbackModel(job, FunctionModel(answer, model_name='fallback'))
    result = await Agent(model, model_settings={'request_timeout': SHORT_TIMEOUT}).run('hello')

    assert result.output == 'answer'
    assert job.cancelled
    response = result.all_messages()[-1]
    assert isinstance(response, ModelResponse) and response.model_name == 'fallback'
    assert all('request_deadline' not in str(message.metadata) for message in result.all_messages())


async def test_a_carried_deadline_is_not_kept_in_history():
    model = FallbackModel(PausesOnce(), FunctionModel(answer, model_name='fallback'))
    messages = (await Agent(model, model_settings={'request_timeout': LONG_TIMEOUT}).run('hello')).all_messages()
    response = messages[-1]
    assert isinstance(response, ModelResponse)
    assert (response.state, response.metadata) == ('complete', {'__pydantic_ai__': {'fallback_model_id': 'test:pauses-once'}})


async def test_a_resumed_continuation_gets_a_fresh_deadline():
    async def answer_after_a_checkpoint(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        await anyio.lowlevel.checkpoint()
        return ModelResponse(parts=[TextPart('answer')])

    pinned = FunctionModel(answer_after_a_checkpoint, model_name='pinned')
    suspended = ModelResponse(
        parts=[TextPart('working')],
        model_name='pinned',
        provider_response_id='job',
        state='suspended',
        metadata={
            '__pydantic_ai__': {'fallback_model_id': pinned.model_id, 'request_deadline': '2000-01-01T00:00:00+00:00'}
        },
    )
    model = FallbackModel(pinned, FunctionModel(answer, model_name='fallback'))
    agent = Agent(model, model_settings={'request_timeout': LONG_TIMEOUT})
    result = await agent.run(message_history=[ModelRequest.user_text_prompt('hello'), suspended])
    response = result.all_messages()[-1]
    assert isinstance(response, ModelResponse)
    assert response.model_name == 'pinned'


async def test_no_tasks_leak_after_a_timeout():
    from pydantic_ai import ModelRequestTimeout
    stream = StreamThatHangs()
    agent = Agent(FunctionModel(hang, stream_function=stream), model_settings={'request_timeout': SHORT_TIMEOUT})
    tasks_before = asyncio.all_tasks()
    with pytest.raises(ModelRequestTimeout):
        await agent.run('hello')
    with pytest.raises(ModelRequestTimeout):
        async with agent.run_stream('hello') as result:
            await result.get_output()
    assert asyncio.all_tasks() == tasks_before


async def test_the_direct_api_applies_the_deadline():
    from pydantic_ai import ModelRequestTimeout
    messages: list[ModelMessage] = [ModelRequest.user_text_prompt('hello')]
    with pytest.raises(ModelRequestTimeout):
        await model_request(FunctionModel(hang), messages, model_settings={'request_timeout': SHORT_TIMEOUT})
    response = await model_request(FunctionModel(answer), messages, model_settings={'request_timeout': LONG_TIMEOUT})
    assert response.parts == [TextPart('answer')]

    stream = StreamThatHangs()
    settings: ModelSettings = {'request_timeout': SHORT_TIMEOUT}
    with pytest.raises(ModelRequestTimeout):
        async with model_request_stream(FunctionModel(stream_function=stream), messages, model_settings=settings) as sr:
            async for _ in sr:
                pass
    assert stream.closed

    async with model_request_stream(FunctionModel(stream_function=stream_answer), messages) as sr:
        events = [event async for event in sr]
    assert events


class _StreamingFunctionModel(FunctionModel):
    """A `FunctionModel` whose stream is opened here, to check the stream is not consumed under a held scope."""

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[Any] | None = None,
    ) -> AsyncGenerator[StreamedResponse]:
        async with super().request_stream(messages, model_settings, model_request_parameters, run_context) as stream:
            yield stream


async def test_a_stream_can_be_consumed_from_another_task():
    messages: list[ModelMessage] = [ModelRequest.user_text_prompt('hello')]
    settings: ModelSettings = {'request_timeout': LONG_TIMEOUT}
    model = _StreamingFunctionModel(stream_function=stream_answer)
    async with model_request_stream(model, messages, model_settings=settings) as sr:
        seen: list[object] = []

        async def consume() -> None:
            async for event in sr:
                seen.append(event)

        async with anyio.create_task_group() as tg:
            tg.start_soon(consume)
    assert seen
