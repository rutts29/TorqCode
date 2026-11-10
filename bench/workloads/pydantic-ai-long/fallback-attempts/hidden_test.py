"""Hidden tests: failed `FallbackModel` attempts are recorded, and rejected responses count towards the run's usage."""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from pydantic_ai import Agent
from pydantic_ai import messages as messages_module
from pydantic_ai.capabilities.instrumentation import Instrumentation
from pydantic_ai.exceptions import FallbackExceptionGroup, ModelHTTPError, UsageLimitExceeded
from pydantic_ai.messages import ModelMessage, ModelMessagesTypeAdapter, ModelResponse, TextPart
from pydantic_ai.models import CompletedStreamedResponse, ModelRequestParameters, StreamedResponse
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.instrumented import InstrumentationSettings
from pydantic_ai.settings import ModelSettings
from pydantic_ai.tools import RunContext
from pydantic_ai.usage import RequestUsage, RunUsage, UsageLimits

HTTP_ERROR = "ModelHTTPError: status_code: 500, model_name: test-function-model, body: {'error': 'test error'}"


def success_response(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
    return ModelResponse(parts=[TextPart('success')])


def failure_response(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
    raise ModelHTTPError(status_code=500, model_name='test-function-model', body={'error': 'test error'})


async def failure_response_stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
    raise ModelHTTPError(status_code=500, model_name='test-function-model', body={'error': 'test error'})
    yield 'never'  # pragma: no cover


async def success_response_stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
    yield 'hello '
    yield 'world'


def _last_response(messages: list[ModelMessage]) -> ModelResponse:
    response = messages[-1]
    assert isinstance(response, ModelResponse)
    return response


def test_an_error_is_recorded_on_the_response_that_answered():
    from pydantic_ai import ModelRequestAttempt
    result = Agent(FallbackModel(FunctionModel(failure_response), FunctionModel(success_response))).run_sync('hello')
    assert result.output == 'success'
    response = _last_response(result.all_messages())
    assert response.failed_attempts is not None and len(response.failed_attempts) == 1
    attempt = response.failed_attempts[0]
    assert isinstance(attempt, ModelRequestAttempt)
    assert messages_module.ModelRequestAttempt is ModelRequestAttempt
    assert attempt.model_name == 'function:failure_response:'
    assert attempt.provider_name == 'function'
    assert attempt.outcome == 'error'
    assert attempt.error == HTTP_ERROR
    assert attempt.usage is None
    assert isinstance(attempt.timestamp, datetime) and attempt.timestamp.tzinfo is not None
    assert isinstance(attempt.duration, timedelta) and attempt.duration >= timedelta(0)
    # The answering response is otherwise unchanged, and a run without a fallback records nothing.
    assert response.parts == [TextPart(content='success')]
    plain = Agent(FunctionModel(success_response)).run_sync('hello')
    assert _last_response(plain.all_messages()).failed_attempts is None


def test_the_attempt_record_is_a_frozen_keyword_only_dataclass():
    from pydantic_ai import ModelRequestAttempt
    attempt = ModelRequestAttempt(
        model_name='m', outcome='rejected', timestamp=datetime(2026, 1, 1), duration=timedelta(seconds=1)
    )
    assert (attempt.provider_name, attempt.error, attempt.usage) == (None, None, None)
    with pytest.raises(Exception):
        attempt.model_name = 'other'  # type: ignore[misc]
    with pytest.raises(TypeError):
        ModelRequestAttempt('m', None, 'error', None, datetime(2026, 1, 1), timedelta(0))  # type: ignore[misc]
    # An error whose message is empty is described by its type alone.

    class Silent(Exception):
        pass

    def silent(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        raise Silent()

    model = FallbackModel(FunctionModel(silent, model_name='silent'), FunctionModel(success_response), fallback_on=Silent)
    result = Agent(model).run_sync('hello')
    assert [a.error for a in _last_response(result.all_messages()).failed_attempts or []] == ['Silent']


async def test_a_rejected_response_is_billed_on_its_own_attempt():
    def reject_primary(response: ModelResponse) -> bool:
        return response.model_name == 'gpt-4o-mini'

    def primary(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[TextPart('rejected')], usage=RequestUsage(input_tokens=100, output_tokens=10, cost=Decimal('0.001'))
        )

    def fallback(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[TextPart('accepted')], usage=RequestUsage(input_tokens=20, output_tokens=2, cost=Decimal('0.002'))
        )

    model = FallbackModel(
        FunctionModel(primary, model_name='gpt-4o-mini'),
        FunctionModel(fallback, model_name='gpt-4o'),
        fallback_on=reject_primary,
    )
    result = await Agent(model).run('test')
    assert result.usage == RunUsage(cost=Decimal('0.003'), input_tokens=120, output_tokens=12, requests=1)
    response = _last_response(result.all_messages())
    # The answering response's usage is its own: the rejected cost is not folded into it.
    assert response.usage == RequestUsage(input_tokens=20, output_tokens=2, cost=Decimal('0.002'))
    attempts = response.failed_attempts or []
    assert [(a.model_name, a.provider_name, a.outcome, a.error, a.usage) for a in attempts] == [
        (
            'gpt-4o-mini',
            'function',
            'rejected',
            None,
            RequestUsage(input_tokens=100, output_tokens=10, cost=Decimal('0.001')),
        )
    ]
    # The rejected response's parts never reach history.
    assert [m.parts for m in result.all_messages() if isinstance(m, ModelResponse)] == [[TextPart('accepted')]]


async def test_when_every_model_fails_rejected_usage_still_counts():
    def reject_all(response: ModelResponse) -> bool:
        return True

    def respond(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[TextPart('rejected')], usage=RequestUsage(input_tokens=100, output_tokens=10, cost=Decimal('0.001'))
        )

    model = FallbackModel(
        FunctionModel(failure_response, model_name='failing'),
        FunctionModel(respond, model_name='rejected'),
        fallback_on=[ModelHTTPError, reject_all],
    )
    usage = RunUsage()
    with pytest.raises(FallbackExceptionGroup) as exc_info:
        await Agent(model).run('test', usage=usage)

    assert usage == RunUsage(cost=Decimal('0.001'), input_tokens=100, output_tokens=10)
    attempts = exc_info.value.attempts
    assert [(a.model_name, a.provider_name, a.outcome, a.error, a.usage) for a in attempts] == [
        ('failing', 'function', 'error', HTTP_ERROR, None),
        (
            'rejected',
            'function',
            'rejected',
            None,
            RequestUsage(input_tokens=100, output_tokens=10, cost=Decimal('0.001')),
        ),
    ]


async def test_rejected_usage_counts_towards_token_limits():
    def respond(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart('response')], usage=RequestUsage(input_tokens=60))

    def reject_primary(response: ModelResponse) -> bool:
        return response.model_name == 'primary'

    def reject_all(response: ModelResponse) -> bool:
        return True

    one_rejected = FallbackModel(
        FunctionModel(respond, model_name='primary'),
        FunctionModel(respond, model_name='fallback'),
        fallback_on=reject_primary,
    )
    with pytest.raises(UsageLimitExceeded, match=r'Exceeded the input_tokens_limit of 100 \(input_tokens=120\)'):
        await Agent(one_rejected).run('test', usage_limits=UsageLimits(input_tokens_limit=100))

    # When every model's response is rejected, the limit is what stops the run, caused by the group.
    all_rejected = FallbackModel(
        FunctionModel(respond, model_name='primary'),
        FunctionModel(respond, model_name='fallback'),
        fallback_on=reject_all,
    )
    with pytest.raises(
        UsageLimitExceeded, match=r'Exceeded the input_tokens_limit of 100 \(input_tokens=120\)'
    ) as exc_info:
        await Agent(all_rejected).run('test', usage_limits=UsageLimits(input_tokens_limit=100))
    assert isinstance(exc_info.value.__cause__, FallbackExceptionGroup)

    # A rejected attempt is not a request the agent acted on.
    result = await Agent(one_rejected).run('test', usage_limits=UsageLimits(request_limit=1))
    assert result.usage.requests == 1
    assert result.usage.input_tokens == 120


async def test_rejected_cost_counts_before_a_continuation():
    backup_calls = 0

    def rejected(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart('rejected')], usage=RequestUsage(cost=Decimal('0.02')))

    def backup(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        nonlocal backup_calls
        backup_calls += 1
        return ModelResponse(parts=[TextPart('paused')], usage=RequestUsage(cost=Decimal('0.001')), state='suspended')

    def reject_primary(response: ModelResponse) -> bool:
        return response.model_name == 'primary'

    model = FallbackModel(
        FunctionModel(rejected, model_name='primary'),
        FunctionModel(backup, model_name='backup'),
        fallback_on=reject_primary,
    )
    with pytest.raises(UsageLimitExceeded, match='cost_limit'):
        await Agent(model).run('test', usage_limits=UsageLimits(cost_limit=Decimal('0.01')))
    assert backup_calls == 1

    # Without a limit the turn completes, and the rejected response is billed on its own attempt.
    calls = 0

    def pausing(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        nonlocal calls
        calls += 1
        state = 'suspended' if calls == 1 else 'complete'
        return ModelResponse(parts=[TextPart(state)], usage=RequestUsage(cost=Decimal('0.001')), state=state)

    model = FallbackModel(
        FunctionModel(rejected, model_name='primary'),
        FunctionModel(pausing, model_name='backup'),
        fallback_on=reject_primary,
    )
    result = await Agent(model).run('test')
    response = result.all_messages()[-1]
    assert isinstance(response, ModelResponse)
    attempts = response.failed_attempts or []
    assert [(a.model_name, a.outcome, a.usage.cost if a.usage else None) for a in attempts] == [
        ('primary', 'rejected', Decimal('0.02'))
    ]
    assert result.usage.cost == Decimal('0.022')


async def test_attempts_survive_a_continuation():
    calls = 0

    def pausing(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        nonlocal calls
        calls += 1
        if calls == 1:
            return ModelResponse(parts=[TextPart('paused ')], state='suspended')
        return ModelResponse(parts=[TextPart('done')])

    model = FallbackModel(FunctionModel(failure_response, model_name='failing'), FunctionModel(pausing))
    result = await Agent(model).run('test')
    assert result.output == 'paused done'
    attempts = _last_response(result.all_messages()).failed_attempts or []
    assert [(a.model_name, a.outcome, a.error) for a in attempts] == [('failing', 'error', HTTP_ERROR)]


async def test_a_nested_fallback_keeps_the_inner_attempts():
    def respond(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart('response')], usage=RequestUsage(input_tokens=10))

    def reject_inner_a(response: ModelResponse) -> bool:
        return response.model_name == 'inner_a'

    def reject_inner(response: ModelResponse) -> bool:
        return response.model_name in ('inner_a', 'inner_b')

    expected = {
        'answered': ([('inner_a', 'rejected'), ('inner_b', 'rejected')], 30),
        'failed': ([('inner_a', 'rejected'), ('inner_b', 'error'), ('fallback:inner_a,inner_b', 'error')], 20),
    }
    for inner_outcome, (want_attempts, want_tokens) in expected.items():
        inner = FallbackModel(
            FunctionModel(respond, model_name='inner_a'),
            FunctionModel(respond if inner_outcome == 'answered' else failure_response, model_name='inner_b'),
            fallback_on=[ModelHTTPError, reject_inner_a],
        )
        outer = FallbackModel(
            inner, FunctionModel(respond, model_name='outer'), fallback_on=[FallbackExceptionGroup, reject_inner]
        )
        result = await Agent(outer).run('test')
        attempts = [(a.model_name, a.outcome) for a in result.response.failed_attempts or []]
        assert (attempts, result.usage.input_tokens) == (want_attempts, want_tokens), inner_outcome


class _CompletedStreamModel(FunctionModel):
    """A model whose stream is a response it already has."""

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[Any] | None = None,
    ) -> AsyncGenerator[StreamedResponse]:
        response = await self.request(messages, model_settings, model_request_parameters)
        yield CompletedStreamedResponse(response, model_request_parameters=model_request_parameters)


async def test_a_streamed_answer_carries_the_attempts():
    model = FallbackModel(
        FunctionModel(stream_function=failure_response_stream, model_name='failing-stream'),
        FunctionModel(stream_function=success_response_stream),
    )
    async with Agent(model).run_stream('test') as result:
        assert await result.get_output() == 'hello world'
    attempts = _last_response(result.all_messages()).failed_attempts or []
    assert [(a.model_name, a.outcome, a.error) for a in attempts] == [('failing-stream', 'error', HTTP_ERROR)]

    completed = FallbackModel(
        FunctionModel(stream_function=failure_response_stream, model_name='failing-stream'),
        _CompletedStreamModel(success_response, model_name='completed'),
    )
    async with Agent(completed).run_stream('test') as result:
        assert await result.get_output() == 'success'
    attempts = _last_response(result.all_messages()).failed_attempts or []
    assert [(a.model_name, a.outcome) for a in attempts] == [('failing-stream', 'error')]


async def test_attempts_round_trip_through_message_history():
    def reject_primary(response: ModelResponse) -> bool:
        return response.model_name == 'primary'

    def respond(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[TextPart('response')], usage=RequestUsage(input_tokens=10, output_tokens=1, cost=Decimal('0.001'))
        )

    model = FallbackModel(
        FunctionModel(failure_response, model_name='failing'),
        FunctionModel(respond, model_name='primary'),
        FunctionModel(respond, model_name='fallback'),
        fallback_on=[ModelHTTPError, reject_primary],
    )
    messages = (await Agent(model).run('test')).all_messages()
    dumped = ModelMessagesTypeAdapter.dump_json(messages)
    assert b'failed_attempts' in dumped
    loaded = ModelMessagesTypeAdapter.validate_json(dumped)
    assert loaded == messages
    response = _last_response(loaded)
    assert [(a.outcome, a.usage) for a in response.failed_attempts or []] == [
        ('error', None),
        ('rejected', RequestUsage(input_tokens=10, output_tokens=1, cost=Decimal('0.001'))),
    ]


def test_each_failed_attempt_gets_an_error_span(capfire: Any):
    def reject(response: ModelResponse) -> bool:
        return response.text == 'reject'

    def rejected(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart('reject')], usage=RequestUsage(input_tokens=100, output_tokens=10))

    agent = Agent(
        FallbackModel(
            FunctionModel(failure_response, model_name='failing'),
            FunctionModel(rejected, model_name='rejecting'),
            FunctionModel(success_response),
            fallback_on=[ModelHTTPError, reject],
        ),
        capabilities=[Instrumentation(settings=InstrumentationSettings(include_content=False))],
    )
    assert agent.run_sync('hello').output == 'success'

    spans = capfire.exporter.exported_spans_as_dict()
    by_name = {span['name']: span for span in spans}
    chat = by_name['chat function:success_response:']
    failing = by_name['model request attempt failing']
    rejecting = by_name['model request attempt rejecting']
    for span in (failing, rejecting):
        assert span['parent'] is not None and span['parent']['span_id'] == chat['context']['span_id']
    assert failing['attributes']['pydantic_ai.model_request.attempt'] == 0
    assert rejecting['attributes']['pydantic_ai.model_request.attempt'] == 1
    assert rejecting['attributes']['gen_ai.usage.input_tokens'] == 100
    # Without content, the error's message (which can echo the request) is not recorded.
    assert 'test error' not in repr(failing)
    assert 'ModelHTTPError' in repr(failing)
