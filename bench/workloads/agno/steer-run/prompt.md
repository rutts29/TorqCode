# Steer a running agent with new user input

A run takes its input once, at `run()` / `arun()`. After that a caller can only cancel it, or wait for it to pause for human review and call `continue_run()`. Coding agents have made "steering" an expected interaction: while the agent works, the user types "also check London" or "wait, use the staging database", and the agent picks the message up at its next step instead of finishing the wrong task. With agno today the options are to cancel and re-run (losing the work in flight), or to start a second run on the same session, which races the first.

Add a core steering primitive for `Agent` and `Team`, independent of AgentOS and the interfaces: a per-run inbox that the model loop reads before each model request.

```python
accepted = Agent.steer(run_id, "Also check London and compare the two.")   # or: await Agent.asteer(...)
accepted = Team.steer(team_run_id, "Keep it to one line.")                  # or: await Team.asteer(...)
```

## Interface the acceptance tests rely on

### `Agent.steer(run_id: str, message: str) -> bool` and `Agent.asteer(run_id: str, message: str) -> bool`

Static methods (like `Agent.cancel_run`); `asteer` is the `async` version and behaves the same. `Team.steer` / `Team.asteer` are the same static methods on `Team`, for a team run's `run_id`.

- Returns `True` when the input was accepted into the inbox of a live run with that `run_id`, `False` otherwise: no run with that id, a run that has already finished (completed, errored, cancelled or paused), or a run whose inbox has been closed (below).
- Accepted input is never dropped: it is delivered to that run's model (below). The decision to finish a run takes pending input or closes the inbox in one atomic step, so input that arrives a moment too late gets `False`, and the caller knows to start a new run.

### Delivery

This applies to `Agent.run()` / `Agent.arun()` and `Team.run()` / `Team.arun()` (the team leader's own model loop), streaming or not. A run's inbox opens when the run starts and closes when it ends.

- **Before the next model request.** After each batch of tool calls has finished and its results have been added, every pending input is added to the conversation as a user message (role `"user"`, `content` the text given to `steer`), in the order it was accepted, and the model sees it in its next request. Input never interrupts a tool batch in flight.
- **Keeps a finishing run going.** When the model has just produced an answer with no tool calls and input is pending, the input is delivered and the model is asked again, so it answers it. Only when no input is pending does the run finish, and at that moment the inbox closes.
- **Overrides stop-after-tool.** When a tool with `stop_after_tool_call=True` ran in the batch but input is pending, the input is delivered and the model is asked again instead of stopping.
- **Kept.** Delivered input stays in the run's messages (`RunOutput.messages`, and the stored run), as user messages after the messages that were already there.
- **Event.** With `stream=True, stream_events=True`, every delivered input yields a `RunSteeredEvent` (in `agno.run.agent`; its `event` is `"RunSteered"`, the value of a new `RunEvent.run_steered`), carrying `message_id` (the `id` of the user `Message` added to the conversation) and `content` (the text). It is yielded when the input is delivered, before the model's next request.
  For a team run the event is a `TeamRunSteeredEvent` (in `agno.run.team`; its `event` is `"TeamRunSteered"`, the value of a new `TeamRunEvent.run_steered`) with the same two fields.
- Runs that pause for a human (tools needing confirmation, user input or external execution) are out of scope: when a run pauses, its inbox closes, and `continue_run` does not reopen it.

### Steering managers

The inbox lives in a steering manager, in memory by default and pluggable, like the run cancellation manager (`agno.run.cancel`). In a new module `agno.run.steering`:

```python
class BaseSteeringManager(ABC):
    def open(self, run_id: str) -> None: ...                  # a run starts: create its open, empty inbox
    def push(self, run_id: str, content: str) -> bool: ...   # accept input if the inbox exists and is open
    def take(self, run_id: str, close_if_empty: bool = False) -> List[str]: ...
        # return and remove all pending input, oldest first; with close_if_empty=True and nothing pending,
        # close the inbox in the same atomic step
    def close(self, run_id: str) -> None: ...                # the run ended: discard its inbox

class InMemorySteeringManager(BaseSteeringManager): ...      # thread-safe, the default

def set_steering_manager(manager: BaseSteeringManager) -> None: ...
def get_steering_manager() -> BaseSteeringManager: ...
```

`Agent.steer` / `asteer` and `Team.steer` / `asteer` go through `get_steering_manager().push(...)`, and runs open, read and close their inbox through the current manager.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `libs/agno/tests/unit/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
