# Select tools once per turn

`LLMToolSelectorMiddleware` calls its selection model before **every** model call. In a tool loop, a user's single request becomes five or ten main-model calls, and each one pays for another selection call. That call sees only the last user message, which has not changed, so it repeats the same choice, or worse, picks a different set halfway through the task and takes away a tool the agent was in the middle of using.

Add a mode in which the selection is made once per user turn and reused for the rest of that turn.

```python
selector = LLMToolSelectorMiddleware(model="openai:gpt-5.4-mini", max_tools=3, select_per="turn")
agent = create_agent(model, many_tools, middleware=[selector], checkpointer=saver)
```

## What to build

A `select_per` option on `LLMToolSelectorMiddleware` in `langchain/agents/middleware/tool_selection.py`.

## Interface the acceptance tests rely on

```python
class LLMToolSelectorMiddleware(AgentMiddleware):
    def __init__(
        self,
        *,
        model: str | BaseChatModel | None = None,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
        max_tools: int | None = None,
        always_include: list[str] | None = None,
        max_retries: int = 1,
        on_parsing_failure: OnParsingFailure = "error",
        select_per: Literal["model_call", "turn"] = "model_call",
    ) -> None: ...
```

Any other value of `select_per` raises `ValueError` from the constructor.

### `select_per="model_call"`

Today's behaviour, unchanged: a selection before every model call.

### `select_per="turn"`

A *turn* is identified by the last `HumanMessage` in the model request: its `id`, or its content when the `id` is `None`. A new `HumanMessage` starts a new turn.

- On the first model call of a turn, selection runs exactly as it does today (including `max_tools`, `always_include`, retries and `on_parsing_failure`). The names of the selected tools, after all of that, are remembered for the turn.
- On every later model call of the same turn, the selection model is **not** called. The main model is given the request's tools filtered to the remembered names, plus the `always_include` tools, plus any provider tool dicts, in the same way a fresh selection would filter them.
- If a model call needs no selection (no tools to select from), nothing is remembered, and the next call of the turn tries again.
- The remembered selection is kept in the agent's state, not on the middleware instance, so two runs sharing one middleware instance never see each other's selection, and a run that resumes a thread from a checkpointer keeps the selection of its current turn.

Sync and async runs behave the same.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- The package is `libs/langchain_v1`. Run tests from that directory with `uv run --no-sync pytest <test files>`. Do not use `make test`: it starts Docker services.
- Write your own tests under `libs/langchain_v1/tests/unit_tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
