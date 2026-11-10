# Pre- and post-hooks for workflows

`Agent` and `Team` accept `pre_hooks` and `post_hooks`: callables run before the model is called and after the output is ready, used for authorisation, tenancy checks, auditing, input validation and dependency injection. `Workflow` (`libs/agno/agno/workflow/workflow.py`) has no equivalent. A platform that runs the same workflow from several places (a chat UI, a REST route, a scheduler) has no single place for cross-cutting logic at the workflow boundary: it must wrap every caller, or rely on the hooks of the agents inside the steps, which never run for a step that is a plain function.

Add instance-level `pre_hooks` and `post_hooks` to `Workflow`, with the same feel as Agent's hooks, and run them on continued runs as well, because a human-in-the-loop resume usually arrives as a new request on a fresh `Workflow` object and must not bypass the checks.

## Interface the acceptance tests rely on

### `Workflow(pre_hooks=None, post_hooks=None)`

Two new constructor arguments and attributes, each `Optional[List[Callable[..., Any]]]`, default `None`. Hooks are plain functions or async functions; they run in list order.

### Arguments a hook receives

Like Agent hooks, a hook receives only the parameters it declares by name (a hook with `**kwargs` receives all of them). Available to both pre- and post-hooks:

| name | value |
|---|---|
| `workflow` | the `Workflow` |
| `run_context` | the run's `RunContext` |
| `session_state` | `run_context.session_state` (the same dict object, so changes are seen by the steps) |
| `dependencies` | `run_context.dependencies` |
| `metadata` | `run_context.metadata` |
| `run_id`, `session_id`, `user_id` | the run's ids |
| `run_input` | the `WorkflowExecutionInput` the steps receive (`agno.workflow.types`); a pre-hook may change `run_input.input` or `run_input.additional_data`, and the steps then see the changed values. After the pre-hooks, `run_output.input` is set to `run_input.input`, so the stored run records the changed input and a continued run resumes with it |
| `run_output` | the `WorkflowRunOutput` of this run (for a pre-hook on a fresh run, the output being built; on a continued run, the run being continued) |
| `is_continue` | `False` on `run` / `arun`, `True` on `continue_run` / `acontinue_run` |

### When hooks run

This applies to workflows whose `steps` are a list of steps or a callable. A workflow driven by a workflow agent (`agent=`) and background runs (`arun(background=True)`, websocket runs) are out of scope.

- **Pre-hooks** run after the session is loaded and `session_state` is prepared, and before the first step runs. On `continue_run` / `acontinue_run` they run again, with `is_continue=True`, before execution resumes.
- **Post-hooks** run after the run (or the resumed run) has reached a final or paused status (`completed`, `paused`, `cancelled`) and its output is filled in, before `run` / `arun` / `continue_run` / `acontinue_run` returns it. A post-hook sees the final `content` and `status` on `run_output`, and changes it makes to `run_output` are visible in the output returned to the caller. When the run pauses for a human, post-hooks run once for the paused run, and again after the continued run ends.
- **Streaming** (`stream=True`, sync or async): hooks run as the stream is consumed. Pre-hooks run before the first step; post-hooks run after the run's last event has been yielded, before the iterator is exhausted.
- A `continue_run` that ends without resuming execution (for example a rejected step that cancels the run) runs no hooks.

### Sync and async

- `run()` / `continue_run()`: sync hooks are called; an async hook is skipped with a warning, as Agent does.
- `arun()` / `acontinue_run()`: sync hooks are called and async hooks are awaited.

### Background hooks

A hook decorated with `@hook(run_in_background=True)` (`agno.hooks`) is not called inline when the run was given `background_tasks`: it is passed to `background_tasks.add_task(hook, **arguments)` with the arguments it declares (`session_state`, `run_context`, `run_input`, `run_output`, `dependencies` and `metadata` deep-copied, as Agent does). Without `background_tasks` it runs inline like any other hook.

### Errors

- A pre-hook that raises `InputCheckError` or `OutputCheckError` (`agno.exceptions`) stops the run: no step runs and the exception propagates out of `run` / `arun` / `continue_run` / `acontinue_run` (out of the iteration, for a stream). A post-hook raising either of them propagates the same way.
- Any other exception from a hook is logged and does not stop the run, as with Agent hooks.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `libs/agno/tests/unit/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
