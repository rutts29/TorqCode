"""Hidden tests for ModelFallbackMiddleware(fallback_on=...) and the fallback record."""

from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.errors import GraphInterrupt

from langchain.agents import create_agent
from langchain.agents.middleware import ModelFallbackMiddleware


class ScriptedModel(BaseChatModel):
    """Raises `error` if set, otherwise answers `text`. Counts its calls."""

    text: str = "ok"
    error: Any = None
    calls: int = 0

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        self.calls += 1
        if self.error is not None:
            raise self.error
        message = AIMessage(content=self.text, response_metadata={"origin": self.text})
        return ChatResult(generations=[ChatGeneration(message=message)])

    async def _agenerate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        return self._generate(messages)

    @property
    def _llm_type(self) -> str:
        return "scripted-fallback-test"


def run(primary, middleware, *, use_async=False):
    agent = create_agent(primary, [], middleware=[middleware])
    payload = {"messages": [HumanMessage("hi")]}
    if use_async:
        import asyncio

        return asyncio.run(agent.ainvoke(payload))["messages"]
    return agent.invoke(payload)["messages"]


def test_non_matching_error_propagates_without_trying_fallbacks():
    primary = ScriptedModel(error=ValueError("bad request"))
    backup = ScriptedModel(text="backup")
    middleware = ModelFallbackMiddleware(backup, fallback_on=(TimeoutError, ConnectionError))
    with pytest.raises(ValueError, match="bad request"):
        run(primary, middleware)
    assert primary.calls == 1
    assert backup.calls == 0

    primary = ScriptedModel(error=TimeoutError("slow"))
    backup = ScriptedModel(text="backup")
    middleware = ModelFallbackMiddleware(backup, fallback_on=(TimeoutError, ConnectionError))
    messages = run(primary, middleware)
    assert messages[-1].text == "backup"
    assert backup.calls == 1


def test_single_class_and_predicate_forms():
    primary = ScriptedModel(error=ConnectionError("refused"))
    backup = ScriptedModel(text="backup")
    middleware = ModelFallbackMiddleware(backup, fallback_on=ConnectionError)
    assert run(primary, middleware)[-1].text == "backup"

    seen = []

    def only_retryable(exc: Exception) -> bool:
        seen.append(exc)
        return "retryable" in str(exc)

    primary = ScriptedModel(error=RuntimeError("retryable glitch"))
    backup = ScriptedModel(text="backup")
    assert run(primary, ModelFallbackMiddleware(backup, fallback_on=only_retryable))[-1].text == "backup"
    assert [str(e) for e in seen] == ["retryable glitch"]

    primary = ScriptedModel(error=RuntimeError("fatal"))
    backup = ScriptedModel(text="backup")
    with pytest.raises(RuntimeError, match="fatal"):
        run(primary, ModelFallbackMiddleware(backup, fallback_on=only_retryable))
    assert backup.calls == 0


def test_fallback_error_that_does_not_match_stops_the_chain():
    primary = ScriptedModel(error=TimeoutError("slow"))
    first = ScriptedModel(error=PermissionError("policy"))
    second = ScriptedModel(text="second")
    middleware = ModelFallbackMiddleware(first, second, fallback_on=TimeoutError)
    with pytest.raises(PermissionError, match="policy"):
        run(primary, middleware)
    assert first.calls == 1
    assert second.calls == 0


def test_record_lists_every_failed_attempt():
    primary = ScriptedModel(error=TimeoutError("primary timed out"))
    first = ScriptedModel(error=ConnectionError("refused"))
    second = ScriptedModel(text="second")
    middleware = ModelFallbackMiddleware(first, second, fallback_on=(TimeoutError, ConnectionError))
    last = run(primary, middleware)[-1]
    assert isinstance(last, AIMessage)
    assert last.text == "second"
    assert last.response_metadata.get("model_fallback") == {
        "attempt": 2,
        "failures": [
            {"attempt": 0, "error": "TimeoutError", "message": "primary timed out"},
            {"attempt": 1, "error": "ConnectionError", "message": "refused"},
        ],
    }
    assert last.response_metadata["origin"] == "second"


def test_record_with_default_fallback_on_and_absent_when_primary_answers():
    primary = ScriptedModel(error=KeyError("k"))
    backup = ScriptedModel(text="backup")
    last = run(primary, ModelFallbackMiddleware(backup))[-1]
    assert last.text == "backup"
    assert last.response_metadata.get("model_fallback") == {
        "attempt": 1,
        "failures": [{"attempt": 0, "error": "KeyError", "message": str(KeyError("k"))}],
    }

    primary = ScriptedModel(text="primary")
    backup = ScriptedModel(text="backup")
    middleware = ModelFallbackMiddleware(backup, fallback_on=TimeoutError)
    last = run(primary, middleware)[-1]
    assert last.text == "primary"
    assert "model_fallback" not in last.response_metadata
    assert backup.calls == 0


def test_async_path_matches_sync():
    primary = ScriptedModel(error=TimeoutError("slow"))
    backup = ScriptedModel(text="backup")
    middleware = ModelFallbackMiddleware(backup, fallback_on=TimeoutError)
    last = run(primary, middleware, use_async=True)[-1]
    assert last.text == "backup"
    assert last.response_metadata.get("model_fallback") == {
        "attempt": 1,
        "failures": [{"attempt": 0, "error": "TimeoutError", "message": "slow"}],
    }

    primary = ScriptedModel(error=ValueError("bad"))
    backup = ScriptedModel(text="backup")
    middleware = ModelFallbackMiddleware(backup, fallback_on=TimeoutError)
    with pytest.raises(ValueError, match="bad"):
        run(primary, middleware, use_async=True)
    assert backup.calls == 0


def test_invalid_fallback_on_is_rejected():
    backup = ScriptedModel(text="backup")
    middleware = ModelFallbackMiddleware(backup, fallback_on=(TimeoutError,))
    assert isinstance(middleware, ModelFallbackMiddleware)
    for bad in [(), (TimeoutError, "nope"), (int,), 42, "TimeoutError"]:
        with pytest.raises(TypeError):
            ModelFallbackMiddleware(backup, fallback_on=bad)


def test_interrupts_are_never_passed_to_fallback_on():
    seen = []

    def record(exc: Exception) -> bool:
        seen.append(exc)
        return True

    primary = ScriptedModel(error=GraphInterrupt(()))
    backup = ScriptedModel(text="backup")
    middleware = ModelFallbackMiddleware(backup, fallback_on=record)
    primary_two = ScriptedModel(error=TimeoutError("slow"))
    assert run(primary_two, middleware)[-1].text == "backup"
    assert len(seen) == 1
    try:
        run(primary, middleware)
    except GraphInterrupt:
        pass
    assert len(seen) == 1
    assert backup.calls == 1
