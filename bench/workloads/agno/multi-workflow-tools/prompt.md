# Several workflows as tools on one agent

`WorkflowTools` (`libs/agno/agno/tools/workflow.py`) exposes one `Workflow` to an agent as tools. Its tool names are fixed: `run_workflow`, and optionally `think` and `analyze`. So an orchestrator agent cannot be given more than one workflow: with `tools=[WorkflowTools(workflow=blog), WorkflowTools(workflow=support)]` the agent's tool merge sees the same names twice, logs "Duplicate tool name 'run_workflow' ..." and keeps only the first toolkit. The second workflow can never be called. The tool's description also says nothing about which workflow it runs, so even a single tool gives the model no hint of what the workflow does.

Make it possible for one Agent (or Team) to offer several workflows as distinct tools, in two ways: an explicit tool name on `WorkflowTools`, and a new toolkit that holds many workflows at once.

## What to build

All of this lives in `agno.tools.workflow`, next to `WorkflowTools`. The existing behaviour of `WorkflowTools(workflow=...)` with no new argument keeps its tool names (`run_workflow`, `think`, `analyze`) and its arguments, and the run tool still runs the workflow the same way: input from `input.input_data`, `additional_data` passed through, the user and session ids and `session_state` taken from the run context, the result's `to_dict()` appended to `session_state["workflow_results"]`, and the JSON of `to_dict()` returned. Sync and async (`async_mode=True`) variants behave the same.

## Interface the acceptance tests rely on

### Tool names

A tool name given by the caller (below: `tool_name`, and the keys of `MultiWorkflowTools`' dict) must match `^[A-Za-z0-9_-]{1,64}$`; anything else raises `ValueError` from the constructor, with the rejected value in the message.

### `WorkflowTools(..., tool_name: Optional[str] = None)`

A new keyword argument; every existing argument keeps its meaning.

- `None` (default): the names stay `run_workflow`, `think` and `analyze`.
- A string: the run tool is registered under exactly that name, and the think and analyze tools (when enabled) under `<tool_name>_think` and `<tool_name>_analyze`. The validation rule above applies to `tool_name` itself.
- Toolkit options that name tools (`requires_confirmation_tools`, `stop_after_tool_call_tools`, `show_result_tools`) refer to the names actually registered.

So `Agent(tools=[WorkflowTools(workflow=a, tool_name="run_blog"), WorkflowTools(workflow=b, tool_name="run_support")])` gives the model two tools, `run_blog` and `run_support`, and each runs its own workflow.

### Description of a run tool

For `WorkflowTools` (with or without `tool_name`) and for every run tool of `MultiWorkflowTools`, the tool's description (the `description` the model receives with the tool definition) starts with `Run the workflow '<workflow.name>'.` and, when the workflow has a `description`, contains that description too. A workflow without a name uses its `id` in that sentence.

### `MultiWorkflowTools`

```python
class MultiWorkflowTools(Toolkit):
    def __init__(
        self,
        workflows: Union[Dict[str, Workflow], List[Workflow]],
        enable_run_workflow: bool = True,
        enable_think: bool = False,
        enable_analyze: bool = False,
        all: bool = False,
        instructions: Optional[str] = None,
        add_instructions: bool = True,
        async_mode: bool = False,
        **kwargs,
    ): ...
```

- The toolkit's name is `multi_workflow_tools`. Extra `**kwargs` go to `Toolkit` as in `WorkflowTools`.
- One run tool per workflow, named `run_workflow_<key>`:
  - With a dict, the key is the dict key, validated by the tool-name rule (the key itself, not the full tool name).
  - With a list, the key is derived from the workflow's `id` if it is set, else its `name`: lower-cased, every run of characters outside `[a-z0-9]` replaced by a single `_`, and leading and trailing `_` removed. So a workflow with id `"Blog Writer-v2"` gives `run_workflow_blog_writer_v2`. A workflow with neither `id` nor `name`, or whose derived key is empty, raises `ValueError`.
  - An empty `workflows`, or two workflows that end up with the same key, raise `ValueError`.
- Each run tool takes the same arguments as `WorkflowTools`' run tool (`input` with `input_data` and optional `additional_data`), runs only its own workflow, and records and returns the result in the same way (`session_state["workflow_results"]`, JSON of `to_dict()`). Async mode uses each workflow's `arun`.
- `enable_think` / `enable_analyze` (or `all`) add one shared `think` tool and one shared `analyze` tool for the whole toolkit, with the same behaviour as `WorkflowTools`' (they record into `session_state["workflow_thoughts"]` and `session_state["workflow_analysis"]`). `enable_run_workflow=False` (and not `all`) registers no run tools.
- The default instructions (when `instructions` is `None`) list every run tool name with the name of the workflow it runs.

The class is importable as `from agno.tools.workflow import MultiWorkflowTools`.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `libs/agno/tests/unit/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
