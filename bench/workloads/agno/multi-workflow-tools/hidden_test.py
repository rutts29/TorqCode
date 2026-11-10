"""Hidden tests: several workflows as tools on one agent (WorkflowTools(tool_name=...), MultiWorkflowTools)."""

import json
from typing import Any, AsyncIterator, Dict, Iterator, List

import pytest

from agno.agent import Agent
from agno.models.base import Model
from agno.models.response import ModelResponse
from agno.workflow.types import StepInput, StepOutput
from agno.workflow.workflow import Workflow


class _ToolCallingModel(Model):
    """Offline model: each turn is a list of (tool_name, args) to call, or a final text."""

    def __init__(self, script: List[Any]):
        super().__init__(id="scripted", name="scripted", provider="test")
        self._script = list(script)
        self._i = 0
        self.seen_tools: List[List[Dict[str, Any]]] = []

    def __deepcopy__(self, memo):
        return self

    def _next(self, kwargs) -> ModelResponse:
        self.seen_tools.append(list(kwargs.get("tools") or []))
        turn = self._script[min(self._i, len(self._script) - 1)]
        self._i += 1
        if isinstance(turn, str):
            return ModelResponse(role="assistant", content=turn)
        r = ModelResponse(role="assistant")
        r.tool_calls = [
            {"id": f"call-{self._i}-{n}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
            for n, (name, args) in enumerate(turn)
        ]
        return r

    def invoke(self, *a, **k):
        return self._next(k)

    async def ainvoke(self, *a, **k):
        return self._next(k)

    def invoke_stream(self, *a, **k) -> Iterator[ModelResponse]:
        yield self._next(k)

    async def ainvoke_stream(self, *a, **k) -> AsyncIterator[ModelResponse]:
        yield self._next(k)

    def _parse_provider_response(self, response: Any, **k) -> ModelResponse:
        return response

    def _parse_provider_response_delta(self, response: Any) -> ModelResponse:
        return response


def _offered(model: _ToolCallingModel) -> Dict[str, str]:
    """name -> description of the tools offered on the first model call."""
    out = {}
    for t in model.seen_tools[0]:
        fn = t.get("function", t)
        out[fn["name"]] = fn.get("description") or ""
    return out


def _workflow(label: str, calls: List[str], **kwargs) -> Workflow:
    def step(step_input: StepInput) -> StepOutput:
        calls.append(f"{label}:{step_input.input}")
        return StepOutput(content=f"{label.upper()} DONE {step_input.input}")

    return Workflow(steps=[step], telemetry=False, **kwargs)


def _tool_results(response) -> Dict[str, str]:
    return {t.tool_name: str(t.result) for t in response.tools or []}


def test_two_workflow_tools_with_explicit_names_are_both_callable():
    from agno.tools.workflow import WorkflowTools

    calls: List[str] = []
    blog = _workflow("blog", calls, name="Blog", id="wf-blog")
    support = _workflow("support", calls, name="Support", id="wf-support")
    model = _ToolCallingModel(
        [
            [("run_blog", {"input": {"input_data": "cats"}}), ("run_support", {"input": {"input_data": "printer"}})],
            "done",
        ]
    )
    agent = Agent(
        model=model,
        tools=[
            WorkflowTools(workflow=blog, tool_name="run_blog"),
            WorkflowTools(workflow=support, tool_name="run_support"),
        ],
        telemetry=False,
    )
    response = agent.run("go", session_state={})

    offered = _offered(model)
    assert "run_blog" in offered and "run_support" in offered
    assert "run_workflow" not in offered
    assert sorted(calls) == ["blog:cats", "support:printer"]
    results = _tool_results(response)
    assert "BLOG DONE cats" in results["run_blog"]
    assert "SUPPORT DONE printer" in results["run_support"]
    assert response.content == "done"


def test_tool_name_also_renames_think_and_analyze_and_default_names_are_kept():
    from agno.tools.workflow import WorkflowTools

    calls: List[str] = []
    wf = _workflow("blog", calls, name="Blog")
    named = WorkflowTools(workflow=wf, tool_name="run_blog", all=True)
    assert set(named.functions) == {"run_blog", "run_blog_think", "run_blog_analyze"}

    default = WorkflowTools(workflow=wf, all=True)
    assert set(default.functions) == {"run_workflow", "think", "analyze"}

    gated = WorkflowTools(workflow=wf, tool_name="run_blog", all=True, requires_confirmation_tools=["run_blog"])
    assert gated.functions["run_blog"].requires_confirmation
    assert not gated.functions["run_blog_think"].requires_confirmation

    async_named = WorkflowTools(workflow=wf, tool_name="run_blog", enable_think=True, async_mode=True)
    assert set(async_named.get_async_functions()) == {"run_blog", "run_blog_think"}


def test_invalid_tool_names_are_rejected():
    from agno.tools.workflow import MultiWorkflowTools, WorkflowTools

    calls: List[str] = []
    wf = _workflow("blog", calls, name="Blog")
    ok = WorkflowTools(workflow=wf, tool_name="run-blog_2")
    assert "run-blog_2" in ok.functions

    for bad in ["has space", "", "x" * 65, "dot.name", "slash/name"]:
        with pytest.raises(ValueError) as exc:
            WorkflowTools(workflow=wf, tool_name=bad)
        if bad:
            assert bad in str(exc.value)

    good = MultiWorkflowTools(workflows={"blog": wf})
    assert "run_workflow_blog" in good.functions
    with pytest.raises(ValueError) as exc:
        MultiWorkflowTools(workflows={"bad key": wf})
    assert "bad key" in str(exc.value)


def test_run_tool_description_names_the_workflow():
    from agno.tools.workflow import MultiWorkflowTools, WorkflowTools

    calls: List[str] = []
    blog = _workflow("blog", calls, name="Blog", description="Writes a blog post about a topic.")
    triage = _workflow("triage", calls, id="triage-flow")
    model = _ToolCallingModel(["done"])
    agent = Agent(
        model=model,
        tools=[WorkflowTools(workflow=blog), MultiWorkflowTools(workflows={"triage": triage})],
        telemetry=False,
    )
    agent.run("hello")
    offered = _offered(model)
    assert offered["run_workflow"].startswith("Run the workflow 'Blog'.")
    assert "Writes a blog post about a topic." in offered["run_workflow"]
    assert offered["run_workflow_triage"].startswith("Run the workflow 'triage-flow'.")


def test_multi_workflow_tools_dict_runs_only_the_chosen_workflow():
    from agno.tools.workflow import MultiWorkflowTools

    calls: List[str] = []
    blog = _workflow("blog", calls, name="Blog")
    support = _workflow("support", calls, name="Support")
    toolkit = MultiWorkflowTools(workflows={"blog": blog, "support": support})
    assert toolkit.name == "multi_workflow_tools"
    assert set(toolkit.functions) == {"run_workflow_blog", "run_workflow_support"}

    model = _ToolCallingModel(
        [[("run_workflow_support", {"input": {"input_data": "printer jam", "additional_data": {"floor": 3}}})], "ok"]
    )
    agent = Agent(model=model, tools=[toolkit], telemetry=False)
    response = agent.run("help", session_state={})

    assert calls == ["support:printer jam"]
    result = json.loads(_tool_results(response)["run_workflow_support"])
    assert "SUPPORT DONE printer jam" in json.dumps(result)
    state = response.session_state or {}
    assert len(state["workflow_results"]) == 1
    assert "SUPPORT DONE printer jam" in json.dumps(state["workflow_results"][0])
    instructions = toolkit.instructions or ""
    assert "run_workflow_blog" in instructions and "Blog" in instructions
    assert "run_workflow_support" in instructions and "Support" in instructions


def test_multi_workflow_tools_list_derives_keys_and_rejects_bad_sets():
    from agno.tools.workflow import MultiWorkflowTools

    calls: List[str] = []
    a = _workflow("a", calls, id="Blog Writer-v2", name="Ignored Name")
    b = _workflow("b", calls, name="  Support -- Triage!! ")
    toolkit = MultiWorkflowTools(workflows=[a, b])
    assert set(toolkit.functions) == {"run_workflow_blog_writer_v2", "run_workflow_support_triage"}

    with pytest.raises(ValueError):
        MultiWorkflowTools(workflows=[])
    with pytest.raises(ValueError):
        MultiWorkflowTools(workflows={})
    with pytest.raises(ValueError):
        MultiWorkflowTools(workflows=[_workflow("c", calls, name="Same"), _workflow("d", calls, id="same")])
    with pytest.raises(ValueError):
        MultiWorkflowTools(workflows=[_workflow("e", calls)])
    with pytest.raises(ValueError):
        MultiWorkflowTools(workflows=[_workflow("f", calls, name="!!!")])


def test_multi_workflow_tools_shares_one_think_and_analyze():
    from agno.tools.workflow import MultiWorkflowTools

    calls: List[str] = []
    toolkit = MultiWorkflowTools(
        workflows={"blog": _workflow("blog", calls, name="Blog"), "support": _workflow("s", calls, name="Support")},
        all=True,
    )
    assert set(toolkit.functions) == {"run_workflow_blog", "run_workflow_support", "think", "analyze"}

    no_run = MultiWorkflowTools(
        workflows={"blog": _workflow("b2", calls, name="Blog")}, enable_think=True, enable_run_workflow=False
    )
    assert set(no_run.functions) == {"think"}

    model = _ToolCallingModel([[("think", {"thought": "pick blog"}), ("analyze", {"analysis": "fine"})], "ok"])
    agent = Agent(model=model, tools=[toolkit], telemetry=False)
    response = agent.run("x", session_state={})
    state = response.session_state or {}
    assert state["workflow_thoughts"] == ["pick blog"]
    assert state["workflow_analysis"] == ["fine"]
    assert calls == []


async def test_async_mode_runs_each_workflow_with_arun():
    from agno.tools.workflow import MultiWorkflowTools, WorkflowTools

    calls: List[str] = []
    blog = _workflow("blog", calls, name="Blog")
    support = _workflow("support", calls, name="Support")
    news = _workflow("news", calls, name="News")
    multi = MultiWorkflowTools(workflows=[blog, support], async_mode=True)
    single = WorkflowTools(workflow=news, tool_name="run_news", async_mode=True)
    assert set(multi.get_async_functions()) == {"run_workflow_blog", "run_workflow_support"}

    model = _ToolCallingModel(
        [
            [
                ("run_workflow_blog", {"input": {"input_data": "a"}}),
                ("run_workflow_support", {"input": {"input_data": "b"}}),
                ("run_news", {"input": {"input_data": "c"}}),
            ],
            "done",
        ]
    )
    agent = Agent(model=model, tools=[multi, single], telemetry=False)
    response = await agent.arun("go", session_state={})
    assert sorted(calls) == ["blog:a", "news:c", "support:b"]
    assert len((response.session_state or {})["workflow_results"]) == 3
