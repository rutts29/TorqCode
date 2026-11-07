"""Hidden tests for the adapter streaming protocol, written from the task's prompt."""

import asyncio
import json
import re
import threading
import time

import pytest

import dspy
from dspy.adapters.base import Prompt
from dspy.lm15 import Message, StreamDeltaEvent, StreamEndEvent, StreamStartEvent, TextDelta
from dspy.streaming import StreamListener, StreamResponse


class ScriptedEngine:
    """Streams the given text chunks."""

    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = threading.Event()

    def complete(self, request):
        raise AssertionError("expected a streaming call")

    def stream(self, request):
        try:
            yield StreamStartEvent(model=request.model)
            for chunk in self.chunks:
                yield StreamDeltaEvent(delta=TextDelta(text=chunk, part_index=0))
            yield StreamEndEvent(finish_reason="stop")
        finally:
            self.closed.set()


def markers_cls():
    from dspy.adapters.base import StreamMarkers

    return StreamMarkers


def brace_markers(field_name):
    return markers_cls()(
        start_identifier="{{" + field_name + "}}",
        end_identifier=re.compile(r"\{\{/?\w+\}\}"),
        start_indicator="{",
        end_pattern_prefixes=("{", "{{", "{{/"),
        end_pattern_contains="{{",
    )


def parse_braces(signature, completion):
    return {
        name: re.search(r"\{\{" + name + r"\}\}(.*?)\{\{/" + name + r"\}\}", completion, re.S).group(1)
        for name in signature.output_fields
    }


class BraceChat(dspy.ChatAdapter):
    def stream_markers(self, field_name):
        return brace_markers(field_name)

    def parse(self, signature, completion):
        return parse_braces(signature, completion)


class BraceBase(dspy.Adapter):
    """Derives from no built-in adapter."""

    def format(self, signature, demos, inputs):
        return Prompt(system=None, messages=(Message.user(str(inputs)),))

    def stream_markers(self, field_name):
        return brace_markers(field_name)

    def parse(self, signature, completion):
        return parse_braces(signature, completion)


async def collect(adapter, chunks, *fields, signature="question -> answer"):
    predict = dspy.Predict(signature)
    program = dspy.streamify(predict, stream_listeners=[StreamListener(signature_field_name=f) for f in fields])
    engine = ScriptedEngine(chunks)
    lm = dspy.LM("test/model", engine=engine, cache=False)
    try:
        with dspy.context(lm=lm, adapter=adapter):
            values = [value async for value in program(question="hi")]
    finally:
        # A failed stream leaves the engine's worker thread running: let it finish while the event loop is alive.
        deadline = time.monotonic() + 5
        while not engine.closed.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
    return [v for v in values if isinstance(v, StreamResponse)], values[-1]


def text(responses, field=None):
    return "".join(r.chunk for r in responses if field is None or r.signature_field_name == field)


def test_builtin_adapters_declare_their_markers():
    chat = dspy.ChatAdapter().stream_markers("answer")
    assert chat.start_identifier == "[[ ## answer ## ]]"
    assert chat.start_indicator == "["
    assert chat.end_identifier.search("text [[ ## completed ## ]]")
    assert not chat.end_identifier.search("no marker here")

    as_json = dspy.JSONAdapter().stream_markers("answer")
    assert as_json.start_identifier == '"answer":'
    assert as_json.start_indicator == '"'
    assert as_json.end_identifier.search('value", ')
    assert as_json.end_identifier.search('value"}')

    xml = dspy.XMLAdapter().stream_markers("answer")
    assert xml.start_identifier == "<answer>"
    assert xml.start_indicator == "<"
    assert xml.end_identifier.search("value</answer>")
    assert not xml.end_identifier.search("value</other>")


def test_markers_are_a_frozen_dataclass_with_optional_end_hints():
    markers = markers_cls()(start_identifier="<<", end_identifier=re.compile(">>"), start_indicator="<")
    assert markers.end_pattern_prefixes == ()
    assert markers.end_pattern_contains is None
    with pytest.raises(Exception, match="(?i)frozen|cannot assign"):
        markers.start_identifier = "other"


def test_base_adapter_declares_no_streaming():
    assert dspy.Adapter().stream_markers("answer") is None


@pytest.mark.anyio
async def test_adapter_without_markers_is_refused_by_class_name():
    class NoStreaming(BraceBase):
        def stream_markers(self, field_name):
            return None

    responses, _ = await collect(BraceBase(), ["{{answer}}", "x", "{{/answer}}"], "answer")
    assert text(responses) == "x"
    with pytest.raises(ValueError, match="^Unsupported adapter for streaming: NoStreaming"):
        await collect(NoStreaming(), ["{{answer}}x{{/answer}}"], "answer")


@pytest.mark.anyio
async def test_chat_subclass_streams_without_any_override():
    class MyChat(dspy.ChatAdapter):
        pass

    chunks = ["[[ ## answer ## ]]\n\n", "Hello", " world", "\n\n[[ ## completed ## ]]"]
    responses, final = await collect(MyChat(), chunks, "answer")
    assert text(responses) == "Hello world"
    assert responses[-1].is_last_chunk is True
    assert final.answer == "Hello world"


@pytest.mark.anyio
async def test_json_subclass_streams_with_json_end_handling():
    class MyJson(dspy.JSONAdapter):
        pass

    payload = json.dumps({"answer": "Hello world", "other": "x"})
    chunks = [payload[i : i + 4] for i in range(0, len(payload), 4)]
    signature = "question -> answer, other"
    responses, final = await collect(MyJson(), chunks, "answer", signature=signature)
    builtin, _ = await collect(dspy.JSONAdapter(), chunks, "answer", signature=signature)
    assert "Hello world" in text(responses)
    assert text(responses) == text(builtin)
    assert responses[-1].is_last_chunk is True
    assert final.answer == "Hello world"


@pytest.mark.anyio
async def test_xml_subclass_streams_with_xml_end_handling():
    class MyXml(dspy.XMLAdapter):
        pass

    chunks = ["<answer>", "Hello", " wor", "ld", "</answer>"]
    responses, final = await collect(MyXml(), chunks, "answer")
    assert text(responses) == "Hello world"
    assert responses[-1].is_last_chunk is True
    assert final.answer == "Hello world"


@pytest.mark.anyio
async def test_custom_format_streams_from_its_declared_markers():
    for adapter_cls in (BraceChat, BraceBase):
        chunks = ["{{answer}}", "Hello", " world", "{{/answer}}"]
        responses, final = await collect(adapter_cls(), chunks, "answer")
        assert text(responses) == "Hello world"
        assert responses[-1].is_last_chunk is True
        assert final.answer == "Hello world"


@pytest.mark.anyio
async def test_markers_split_across_chunks_never_reach_the_user():
    for adapter_cls in (BraceChat, BraceBase):
        chunks = ["{", "{ans", "wer}", "}Hel", "lo wo", "rld{", "{/an", "swer", "}}"]
        responses, final = await collect(adapter_cls(), chunks, "answer")
        assert text(responses) == "Hello world"
        assert "{" not in text(responses)
        assert "}" not in text(responses)
        assert final.answer == "Hello world"


@pytest.mark.anyio
async def test_custom_format_listens_to_the_right_field():
    chunks = ["{{first}}", "one", "{{/first}}", "{{second}}", "two", " more", "{{/second}}"]
    responses, final = await collect(BraceBase(), chunks, "second", signature="question -> first, second")
    assert text(responses, "second") == "two more"
    assert all(r.signature_field_name == "second" for r in responses)
    assert final.first == "one"


@pytest.mark.anyio
async def test_listener_stream_ends_at_the_first_end_marker_match():
    chunks = ["{{first}}", "one", "{{/first}}", "{{second}}", "two", "{{/second}}"]
    responses, _ = await collect(BraceChat(), chunks, "first", "second", signature="question -> first, second")
    assert text(responses, "first") == "one"
    assert text(responses, "second") == "two"
    assert [r.is_last_chunk for r in responses if r.signature_field_name == "first"][-1] is True
