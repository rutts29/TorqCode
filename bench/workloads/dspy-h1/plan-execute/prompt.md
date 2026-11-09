# A plan-and-execute agent module

`dspy.ReAct` asks the model for every single tool call: one LM call per step, each re-reading the whole trajectory. Many agent tasks are better served by the plan-first pattern: one LM call writes the whole plan as a list of tool calls, the program runs them without asking the model again, the model is consulted again only if a step fails, and one last call writes the answer from the results. Add that pattern as a module.

```python
agent = dspy.PlanAndExecute("question -> answer", tools=[search, calculator], max_steps=8, max_replans=1)
result = agent(question="What is the population of Tokyo divided by 1000?")
print(result.answer)
for step in result.steps:
    print(step.tool, step.args, step.result, step.error)
```

## What to build

A new module `dspy/predict/plan_and_execute.py`, exported as `dspy.PlanAndExecute` (through `dspy/predict/__init__.py`). Reuse `dspy.Tool` for tools, the way `dspy.ReAct` in `dspy/predict/react.py` does.

## Interface the acceptance tests rely on

### Data types in `dspy.predict.plan_and_execute`

```python
class PlanStep(pydantic.BaseModel):
    tool: str
    args: dict[str, Any] = {}

class StepResult(pydantic.BaseModel):
    tool: str
    args: dict[str, Any]
    result: Any = None
    error: str | None = None
```

### `PlanAndExecute(signature, tools, max_steps=10, max_replans=1)`

- `signature` is a signature or a signature string; `tools` is a list of functions, callable objects or `dspy.Tool`s. Two tools with the same name raise `ValueError`. A signature with an output field named `plan` or `steps` raises `ValueError`, because the result carries those names.
- `max_steps` caps the number of tool executions in one call, across all plans. `max_replans` is how many times the planner may be asked again after a failed step; `0` means never.
- The module has exactly two predictors, as attributes, so optimizers see them:
  - `planner`: a `dspy.Predict` whose signature has the user signature's input fields, then an input field `previous_steps: list[StepResult]`, then a single output field `plan: list[PlanStep]`. Its instructions tell the model which tools exist (with their descriptions and arguments) and that `previous_steps` holds what already ran.
  - `synthesizer`: a `dspy.Predict` whose signature has the user signature's input fields, then an input field `steps: list[StepResult]`, then the user signature's output fields.

### What one call does

1. Call `planner` with the inputs and `previous_steps=[]`.
2. Run the plan's steps in order. Each step calls the tool named `tool` with `args` as keyword arguments, and appends a `StepResult` with the tool's return value as `result` (`error` is `None`). Steps are run by the program: the LM is not called between steps.
3. A step fails if its tool name is unknown, if the arguments are rejected, or if the tool raises. A failed step is recorded as a `StepResult` with `result=None` and an `error` string; for an unknown tool the string is `Unknown tool: <name>`, otherwise it contains the exception's message. After a failure, the rest of that plan is not run. If replans remain, call `planner` again with the same inputs and `previous_steps` set to every `StepResult` so far, and run the new plan from its first step in the same way. Otherwise go to step 5.
4. When `max_steps` tool executions have happened, stop: the remaining steps are not run and are not recorded. Failed steps count as executions.
5. Call `synthesizer` with the inputs and `steps` set to every `StepResult`, in execution order.
6. Return a `dspy.Prediction` with the synthesizer's output fields, plus `plan`, the last plan the planner returned (a list of `PlanStep`), and `steps`, the list of every `StepResult`.

The planner's and synthesizer's LM calls go through the configured LM as any `dspy.Predict` does. `acall` / `aforward` do the same with the predictors' async paths and with `Tool.acall` for each step.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
