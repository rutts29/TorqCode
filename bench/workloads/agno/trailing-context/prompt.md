# Dynamic context (time and location) as a trailing message

`add_datetime_to_context` and `add_location_to_context` put "The current time is ..." and "Your approximate location is: ..." into the `<additional_information>` block of the system message, for both `Agent` (`libs/agno/agno/agent/_messages.py`) and `Team` (`libs/agno/agno/team/_messages.py`). That causes two problems:

1. **They are silently dropped when a custom `system_message` is set.** That path returns the user's system message as it is, so the flags have no effect and nothing says so.
2. **They break prompt caching.** Provider prompt caches match the request prefix from the first token. The system message is at the front of every request, so a timestamp in it (microsecond precision by default) makes every request a full cache miss, however long and stable the rest of the system prompt is.

Add an opt-in mode that moves this per-turn context out of the system message into a separate message near the end of the request, after the stable prefix (system message, extra messages, history) and before the user's message:

```
system message      (stable, no time or location)
additional_input    (stable)
history             (stable)
[dynamic context]   new: time and/or location
user message
```

The default stays exactly as it is today.

## Interface the acceptance tests rely on

### `Agent(dynamic_context_as_message: bool = False)` and `Team(dynamic_context_as_message: bool = False)`

A new constructor argument and attribute on both classes. With `False` nothing changes. With `True`:

- **System message.** The time line and the location line are not added to the system message, whichever way it is built (default build, a string `system_message`, a callable or a `Message`). Everything else in the system message is unchanged, so with only these two flags on it is the same on every run.
- **The dynamic context message.** When at least one of `add_datetime_to_context` / `add_location_to_context` is on and yields a line, one extra message is added to the messages sent to the model:
  - role `"user"`;
  - content exactly `"<dynamic_context>\n" + "\n".join(lines) + "\n</dynamic_context>"`, where `lines` are, in this order and each only when it applies:
    - `The current time is <time>.`, with `<time>` formatted exactly as the system message formats it today (`timezone_identifier` and `datetime_format` are honoured);
    - `Your approximate location is: <city, region, country>.`, built exactly as today; when the location lookup fails or returns nothing, the line is left out.
  - With no lines (both flags off, or only location on and the lookup failed) no message is added.
- **Position.** The message is placed after the system message, the `additional_input` messages and the history, immediately before the run's user message. When the input is a list of messages (so no separate user message is built), it is placed after them, as the last message.
- **Fresh per run.** It is rebuilt on every run, so a second run in the same session carries the time of that run.
- **Not kept.** The message is sent to the model but is not part of what the run keeps: it is not in `RunOutput.messages` / `TeamRunOutput.messages`, it is not stored in the session, and it never comes back as history in a later run. The user message and the model's reply are kept as before.
- Sync and async runs (`run` / `arun`, streaming or not) behave the same, for `Agent` and for `Team`.

### Serialisation

`Agent.to_dict()` and `Team.to_dict()` include `"dynamic_context_as_message": True` when it is set and leave the key out when it is `False`; `Agent.from_dict` / `Team.from_dict` restore it (missing means `False`).

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `libs/agno/tests/unit/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
