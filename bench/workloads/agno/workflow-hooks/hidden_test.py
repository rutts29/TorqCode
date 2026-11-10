"""Hidden tests: Workflow pre_hooks / post_hooks, with continue_run parity."""

from typing import Any, Dict, List

import pytest

from agno.db.in_memory import InMemoryDb
from agno.exceptions import InputCheckError, OutputCheckError
from agno.hooks import hook
from agno.run.base import RunContext, RunStatus
from agno.workflow.step import Step
from agno.workflow.types import HumanReview, StepInput, StepOutput, WorkflowExecutionInput
from agno.workflow.workflow import Workflow


def _step(log: List[str]):
    def work(step_input: StepInput, run_context: RunContext) -> StepOutput:
        tenant = (run_context.session_state or {}).get("tenant")
        log.append(f"step:{step_input.input}:{tenant}")
        return StepOutput(content=f"done {step_input.input}")

    return work


def _hooks(log: List[str]):
    def pre(run_input, session_state, is_continue, run_output, workflow):
        assert isinstance(run_input, WorkflowExecutionInput)
        assert isinstance(workflow, Workflow)
        assert run_output.run_id
        log.append(f"pre:{is_continue}")
        if not is_continue:
            run_input.input = str(run_input.input).upper()
        session_state["tenant"] = "acme"

    def post(run_output, is_continue, run_id):
        assert run_output.run_id == run_id
        log.append(f"post:{is_continue}:{run_output.status.value.lower()}:{run_output.content}")
        if run_output.status == RunStatus.completed:
            run_output.content = f"{run_output.content} [audited]"

    return pre, post


def test_pre_hook_runs_before_steps_and_post_hook_sees_final_output():
    log: List[str] = []
    pre, post = _hooks(log)
    wf = Workflow(name="wf-hooks", steps=[Step(name="s1", executor=_step(log))], pre_hooks=[pre], post_hooks=[post])
    out = wf.run(input="hello", session_id="s-hooks")

    assert log[0] == "pre:False"
    assert log[1] == "step:HELLO:acme"
    assert log[2] == "post:False:completed:done HELLO"
    assert len(log) == 3
    assert out.status == RunStatus.completed
    assert out.content == "done HELLO [audited]"


def test_hooks_on_callable_steps_and_hook_arguments_by_name():
    seen: Dict[str, Any] = {}

    def body(execution_input: WorkflowExecutionInput) -> str:
        seen["body_input"] = execution_input.input
        seen["body_extra"] = dict(execution_input.additional_data or {})
        return "custom done"

    def pre(run_input, run_context, dependencies, metadata, user_id, session_id):
        seen["pre"] = (run_context.run_id, dependencies, metadata, user_id, session_id)
        run_input.additional_data = {"injected": True}

    def post(**kwargs):
        seen["post_keys"] = set(kwargs)
        seen["post_content"] = kwargs["run_output"].content

    wf = Workflow(name="wf-callable", steps=body, pre_hooks=[pre], post_hooks=[post])
    out = wf.run(input="x", user_id="u1", session_id="s-call", dependencies={"k": 1}, metadata={"m": 2})

    assert out.content == "custom done"
    assert seen["body_input"] == "x"
    assert seen["body_extra"] == {"injected": True}
    assert seen["pre"] == (out.run_id, {"k": 1}, {"m": 2}, "u1", "s-call")
    expected = {
        "workflow",
        "run_context",
        "session_state",
        "dependencies",
        "metadata",
        "run_id",
        "session_id",
        "user_id",
        "run_input",
        "run_output",
        "is_continue",
    }
    assert expected <= seen["post_keys"]
    assert seen["post_content"] == "custom done"


def test_streaming_runs_hooks_around_the_events():
    log: List[str] = []
    pre, post = _hooks(log)
    wf = Workflow(name="wf-stream", steps=[Step(name="s1", executor=_step(log))], pre_hooks=[pre], post_hooks=[post])
    for event in wf.run(input="hi", session_id="s-stream", stream=True, stream_events=True):
        log.append(f"event:{type(event).__name__}")

    pre_i = log.index("pre:False")
    step_i = log.index("step:HI:acme")
    assert pre_i < step_i
    assert log[-1] == "post:False:completed:done HI"
    assert any(x.startswith("event:") for x in log[step_i:-1])
    assert sum(1 for x in log if x.startswith("post:")) == 1


async def test_async_run_awaits_async_hooks_and_streams():
    log: List[str] = []

    async def apre(run_input, session_state):
        log.append("apre")
        session_state["tenant"] = "async-co"

    def spre(run_input):
        log.append("spre")

    async def apost(run_output):
        log.append(f"apost:{run_output.content}")

    wf = Workflow(
        name="wf-async", steps=[Step(name="s1", executor=_step(log))], pre_hooks=[apre, spre], post_hooks=[apost]
    )
    out = await wf.arun(input="a", session_id="s-async")
    assert log == ["apre", "spre", "step:a:async-co", "apost:done a"]
    assert out.status == RunStatus.completed

    log.clear()
    events = [e async for e in wf.arun(input="b", session_id="s-async2", stream=True, stream_events=True)]
    assert events
    assert log == ["apre", "spre", "step:b:async-co", "apost:done b"]


def test_sync_run_skips_async_hooks():
    log: List[str] = []

    async def apre():
        log.append("apre")

    def spre():
        log.append("spre")

    def spost():
        log.append("spost")

    wf = Workflow(
        name="wf-skip", steps=[Step(name="s1", executor=_step(log))], pre_hooks=[apre, spre], post_hooks=[spost]
    )
    out = wf.run(input="z", session_id="s-skip")
    assert out.status == RunStatus.completed
    assert log == ["spre", "step:z:None", "spost"]


def _gated(log: List[str], **kwargs) -> Workflow:
    pre, post = _hooks(log)
    return Workflow(
        id="wf-gated",
        name="wf-gated",
        db=kwargs.pop("db"),
        steps=[Step(name="gated", executor=_step(log), human_review=HumanReview(requires_confirmation=True))],
        pre_hooks=[pre],
        post_hooks=[post],
    )


def test_continue_run_reruns_hooks_with_is_continue_on_a_fresh_instance():
    db = InMemoryDb()
    log: List[str] = []
    first = _gated(log, db=db)
    paused = first.run(input="go", session_id="s-cont")
    assert paused.status == RunStatus.paused
    assert log == ["pre:False", f"post:False:paused:{paused.content}"]

    log.clear()
    fresh = _gated(log, db=db)
    req = paused.step_requirements[0]
    req.confirm()
    done = fresh.continue_run(paused, step_requirements=[req], session_id="s-cont")
    assert done.status == RunStatus.completed
    assert log[0] == "pre:True"
    assert log[1] == "step:GO:acme"
    assert log[2] == "post:True:completed:done GO"
    assert done.content == "done GO [audited]"


async def test_acontinue_run_reruns_hooks_and_rejection_runs_none():
    db = InMemoryDb()
    log: List[str] = []
    wf = _gated(log, db=db)
    paused = await wf.arun(input="go", session_id="s-acont")
    assert paused.status == RunStatus.paused
    log.clear()
    req = paused.step_requirements[0]
    req.confirm()
    done = await wf.acontinue_run(paused, step_requirements=[req], session_id="s-acont")
    assert done.status == RunStatus.completed
    assert log[0] == "pre:True"
    assert log[-1] == "post:True:completed:done GO"

    log2: List[str] = []
    wf2 = Workflow(
        id="wf-rej",
        name="wf-rej",
        db=InMemoryDb(),
        steps=[
            Step(
                name="g", executor=_step(log2), human_review=HumanReview(requires_confirmation=True, on_reject="cancel")
            )
        ],
        pre_hooks=[lambda: log2.append("pre")],
        post_hooks=[lambda: log2.append("post")],
    )
    p2 = wf2.run(input="go", session_id="s-rej")
    assert log2 == ["pre", "post"]
    r2 = p2.step_requirements[0]
    r2.reject()
    cancelled = wf2.continue_run(p2, step_requirements=[r2], session_id="s-rej")
    assert cancelled.status == RunStatus.cancelled
    assert log2 == ["pre", "post"]


def test_check_errors_stop_the_run_and_other_errors_are_logged():
    log: List[str] = []

    def deny(run_input):
        if run_input.input == "forbidden":
            raise InputCheckError("tenant not allowed")

    def broken():
        raise RuntimeError("audit sink down")

    wf = Workflow(name="wf-deny", steps=[Step(name="s1", executor=_step(log))], pre_hooks=[broken, deny])
    with pytest.raises(InputCheckError):
        wf.run(input="forbidden", session_id="s-deny")
    assert log == []

    with pytest.raises(InputCheckError):
        for _ in wf.run(input="forbidden", session_id="s-deny2", stream=True):
            pass
    assert log == []

    ok = wf.run(input="fine", session_id="s-deny3")
    assert ok.status == RunStatus.completed
    assert log == ["step:fine:None"]

    def block_output(run_output):
        raise OutputCheckError("leaks secrets")

    wf2 = Workflow(name="wf-out", steps=[Step(name="s1", executor=_step(log))], post_hooks=[broken, block_output])
    with pytest.raises(OutputCheckError):
        wf2.run(input="x", session_id="s-out")


async def test_background_hooks_go_to_background_tasks():
    calls: List[Any] = []

    class _Tasks:
        def add_task(self, fn, **kwargs):
            calls.append((fn, kwargs))

    log: List[str] = []

    @hook(run_in_background=True)
    def audit(run_output, session_state):
        log.append("audit-inline")

    def inline(session_state):
        session_state["tenant"] = "bg"
        log.append("inline")

    wf = Workflow(name="wf-bg", steps=[Step(name="s1", executor=_step(log))], pre_hooks=[inline], post_hooks=[audit])
    out = wf.run(input="q", session_id="s-bg", background_tasks=_Tasks())
    assert out.status == RunStatus.completed
    assert "audit-inline" not in log
    assert len(calls) == 1
    fn, kwargs = calls[0]
    assert fn is audit
    assert set(kwargs) == {"run_output", "session_state"}
    assert kwargs["session_state"]["tenant"] == "bg"

    log.clear()
    await wf.arun(input="q", session_id="s-bg2")
    assert log == ["inline", "step:q:bg", "audit-inline"]
