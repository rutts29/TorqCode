"""Hidden tests for tool approval in ReAct, written from the task's prompt."""

import pytest

import dspy
from dspy.utils import DummyLM


def approval_types():
    from dspy.adapters.types.tool import ToolApprovalDecision, ToolApprovalRequest

    return ToolApprovalRequest, ToolApprovalDecision


def turn(*calls):
    return {
        "next_thought": "Thinking.",
        "tool_calls": dspy.ToolCalls.from_dict_list([{"name": name, "args": args} for name, args in calls]),
    }


def script(*calls):
    """One turn per call, then submit."""
    return DummyLM([*[turn(call) for call in calls], turn(("submit", {"answer": "done"}))])


class Workbench:
    def __init__(self):
        self.deleted = []
        self.searched = []

    def delete(self, path: str) -> str:
        """Delete a file."""
        self.deleted.append(path)
        return f"deleted {path}"

    def search(self, query: str) -> str:
        """Search."""
        self.searched.append(query)
        return f"found {query}"

    def tools(self):
        return [dspy.Tool(self.delete, name="delete", requires_approval=True), dspy.Tool(self.search, name="search")]


def results_of(prediction, turn_index):
    calls = prediction.history.messages[turn_index]["tool_calls"]
    return calls.tool_call_results.tool_call_results


def test_tool_flag_defaults_to_false_and_direct_calls_do_not_ask():
    bench = Workbench()
    guarded, plain = bench.tools()
    assert guarded.requires_approval is True
    assert plain.requires_approval is False
    assert guarded(path="x") == "deleted x"
    assert "requires_approval" not in str(guarded.as_function_tool())
    assert "requires_approval" not in str(guarded)


def test_constructor_refuses_a_guarded_tool_without_an_approver():
    bench = Workbench()
    with pytest.raises(ValueError, match="delete"):
        dspy.ReAct("question -> answer", tools=bench.tools())
    assert dspy.ReAct("question -> answer", tools=bench.tools(), approve_tool=lambda request: True) is not None


def test_approved_call_runs_and_the_approver_sees_the_call():
    bench = Workbench()
    request_cls, _ = approval_types()
    seen = []

    def approve(request):
        seen.append(request)
        return True

    with dspy.context(lm=script(("delete", {"path": "a.txt"}))):
        result = dspy.ReAct("question -> answer", tools=bench.tools(), approve_tool=approve)(question="q")

    assert result.answer == "done"
    assert bench.deleted == ["a.txt"]
    assert len(seen) == 1
    assert isinstance(seen[0], request_cls)
    assert seen[0].tool_name == "delete"
    assert seen[0].args == {"path": "a.txt"}
    assert seen[0].tool_call_id == result.history.messages[0]["tool_calls"].tool_calls[0].id


def test_approver_is_not_asked_about_other_tools_or_submit():
    bench = Workbench()
    seen = []

    def approve(request):
        seen.append(request.tool_name)
        return True

    with dspy.context(lm=script(("search", {"query": "x"}), ("delete", {"path": "y"}))):
        result = dspy.ReAct("question -> answer", tools=bench.tools(), approve_tool=approve)(question="q")

    assert result.answer == "done"
    assert seen == ["delete"]
    assert bench.searched == ["x"]


def test_false_denies_the_call_and_the_loop_continues():
    bench = Workbench()
    with dspy.context(lm=script(("delete", {"path": "a.txt"}))):
        result = dspy.ReAct("question -> answer", tools=bench.tools(), approve_tool=lambda request: False)(question="q")

    assert bench.deleted == []
    assert result.answer == "done"
    assert result.termination_reason == "submit"
    denied = results_of(result, 0)[0]
    assert denied.is_error is True
    assert denied.value == "Tool call denied."


def test_denied_decision_gives_the_model_the_reason():
    bench = Workbench()
    _, decision = approval_types()
    lm = script(("delete", {"path": "a.txt"}))
    with dspy.context(lm=lm):
        result = dspy.ReAct(
            "question -> answer",
            tools=bench.tools(),
            approve_tool=lambda request: decision(approved=False, reason="the operator said no"),
        )(question="q")

    assert bench.deleted == []
    denied = results_of(result, 0)[0]
    assert denied.is_error is True
    assert denied.value == "Tool call denied: the operator said no"
    assert "the operator said no" in str(lm.history[1]["messages"])


def test_decision_can_correct_the_arguments_and_history_keeps_the_original():
    bench = Workbench()
    _, decision = approval_types()
    with dspy.context(lm=script(("delete", {"path": "/etc/passwd"}))):
        result = dspy.ReAct(
            "question -> answer",
            tools=bench.tools(),
            approve_tool=lambda request: decision(approved=True, args={"path": "safe.txt"}),
        )(question="q")

    assert bench.deleted == ["safe.txt"]
    call = result.history.messages[0]["tool_calls"].tool_calls[0]
    assert call.args == {"path": "/etc/passwd"}
    assert results_of(result, 0)[0].value == "deleted safe.txt"
    assert results_of(result, 0)[0].is_error is False


def test_approved_decision_without_args_keeps_the_models_arguments():
    bench = Workbench()
    _, decision = approval_types()
    with dspy.context(lm=script(("delete", {"path": "a.txt"}))):
        dspy.ReAct("question -> answer", tools=bench.tools(), approve_tool=lambda request: decision(approved=True))(
            question="q"
        )
    assert bench.deleted == ["a.txt"]


def test_approver_exception_counts_as_a_denial():
    bench = Workbench()

    def approve(request):
        raise RuntimeError("no operator on duty")

    with dspy.context(lm=script(("delete", {"path": "a.txt"}))):
        result = dspy.ReAct("question -> answer", tools=bench.tools(), approve_tool=approve)(question="q")

    assert bench.deleted == []
    assert result.answer == "done"
    assert results_of(result, 0)[0].value == "Tool call denied: no operator on duty"


def test_several_calls_in_one_turn_are_decided_in_order():
    bench = Workbench()
    seen = []

    def approve(request):
        seen.append(request.args["path"])
        return request.args["path"] != "b"

    lm = DummyLM(
        [
            turn(("delete", {"path": "a"}), ("delete", {"path": "b"}), ("search", {"query": "c"})),
            turn(("submit", {"answer": "done"})),
        ]
    )
    with dspy.context(lm=lm):
        result = dspy.ReAct("question -> answer", tools=bench.tools(), approve_tool=approve)(question="q")

    assert seen == ["a", "b"]
    assert bench.deleted == ["a"]
    assert bench.searched == ["c"]
    assert [r.is_error for r in results_of(result, 0)] == [False, True, False]


@pytest.mark.anyio
async def test_async_call_awaits_a_coroutine_approver():
    bench = Workbench()
    _, decision = approval_types()

    async def approve(request):
        return decision(approved=False, reason="async no")

    with dspy.context(lm=script(("delete", {"path": "a.txt"}))):
        result = await dspy.ReAct("question -> answer", tools=bench.tools(), approve_tool=approve).acall(question="q")

    assert bench.deleted == []
    assert results_of(result, 0)[0].value == "Tool call denied: async no"


@pytest.mark.anyio
async def test_async_call_accepts_a_plain_approver_and_runs_async_tools():
    calls = []

    async def fetch(url: str) -> str:
        """Fetch."""
        calls.append(url)
        return "body"

    with dspy.context(lm=script(("fetch", {"url": "u"}))):
        result = await dspy.ReAct(
            "question -> answer",
            tools=[dspy.Tool(fetch, name="fetch", requires_approval=True)],
            approve_tool=lambda request: True,
        ).acall(question="q")

    assert calls == ["u"]
    assert results_of(result, 0)[0].value == "body"


def test_sync_call_refuses_a_coroutine_approver():
    bench = Workbench()

    async def approve(request):
        return True

    with dspy.context(lm=script(("delete", {"path": "a.txt"}))):
        agent = dspy.ReAct("question -> answer", tools=bench.tools(), approve_tool=approve)
        with pytest.raises(TypeError):
            agent(question="q")
    assert bench.deleted == []
