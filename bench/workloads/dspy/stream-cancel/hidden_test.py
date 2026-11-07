"""Hidden tests for cancelling a running stream, written from the task's prompt."""

import asyncio
import contextlib
import threading
import time

import pytest

import dspy
from dspy.lm15 import StreamDeltaEvent, StreamEndEvent, StreamStartEvent, TextDelta
from dspy.streaming import StreamListener, StreamResponse, streaming_response

HEADER = "[[ ## answer ## ]]\n\n"
FOOTER = "\n\n[[ ## completed ## ]]"
WORDS = [f"word{i} " for i in range(40)]
# The engines produce this many chunks and then wait for the gate, like a provider between two tokens.
PAUSE_AFTER = 8


class GatedEngine:
    """A sync engine streaming an answer, which pauses part-way until the test opens the gate.

    The gate also opens by itself, so that an implementation that never stops the stream still ends.
    """

    def __init__(self, chunks=None, limit=PAUSE_AFTER):
        self.chunks = chunks if chunks is not None else [HEADER, *WORDS, FOOTER]
        self.limit = limit
        self.gate = threading.Event()
        self.ready = threading.Event()
        self.started = threading.Event()
        self.closed = threading.Event()
        self.sent = 0

    def complete(self, request):
        raise AssertionError("expected a streaming call")

    def stream(self, request):
        self.started.set()
        try:
            yield StreamStartEvent(model=request.model)
            for index, chunk in enumerate(self.chunks):
                if index == self.limit:
                    self.ready.set()
                    self.gate.wait(15)
                self.sent += 1
                yield StreamDeltaEvent(delta=TextDelta(text=chunk, part_index=0))
            yield StreamEndEvent(finish_reason="stop")
        finally:
            self.closed.set()


class GatedAsyncEngine(GatedEngine):
    async def complete(self, request):
        raise AssertionError("expected a streaming call")

    async def stream(self, request):
        self.started.set()
        try:
            yield StreamStartEvent(model=request.model)
            for index, chunk in enumerate(self.chunks):
                if index == self.limit:
                    self.ready.set()
                    deadline = time.monotonic() + 15
                    while not self.gate.is_set() and time.monotonic() < deadline:
                        await asyncio.sleep(0.01)
                self.sent += 1
                yield StreamDeltaEvent(delta=TextDelta(text=chunk, part_index=0))
            yield StreamEndEvent(finish_reason="stop")
        finally:
            self.closed.set()


def context_for(engine):
    return dspy.context(lm=dspy.LM("test/model", engine=engine, cache=False), adapter=dspy.ChatAdapter())


def async_context_for(engine):
    return dspy.context(
        lm=dspy.LM("test/model", engine=GatedEngine(), async_engine=engine, cache=False), adapter=dspy.ChatAdapter()
    )


async def ready_soon(engine, seconds=10):
    """Wait, with the event loop running, until the engine is between chunks rather than delivering one."""
    deadline = time.monotonic() + seconds
    while not engine.ready.is_set() and time.monotonic() < deadline:
        await asyncio.sleep(0.01)


async def closed_soon(engine, seconds=20):
    deadline = time.monotonic() + seconds
    while not engine.closed.is_set() and time.monotonic() < deadline:
        await asyncio.sleep(0.02)
    return engine.closed.is_set()


@contextlib.asynccontextmanager
async def running(program, engine, **inputs):
    """Run a stream so the engine's thread is finished before the event loop closes, whatever the test does.

    A sync program's worker thread that sends a chunk while the loop is closing never returns, and it is not a
    daemon thread: it would stop pytest from exiting.
    """
    stream = program(**inputs)
    try:
        yield stream
    finally:
        engine.gate.set()
        # Read to the end rather than close: closing a part-read stream can leave this task cancelled.
        with contextlib.suppress(Exception):
            async for _ in stream:
                pass
        if engine.started.is_set():
            await closed_soon(engine)


@contextlib.contextmanager
def running_sync(engine):
    try:
        yield
    finally:
        engine.gate.set()


def next_chunk_finds_the_stream_gone(engine):
    """The event loop of a sync stream has ended by now. The engine's next chunk is where the program stops."""
    time.sleep(1.5)
    engine.gate.set()
    return engine.closed.wait(20)


def cancel_when_ready(stream, engine, answers):
    def run():
        engine.ready.wait(10)
        answers.append(stream.cancel())

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


@pytest.mark.anyio
async def test_cancel_inside_the_loop_ends_it_and_closes_the_engine():
    engine = GatedEngine()
    program = dspy.streamify(dspy.Predict("question -> answer"))
    with context_for(engine):
        async with running(program, engine, question="hi") as stream:
            seen = []
            async for value in stream:
                seen.append(value)
                if len(seen) == 3:
                    await ready_soon(engine)
                    assert stream.cancel() is True
            assert len(seen) == 3
            assert not any(isinstance(value, dspy.Prediction) for value in seen)
            assert stream.cancelled is True
            engine.gate.set()
            assert await closed_soon(engine)
            assert engine.sent <= PAUSE_AFTER + 1


def test_cancel_a_sync_stream():
    engine = GatedEngine()
    program = dspy.streamify(dspy.Predict("question -> answer"), async_streaming=False)
    with running_sync(engine), context_for(engine):
        stream = program(question="hi")
        seen = []
        for value in stream:
            seen.append(value)
            if len(seen) == 3:
                engine.ready.wait(10)
                assert stream.cancel() is True
        assert len(seen) == 3
        assert stream.cancelled is True
        assert next_chunk_finds_the_stream_gone(engine)
        assert engine.sent <= PAUSE_AFTER + 1


@pytest.mark.anyio
async def test_cancel_from_another_thread_while_the_consumer_waits():
    engine = GatedEngine()
    program = dspy.streamify(dspy.Predict("question -> answer"))
    answers = []
    with context_for(engine):
        async with running(program, engine, question="hi") as stream:
            canceller = cancel_when_ready(stream, engine, answers)
            values = [value async for value in stream]
            canceller.join()
            assert answers == [True]
            assert stream.cancelled is True
            assert not any(isinstance(value, dspy.Prediction) for value in values)
            engine.gate.set()
            assert await closed_soon(engine)
            assert engine.sent <= PAUSE_AFTER + 1


def test_cancel_a_sync_stream_from_another_thread():
    engine = GatedEngine()
    program = dspy.streamify(dspy.Predict("question -> answer"), async_streaming=False)
    answers = []
    with running_sync(engine), context_for(engine):
        stream = program(question="hi")
        canceller = cancel_when_ready(stream, engine, answers)
        values = list(stream)
        canceller.join()
        assert answers == [True]
        assert not any(isinstance(value, dspy.Prediction) for value in values)
        assert next_chunk_finds_the_stream_gone(engine)


@pytest.mark.anyio
async def test_async_program_is_cancelled_at_its_await():
    events = []
    engine = GatedAsyncEngine()

    class Program(dspy.Module):
        def __init__(self):
            super().__init__()
            self.predict = dspy.Predict("question -> answer")

        async def aforward(self, question):
            try:
                return await self.predict.acall(question=question)
            finally:
                events.append("finally")

    program = dspy.streamify(Program(), is_async_program=True)
    with async_context_for(engine):
        async with running(program, engine, question="hi") as stream:
            seen = 0
            async for _ in stream:
                seen += 1
                if seen == 2:
                    assert stream.cancel() is True
            assert seen == 2
            # The gate stays shut: an async program stops at its await, without another chunk.
            assert await closed_soon(engine, 10)
            assert engine.sent <= PAUSE_AFTER
            assert events == ["finally"]


@pytest.mark.anyio
async def test_listener_part_way_through_a_field_delivers_a_final_cut_short_chunk():
    engine = GatedEngine()
    listener = StreamListener(signature_field_name="answer")
    program = dspy.streamify(dspy.Predict("question -> answer"), stream_listeners=[listener])
    with context_for(engine):
        async with running(program, engine, question="hi") as stream:
            chunks = []
            async for value in stream:
                assert isinstance(value, StreamResponse)
                chunks.append(value)
                if len(chunks) == 3:
                    await ready_soon(engine)
                    stream.cancel()
    assert len(chunks) == 4
    assert [c.cancelled for c in chunks] == [False, False, False, True]
    assert chunks[-1].is_last_chunk is True
    assert chunks[-1].signature_field_name == "answer"
    assert "".join(c.chunk for c in chunks).startswith("word0 word1 ")
    assert "[[" not in "".join(c.chunk for c in chunks)


@pytest.mark.anyio
async def test_listener_whose_field_had_not_started_delivers_nothing():
    engine = GatedEngine(chunks=["thinking ", *WORDS])
    listener = StreamListener(signature_field_name="answer")
    program = dspy.streamify(dspy.Predict("question -> answer"), stream_listeners=[listener])
    with context_for(engine):
        async with running(program, engine, question="hi") as stream:
            canceller = cancel_when_ready(stream, engine, [])
            values = [value async for value in stream]
            canceller.join()
            assert values == []
            assert stream.cancelled is True


async def check_called_again(allow_reuse):
    listener = StreamListener(signature_field_name="answer", allow_reuse=allow_reuse)
    program = dspy.streamify(dspy.Predict("question -> answer"), stream_listeners=[listener])

    engine = GatedEngine()
    with context_for(engine):
        async with running(program, engine, question="hi") as stream:
            async for value in stream:
                if isinstance(value, StreamResponse):
                    await ready_soon(engine)
                    stream.cancel()
            assert stream.cancelled is True

    engine = GatedEngine(chunks=[HEADER, "fresh", " answer", FOOTER])
    with context_for(engine):
        async with running(program, engine, question="again") as second:
            values = [value async for value in second]
    assert "".join(v.chunk for v in values if isinstance(v, StreamResponse)) == "fresh answer"
    assert isinstance(values[-1], dspy.Prediction)
    assert values[-1].answer == "fresh answer"
    assert second.cancelled is False


@pytest.mark.anyio
async def test_wrapper_can_be_called_again_after_a_cancel():
    await check_called_again(False)


@pytest.mark.anyio
async def test_wrapper_with_a_reusable_listener_can_be_called_again_after_a_cancel():
    await check_called_again(True)


@pytest.mark.anyio
async def test_cancel_before_iterating_never_calls_the_lm():
    engine = GatedEngine()
    program = dspy.streamify(dspy.Predict("question -> answer"))
    with context_for(engine):
        async with running(program, engine, question="hi") as stream:
            assert stream.cancel() is True
            assert [value async for value in stream] == []
            assert stream.cancelled is True
            assert not engine.started.is_set()


def test_cancel_before_iterating_a_sync_stream_never_calls_the_lm():
    engine = GatedEngine()
    program = dspy.streamify(dspy.Predict("question -> answer"), async_streaming=False)
    with running_sync(engine), context_for(engine):
        stream = program(question="hi")
        assert stream.cancel() is True
        assert list(stream) == []
        assert not engine.started.is_set()


@pytest.mark.anyio
async def test_second_cancel_returns_false():
    engine = GatedEngine()
    program = dspy.streamify(dspy.Predict("question -> answer"))
    with context_for(engine):
        async with running(program, engine, question="hi") as stream:
            results = []
            async for _ in stream:
                await ready_soon(engine)
                results.append(stream.cancel())
                results.append(stream.cancel())
    assert results == [True, False]


@pytest.mark.anyio
async def test_cancel_after_the_stream_finished_returns_false():
    engine = GatedEngine(chunks=[HEADER, "done", FOOTER])
    program = dspy.streamify(dspy.Predict("question -> answer"))
    with context_for(engine):
        async with running(program, engine, question="hi") as stream:
            values = [value async for value in stream]
            assert isinstance(values[-1], dspy.Prediction)
            assert stream.cancel() is False
            assert stream.cancelled is False


@pytest.mark.anyio
async def test_program_error_before_a_cancel_still_reaches_the_consumer():
    class Broken(dspy.Module):
        def forward(self, question):
            raise ValueError("broken program")

    engine = GatedEngine()
    async with running(dspy.streamify(Broken()), engine, question="hi") as stream:
        with pytest.raises(ValueError, match="broken program"):
            async for _ in stream:
                pass
        assert stream.cancelled is False
        assert stream.cancel() is False


@pytest.mark.anyio
async def test_returned_object_works_with_streaming_response():
    engine = GatedEngine()
    program = dspy.streamify(dspy.Predict("question -> answer"))
    with context_for(engine):
        async with running(program, engine, question="hi") as stream:
            stream.cancel()
            output = [line async for line in streaming_response(stream)]
    assert output == ["data: [DONE]\n\n"]


def test_stream_response_field_is_last_and_defaults_to_false():
    assert StreamResponse("predict", "answer", "x", False).cancelled is False
    assert StreamResponse("predict", "answer", "x", True, True).cancelled is True
