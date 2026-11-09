"""Hidden tests for the plan-and-execute module, written from the task's prompt."""

import asyncio

import pytest

import dspy
from dspy.utils.dummies import DummyLM


def types():
    from dspy.predict import plan_and_execute

    return plan_and_execute


def make_tools(log):
    def add(a: int, b: int) -> int:
        """Add two integers."""
        log.append(("add", a, b))
        return a + b

    def shout(text: str) -> str:
        """Upper-case a text."""
        log.append(("shout", text))
        return text.upper()

    def explode(reason: str) -> str:
        """Always fails."""
        log.append(("explode", reason))
        raise RuntimeError(f"boom: {reason}")

    return [add, shout, explode]


def plan(*steps):
    return {"plan": [{"tool": name, "args": args} for name, args in steps]}


def test_module_shape_and_predictor_signatures():
    agent = dspy.PlanAndExecute("question -> answer", tools=make_tools([]))
    named = dict(agent.named_predictors())
    assert set(named) == {"planner", "synthesizer"}

    planner = agent.planner.signature
    assert list(planner.input_fields) == ["question", "previous_steps"]
    assert list(planner.output_fields) == ["plan"]
    for tool in ("add", "shout", "explode"):
        assert tool in planner.instructions

    synthesizer = agent.synthesizer.signature
    assert list(synthesizer.input_fields) == ["question", "steps"]
    assert list(synthesizer.output_fields) == ["answer"]


def test_constructor_rejects_duplicate_tools_and_reserved_outputs():
    assert dspy.PlanAndExecute("q -> a", tools=[dspy.Tool(lambda x: x, name="echo")]).max_steps == 10
    with pytest.raises(ValueError):
        dspy.PlanAndExecute("q -> a", tools=[dspy.Tool(lambda x: x, name="echo"), dspy.Tool(lambda y: y, name="echo")])
    for reserved in ("plan", "steps"):
        with pytest.raises(ValueError):
            dspy.PlanAndExecute(f"q -> {reserved}", tools=[])


def test_plan_runs_all_steps_without_further_lm_calls():
    log = []
    lm = DummyLM([plan(("add", {"a": 2, "b": 3}), ("shout", {"text": "hi"})), {"answer": "5 HI"}])
    agent = dspy.PlanAndExecute("question -> answer", tools=make_tools(log))
    with dspy.context(lm=lm):
        result = agent(question="q")

    assert log == [("add", 2, 3), ("shout", "hi")]
    assert len(lm.history) == 2
    assert result.answer == "5 HI"
    step_result, plan_step = types().StepResult, types().PlanStep
    assert result.steps == [
        step_result(tool="add", args={"a": 2, "b": 3}, result=5, error=None),
        step_result(tool="shout", args={"text": "hi"}, result="HI", error=None),
    ]
    assert result.plan == [plan_step(tool="add", args={"a": 2, "b": 3}), plan_step(tool="shout", args={"text": "hi"})]
    # The synthesizer saw the step results.
    assert "HI" in str(lm.history[-1]["messages"])


def test_failure_triggers_one_replan_with_previous_steps():
    log = []
    lm = DummyLM(
        [
            plan(("add", {"a": 1, "b": 1}), ("explode", {"reason": "first"}), ("shout", {"text": "never"})),
            plan(("shout", {"text": "again"})),
            {"answer": "done"},
        ]
    )
    agent = dspy.PlanAndExecute("question -> answer", tools=make_tools(log), max_replans=1)
    with dspy.context(lm=lm):
        result = agent(question="q")

    assert log == [("add", 1, 1), ("explode", "first"), ("shout", "again")]
    assert [s.tool for s in result.steps] == ["add", "explode", "shout"]
    assert result.steps[1].result is None and "boom: first" in result.steps[1].error
    assert result.steps[2].result == "AGAIN" and result.steps[2].error is None
    assert [p.tool for p in result.plan] == ["shout"]
    assert len(lm.history) == 3
    # The second planner call was shown the failure.
    assert "boom: first" in str(lm.history[1]["messages"])


def test_no_replans_left_stops_and_unknown_tool_error():
    log = []
    lm = DummyLM([plan(("teleport", {"where": "mars"}), ("add", {"a": 1, "b": 2})), {"answer": "gave up"}])
    agent = dspy.PlanAndExecute("question -> answer", tools=make_tools(log), max_replans=0)
    with dspy.context(lm=lm):
        result = agent(question="q")

    assert log == []
    assert len(result.steps) == 1
    assert result.steps[0].tool == "teleport"
    assert result.steps[0].error == "Unknown tool: teleport"
    assert result.answer == "gave up"
    assert len(lm.history) == 2

    lm = DummyLM(
        [
            plan(("explode", {"reason": "a"})),
            plan(("explode", {"reason": "b"})),
            plan(("explode", {"reason": "c"})),
            {"answer": "x"},
        ]
    )
    agent = dspy.PlanAndExecute("question -> answer", tools=make_tools(log), max_replans=2)
    with dspy.context(lm=lm):
        result = agent(question="q")
    assert [s.args["reason"] for s in result.steps] == ["a", "b", "c"]
    assert len(lm.history) == 4


def test_bad_arguments_fail_the_step():
    log = []
    lm = DummyLM([plan(("add", {"a": 1})), {"answer": "x"}])
    agent = dspy.PlanAndExecute("question -> answer", tools=make_tools(log), max_replans=0)
    with dspy.context(lm=lm):
        result = agent(question="q")
    assert log == []
    assert result.steps[0].tool == "add" and result.steps[0].error


def test_max_steps_caps_executions_across_plans():
    log = []
    lm = DummyLM(
        [
            plan(("shout", {"text": "a"}), ("explode", {"reason": "r"})),
            plan(("shout", {"text": "b"}), ("shout", {"text": "c"}), ("shout", {"text": "d"})),
            {"answer": "x"},
        ]
    )
    agent = dspy.PlanAndExecute("question -> answer", tools=make_tools(log), max_steps=3, max_replans=3)
    with dspy.context(lm=lm):
        result = agent(question="q")
    assert [s.tool for s in result.steps] == ["shout", "explode", "shout"]
    assert log[-1] == ("shout", "b")
    assert len(lm.history) == 3


def test_async_call_uses_the_same_flow():
    log = []

    async def fetch(key: str) -> str:
        """Fetch a value."""
        log.append(("fetch", key))
        return f"value-{key}"

    lm = DummyLM([plan(("fetch", {"key": "k1"}), ("add", {"a": 4, "b": 5})), {"answer": "ok"}])
    agent = dspy.PlanAndExecute("question -> answer", tools=[fetch, *make_tools(log)])

    async def run():
        with dspy.context(lm=lm):
            return await agent.acall(question="q")

    result = asyncio.run(run())
    assert log == [("fetch", "k1"), ("add", 4, 5)]
    assert [s.result for s in result.steps] == ["value-k1", 9]
    assert result.answer == "ok"
