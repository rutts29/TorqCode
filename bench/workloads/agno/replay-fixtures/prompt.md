# Offline replay fixtures for agent runs

Reproducing an agent run today needs the original model, credentials, network access and often the user's tools. `RunOutput.to_dict()` and `save_response_to_file` keep the final answer, but not a faithful record of the exchange that produced it: `RunOutput.messages` is filtered for storage (tool results, history and media can be scrubbed according to `store_tool_messages`, `store_history_messages` and `store_media`), and nothing can play a stored run back. That makes provider regressions, tool-call bugs and support cases expensive to reproduce, and deterministic tests and demos hard to write.

Add an opt-in, versioned **run fixture** for a single `Agent`: record a run to a JSON file once, then play it back offline with no model, tool, hook, network, memory or database activity.

```python
response = agent.run("Find flights to Tokyo", record_replay_to="flight_search.replay.json")

replayed = agent.replay("flight_search.replay.json")
assert replayed.content == response.content
```

## Interface the acceptance tests rely on

### Recording: `record_replay_to`

`Agent.run()` and `Agent.arun()` accept a new keyword argument `record_replay_to: Optional[Union[str, Path]] = None`. When it is set on a non-streaming run, the agent writes the run's fixture to that path when the run ends, whatever its outcome (completed, error or cancelled), and the run otherwise behaves exactly as without it (same return value, same storage). Without it nothing is written.

The fixture is written at the point where the run is finished and about to be stored, **before** any storage filtering, so it holds every message that crossed the model boundary even when the stored run does not (for example with `store_tool_messages=False`).

### The fixture file

A UTF-8 JSON object with exactly these top-level keys:

| key | value |
|---|---|
| `fixture_kind` | the string `"agno.agent_run_replay"` |
| `schema_version` | the integer `1` |
| `producer_version` | the installed agno version string (`agno.__version__`) |
| `run_id`, `session_id` | the run's ids |
| `agent_id`, `agent_name` | the agent's `id` and `name` (may be `null`) |
| `model` | `{"id": <model id>, "provider": <model provider>}` |
| `status` | the run's final `RunStatus` value as a string (for example `"COMPLETED"`, `"ERROR"`) |
| `messages` | the run's messages in the order they were sent and received, each as `Message.to_dict()`: the system message, history, the user message, every assistant message (with its `tool_calls`), every tool result message (with its `tool_call_id`, including tool errors), and the final assistant message |
| `run_output` | the run's `RunOutput.to_dict()` |

Nothing else about the agent is written: no agent configuration, tools, model client or credentials.

### Playback: `Agent.replay` / `Agent.areplay`

```python
def replay(self, path: Union[str, Path], max_bytes: int = 10_485_760) -> RunOutput: ...
async def areplay(self, path: Union[str, Path], max_bytes: int = 10_485_760) -> RunOutput: ...
```

- Returns a new `RunOutput` rebuilt from the fixture: `RunOutput.from_dict(fixture["run_output"])`, with `messages` set to the fixture's `messages` (rebuilt with `Message.from_dict`). So `content`, `content_type`, `status`, `run_id`, `session_id` and `tools` (with their results) are those of the recorded run. Each call reads the file again and returns a fresh object, and repeated calls give equal results.
- Playback has no side effects: the agent's model is not called, its tools, pre-hooks and post-hooks are not run, nothing is read from or written to its `db` (no session is created), and memories, summaries and learnings are untouched. The agent need not have a model at all; `replay` works on any `Agent`.
- Errors, checked before anything is rebuilt:
  - a path that does not exist raises `FileNotFoundError`;
  - everything else raises `ReplayFixtureError` (new, in `agno.exceptions`, a subclass of `ValueError`): a file larger than `max_bytes` (checked before it is parsed), content that is not a JSON object, a `fixture_kind` other than `"agno.agent_run_replay"`, a `schema_version` other than `1` (the message names the version found and contains `schema_version`), or a missing `messages` or `run_output` key.

### Scope

A single `Agent`, non-streaming runs, sync and async. Team and Workflow runs, streaming playback, media embedding and continuing a paused (human-in-the-loop) run from a fixture are out of scope.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `libs/agno/tests/unit/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
