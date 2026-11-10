# Tell the caller when an `output_schema` reply did not parse

With `output_schema` set on an `Agent` or a `Team`, a reply that does not parse into the schema leaves the run `COMPLETED` with the raw string in `content` (`content_type="str"`). The only signal is a WARNING log ("Failed to convert response to output_schema", in `convert_response_to_structured_format` in `libs/agno/agno/agent/_response.py`, and the Team's equivalent in `libs/agno/agno/team/_response.py`). A provider reply that was blocked, stopped for safety, or cut off at the token limit ends this way too, with `content` set to `''`, `None` or a JSON fragment. Callers have to check `isinstance(out.content, MySchema)` after every structured call, and a retry configured on the agent never fires, because nothing failed.

Add an opt-in setting that turns a reply that does not parse into a real failure: either the run ends with status `error`, or `run()` raises a typed exception. The default behaviour stays exactly as it is.

## Interface the acceptance tests rely on

### `OutputParseError` in `agno.exceptions`

```python
class OutputParseError(Exception):
    content: Any              # the reply exactly as it came back (a str, '' or None)
    schema_name: str          # output_schema.__name__ for a Pydantic model, "dict" for a JSON-schema dict
```

Its message (`str(error)`) starts with `Response did not match output_schema '<schema_name>'`.

### `Agent(on_output_parse_error=...)` and `Team(on_output_parse_error=...)`

A new constructor argument and attribute on both classes, one of three strings:

- `"ignore"` (default): unchanged behaviour (warning log, raw content, status `completed`).
- `"error"`: the run ends with `status == RunStatus.error`, `content` set to `str(error)` of the `OutputParseError` and `content_type == "str"`. The model's raw reply is still available as the last assistant message in the run's `messages`. The run is stored in the session (when the agent or team has a `db`) with that status, like any other failed run, and `run()` / `arun()` return the output normally.
- `"raise"`: everything `"error"` does, then `run()` / `arun()` raise the `OutputParseError` instead of returning.

Any other value raises `ValueError` from the constructor.

### What counts as a reply that did not parse

The check applies when the run has an `output_schema` (set on the agent or team, or passed to `run()` / `arun()`), `parse_response` is `True` (the default), and the model did not already return a parsed object (native structured outputs are unaffected):

- for a Pydantic model schema: the reply's text does not parse and validate into the model, or the reply is `None` or empty;
- for a JSON-schema `dict`: the reply's text is not a JSON object, or the reply is `None` or empty.

With `parse_response=False` nothing is parsed and nothing changes.

### Retries

The failure goes through the normal run error handling. With `retries` set on the agent or team (`delay_between_retries` is honoured), a reply that did not parse counts as a failed attempt and the run is attempted again, calling the model again; the setting above applies only when the last attempt also fails. If a later attempt parses, the run completes normally with the parsed object.

### Scope

For `Agent`: `run()`, `arun()`, `continue_run()` and `acontinue_run()`, streaming or not. In a streaming run the failure ends the stream with a `RunErrorEvent` whose `content` is `str(error)` (mode `"error"`), or the `OutputParseError` is raised out of the iteration after that event (mode `"raise"`). For `Team`: `run()` and `arun()`, streaming or not, the same way (a team stream ends with the team's `RunErrorEvent` from `agno.run.team`). A continued team run is not converted to `output_schema` today, so `Team.continue_run` is unchanged.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `libs/agno/tests/unit/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
