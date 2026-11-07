# A streaming protocol for adapters

`StreamListener` in `dspy/streaming/streaming_listener.py` only streams for adapters whose class name is exactly `ChatAdapter`, `JSONAdapter` or `XMLAdapter`. It holds a table of each format's field markers keyed by class name, so a subclass of `ChatAdapter` is refused with "Unsupported adapter for streaming", and a custom adapter with its own wire format can only be supported by editing the listener. Move the markers onto the adapters behind one small protocol, so that subclasses inherit streaming and a new format only has to declare its markers.

```python
class BraceAdapter(dspy.ChatAdapter):
    """Writes fields as {{name}}value{{/name}}."""

    def stream_markers(self, field_name):
        return StreamMarkers(
            start_identifier="{{" + field_name + "}}",
            end_identifier=re.compile(r"\{\{/?\w+\}\}"),
            start_indicator="{",
            end_pattern_prefixes=("{", "{{", "{{/"),
            end_pattern_contains="{{",
        )
```

## What to build

The base adapter is in `dspy/adapters/base.py`; the three built-in formats are in `dspy/adapters/chat_adapter.py`, `dspy/adapters/json_adapter.py` and `dspy/adapters/xml_adapter.py`. What the built-in adapters stream today must not change. The JSON and XML formats have their own end-of-field parsing in the listener, which stays; what goes is the listener's knowledge of each format's markers and its choice of format by class name.

Tests in `tests/streaming/test_streaming.py` call the listener's private `_could_form_end_identifier(concat_message, adapter_name)` directly with the built-in adapters' class names. They stay as they are and must keep passing.

## Interface the acceptance tests rely on

### `dspy.adapters.base.StreamMarkers`

```python
@dataclass(frozen=True)
class StreamMarkers:
    start_identifier: str            # the exact text that opens this field's value
    end_identifier: re.Pattern[str]  # matches the text that ends the value
    start_indicator: str             # a substring of start_identifier; when seen, the listener starts watching for it
    end_pattern_prefixes: tuple[str, ...] = ()  # text that may be the beginning of an end marker: buffered, not yielded
    end_pattern_contains: str | None = None     # once buffered text contains this, it may be an end marker: keep buffering
```

### `Adapter.stream_markers(self, field_name: str) -> StreamMarkers | None`

A new method on `dspy.adapters.base.Adapter`. The base implementation returns `None`, which means the adapter does not support streaming. The built-in adapters return the markers the listener uses today:

| adapter | `start_identifier` for `answer` | `end_identifier` matches | `start_indicator` |
|---|---|---|---|
| `ChatAdapter` | `[[ ## answer ## ]]` | any `[[ ## name ## ]]` | `[` |
| `JSONAdapter` | `"answer":` | a closing quote then `,` or `}` | `"` |
| `XMLAdapter` | `<answer>` | `</answer>` | `<` |

`field_name` is the name that appears on the wire. The listener passes the renamed field when a signature renames one for reasoning, as it does today.

### `StreamListener`

- It gets its markers from the current adapter's `stream_markers`, so any adapter that returns markers can be streamed, whether or not it derives from a built-in adapter.
- A subclass of a built-in adapter streams without further work, and with the end-of-field handling of the adapter it derives from.
- For an adapter that is neither a `JSONAdapter` nor an `XMLAdapter`, the value ends where `end_identifier` first matches, and nothing from that match onward reaches the user, including when a marker is split across chunks.
- If `stream_markers` returns `None`, the listener raises `ValueError` with a message starting `Unsupported adapter for streaming: <class name>`.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
