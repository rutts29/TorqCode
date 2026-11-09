"""Hidden tests for ClearThinkingEdit, written from the task's prompt."""

from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from langchain.agents import create_agent


def big(_messages):
    return 10**9


def small(_messages):
    return 0


def thinking_ai(n: int, *, tool: bool = False) -> AIMessage:
    content = [
        {"type": "thinking", "thinking": f"long thoughts {n}", "signature": f"sig{n}"},
        {"type": "text", "text": f"answer {n}"},
    ]
    tool_calls = [{"name": "lookup", "args": {"q": str(n)}, "id": f"call{n}"}] if tool else []
    return AIMessage(
        content=content,
        id=f"ai{n}",
        tool_calls=tool_calls,
        response_metadata={"model_name": "m"},
    )


def conversation() -> list:
    return [
        HumanMessage("q", id="h0"),
        thinking_ai(1, tool=True),
        ToolMessage("result 1", tool_call_id="call1", id="t1"),
        thinking_ai(2, tool=True),
        ToolMessage("result 2", tool_call_id="call2", id="t2"),
        thinking_ai(3),
    ]


def test_clears_older_ai_messages_and_keeps_the_last():
    from langchain.agents.middleware import ClearThinkingEdit

    messages = conversation()
    ClearThinkingEdit(trigger=100, keep=1).apply(messages, count_tokens=big)

    for idx, n in [(1, 1), (3, 2)]:
        msg = messages[idx]
        assert isinstance(msg, AIMessage)
        assert msg.content == [{"type": "text", "text": f"answer {n}"}]
        assert msg.id == f"ai{n}"
        assert msg.tool_calls[0]["id"] == f"call{n}"
        assert msg.response_metadata["context_editing"] == {"cleared_thinking": True}
        assert msg.response_metadata["model_name"] == "m"
    last = messages[5]
    assert last.content[0]["type"] == "thinking"
    assert "context_editing" not in last.response_metadata
    assert messages[2].content == "result 1"
    assert messages[0].content == "q"


def test_below_trigger_nothing_changes_and_keep_zero_clears_all():
    from langchain.agents.middleware import ClearThinkingEdit

    messages = conversation()
    before = [m.model_copy(deep=True) for m in messages]
    ClearThinkingEdit(trigger=100, keep=0).apply(messages, count_tokens=small)
    assert messages == before

    ClearThinkingEdit(trigger=100, keep=0).apply(messages, count_tokens=big)
    for idx in (1, 3, 5):
        assert all(b.get("type") != "thinking" for b in messages[idx].content)
        assert messages[idx].response_metadata["context_editing"]["cleared_thinking"] is True

    messages = conversation()
    ClearThinkingEdit(trigger=100, keep=2).apply(messages, count_tokens=big)
    assert messages[1].response_metadata["context_editing"] == {"cleared_thinking": True}
    assert messages[3].content[0]["type"] == "thinking"
    assert messages[5].content[0]["type"] == "thinking"


def test_all_reasoning_block_kinds_and_additional_kwargs():
    from langchain.agents.middleware import ClearThinkingEdit

    old = AIMessage(
        content=[
            {"type": "reasoning", "reasoning": "r"},
            "plain string block",
            {"type": "redacted_thinking", "data": "xyz"},
            {"type": "tool_use", "id": "c9", "name": "lookup", "input": {}},
        ],
        additional_kwargs={"reasoning_content": "rc", "reasoning": {"x": 1}, "keep_me": 1},
        id="old",
    )
    only_thinking = AIMessage(content=[{"type": "thinking", "thinking": "t"}], id="only")
    kwargs_only = AIMessage(content="text stays", additional_kwargs={"reasoning_content": "rc"}, id="kw")
    no_reasoning = AIMessage(content=[{"type": "text", "text": "hi"}], id="plain")
    messages = [old, only_thinking, kwargs_only, no_reasoning, AIMessage("latest", id="latest")]
    ClearThinkingEdit(trigger=0, keep=1).apply(messages, count_tokens=big)

    assert messages[0].content == [
        "plain string block",
        {"type": "tool_use", "id": "c9", "name": "lookup", "input": {}},
    ]
    assert messages[0].additional_kwargs == {"keep_me": 1}
    assert messages[1].content == ""
    assert messages[1].response_metadata["context_editing"]["cleared_thinking"] is True
    assert messages[2].content == "text stays"
    assert messages[2].additional_kwargs == {}
    assert messages[2].response_metadata["context_editing"]["cleared_thinking"] is True
    assert messages[3] == no_reasoning
    assert "context_editing" not in messages[3].response_metadata


def test_existing_context_editing_metadata_is_merged():
    from langchain.agents.middleware import ClearThinkingEdit

    msg = thinking_ai(1)
    msg = msg.model_copy(
        update={"response_metadata": {"context_editing": {"cleared_tool_inputs": ["call0"]}, "a": 1}}
    )
    messages = [msg, AIMessage("latest")]
    ClearThinkingEdit(trigger=0).apply(messages, count_tokens=big)
    assert messages[0].response_metadata == {
        "a": 1,
        "context_editing": {"cleared_tool_inputs": ["call0"], "cleared_thinking": True},
    }


def test_negative_keep_rejected_and_exports():
    from langchain.agents.middleware import ClearThinkingEdit
    from langchain.agents.middleware import context_editing

    edit = ClearThinkingEdit()
    assert edit.trigger == 100_000
    assert edit.keep == 1
    assert "ClearThinkingEdit" in context_editing.__all__
    assert context_editing.ClearThinkingEdit is ClearThinkingEdit
    with pytest.raises(ValueError):
        ClearThinkingEdit(keep=-1)


class RecordingModel(BaseChatModel):
    seen: list = []
    replies: list = []

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        self.seen.append(list(messages))
        return ChatResult(generations=[ChatGeneration(message=self.replies[len(self.seen) - 1])])

    def bind_tools(self, tools: Any, **kwargs: Any) -> "RecordingModel":
        return self

    @property
    def _llm_type(self) -> str:
        return "recording-thinking-test"


def test_through_the_middleware_model_sees_cleared_state_keeps_original():
    from langchain_core.tools import tool

    from langchain.agents.middleware import ClearThinkingEdit, ContextEditingMiddleware

    @tool
    def lookup(q: str) -> str:
        """Look something up."""
        return f"found {q}"

    model = RecordingModel(
        seen=[],
        replies=[thinking_ai(1, tool=True), thinking_ai(2)],
    )
    middleware = ContextEditingMiddleware(
        edits=[ClearThinkingEdit(trigger=0, keep=0)], token_counter=big
    )
    agent = create_agent(model, [lookup], middleware=[middleware])
    result = agent.invoke({"messages": [HumanMessage("go")]})

    second_call = model.seen[1]
    sent_ai = [m for m in second_call if isinstance(m, AIMessage)]
    assert len(sent_ai) == 1
    assert sent_ai[0].content == [{"type": "text", "text": "answer 1"}]
    assert sent_ai[0].response_metadata["context_editing"]["cleared_thinking"] is True

    stored_ai = [m for m in result["messages"] if isinstance(m, AIMessage)]
    assert stored_ai[0].content[0]["type"] == "thinking"
    assert "context_editing" not in stored_ai[0].response_metadata
