# Cancel a running stream

There is no supported way to stop a `dspy.streamify` call that is already running. When the client of a streaming endpoint disconnects, or a user presses stop, the server wants to end the call at once: stop reading tokens from the provider, end the consumer's loop, and tell the UI the field it was showing was cut short. Add a cancel operation to the object a streamified program returns.

```python
stream_program = dspy.streamify(dspy.Predict("question -> answer"),
                                stream_listeners=[dspy.streaming.StreamListener("answer")])
stream = stream_program(question="...")

async for value in stream:
    send_to_client(value)
    if client_gone():
        stream.cancel()        # may also be called from another task or thread
```

## What to build

The work is in `dspy/streaming/`: `streamify.py`, `messages.py` and `streaming_listener.py`. Do not change the LM layer in `dspy/clients/`: a sync program runs on a worker thread and already stops when it can no longer deliver a chunk, and an async program can be cancelled where it awaits.

## Interface the acceptance tests rely on

### The returned object

Calling a streamified program returns an object that can be iterated exactly as before (`async for`, or `for` with `async_streaming=False`), that still has `aclose()` (or `close()`), and that also has:

```python
def cancel(self) -> bool: ...
@property
def cancelled(self) -> bool: ...
```

It must keep working with `dspy.streaming.streaming_response`.

### `cancel()`

- Safe to call from any thread and from any task, including from inside the consumer's own loop. It does not block.
- It returns `True` if this call cancelled the stream. It returns `False` if the stream was already cancelled, or had already finished (fully consumed or closed).
- `cancelled` is `True` from the moment a `cancel()` call returned `True`, and `False` otherwise.

### After a cancel

- The consumer's loop ends without an exception. No further values arrive except the final chunks described below, and the final `dspy.Prediction` is not delivered.
- Reading from the LM stops: the engine's stream is closed. For a sync program this happens no later than when the engine next produces a chunk. An async program is cancelled at its current `await`, so its `finally` blocks run.
- Calling `cancel()` before iterating means the program never calls the LM, and iteration ends at once with no values.
- An exception the program raised before the cancel still reaches the consumer as it does today.
- The wrapper from `dspy.streamify` can be called again: a later call behaves as a fresh stream, with listeners in their initial state, including listeners with `allow_reuse=False`.

### The final chunk of a cut-short field

`dspy.streaming.StreamResponse` gains a field `cancelled: bool = False`, added last, so existing positional construction still works.

A listener that is part-way through its field when the stream is cancelled delivers exactly one final `StreamResponse`, with `is_last_chunk=True` and `cancelled=True`, whose `chunk` is any text it had buffered (possibly the empty string). A listener whose field had not started, or had already ended, delivers nothing. All other chunks have `cancelled=False`.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
