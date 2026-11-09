"""Hidden tests for system input fields, written from the task's prompt."""

import pytest

import dspy
from dspy.utils.dummies import DummyLM

HEADER = "\n\nContext that applies to every request:"


class Answer(dspy.Signature):
    """Answer the customer's question."""

    policy: str = dspy.InputField(system=True, desc="The tenant's support policy")
    question: str = dspy.InputField()
    rules: list[str] = dspy.InputField(system=True)
    answer: str = dspy.OutputField()


def without_system():
    return Answer.delete("policy").delete("rules")


ADAPTERS = (dspy.ChatAdapter, dspy.JSONAdapter, dspy.XMLAdapter)


def test_declaration_and_system_fields_property():
    assert Answer.input_fields["policy"].json_schema_extra["system"] is True
    assert list(Answer.system_fields) == ["policy", "rules"]
    assert list(Answer.input_fields) == ["policy", "question", "rules"]
    assert dspy.Signature("question -> answer").system_fields == {}
    assert dspy.OutputField(desc="fine") is not None
    with pytest.raises(ValueError):
        dspy.OutputField(system=True)


def test_system_message_gets_the_context_section_and_nothing_else_changes():
    inputs = {"policy": "Refunds within 30 days.", "question": "Can I get a refund?", "rules": ["be kind", "be brief"]}
    for adapter_cls in ADAPTERS:
        adapter = adapter_cls()
        prompt = adapter.format(Answer, demos=[], inputs=inputs)
        expected_base = adapter.format_system_message(without_system())
        expected = (
            expected_base + HEADER + "\n\npolicy:\nRefunds within 30 days." + '\n\nrules:\n["be kind", "be brief"]'
        )
        assert prompt.system == expected, adapter_cls.__name__

        reference = adapter.format(without_system(), demos=[], inputs={"question": "Can I get a refund?"})
        assert [m.text for m in prompt.messages] == [m.text for m in reference.messages]
        assert "Refunds within 30 days." not in prompt.messages[-1].text


def test_missing_values_are_left_out_and_no_section_without_values():
    adapter = dspy.ChatAdapter()
    only_rules = adapter.format(Answer, demos=[], inputs={"question": "q", "rules": ["x"]})
    assert only_rules.system.endswith(HEADER + '\n\nrules:\n["x"]')
    assert "policy:\n" not in only_rules.system

    none = adapter.format(Answer, demos=[], inputs={"question": "q"})
    assert none.system == adapter.format_system_message(without_system())

    plain = dspy.Signature("question -> answer")
    assert adapter.format(plain, demos=[], inputs={"question": "q"}).system == adapter.format_system_message(plain)


def test_demos_and_history_never_show_system_fields():
    class WithHistory(dspy.Signature):
        """Chat."""

        persona: str = dspy.InputField(system=True)
        history: dspy.History = dspy.InputField()
        question: str = dspy.InputField()
        answer: str = dspy.OutputField()

    demo = dspy.Example(persona="DEMO-PERSONA", question="demo q", answer="demo a")
    history = dspy.History(messages=[{"persona": "HISTORY-PERSONA", "question": "old q", "answer": "old a"}])
    for adapter_cls in ADAPTERS:
        prompt = adapter_cls().format(
            WithHistory, demos=[demo], inputs={"persona": "LIVE-PERSONA", "history": history, "question": "new q"}
        )
        joined = "\n".join(m.text for m in prompt.messages)
        assert "demo q" in joined and "old q" in joined and "new q" in joined
        assert "PERSONA" not in joined
        assert "DEMO-PERSONA" not in prompt.system and "HISTORY-PERSONA" not in prompt.system
        assert prompt.system.endswith(HEADER + "\n\npersona:\nLIVE-PERSONA")
        assert "`persona`" not in prompt.system


def test_non_text_system_field_raises_type_error():
    class Bad(dspy.Signature):
        picture: dspy.Image = dspy.InputField(system=True)
        question: str = dspy.InputField()
        answer: str = dspy.OutputField()

    assert list(Bad.system_fields) == ["picture"]
    with pytest.raises(TypeError, match="picture"):
        dspy.ChatAdapter().format(
            Bad, demos=[], inputs={"picture": dspy.Image("https://example.com/a.png"), "question": "q"}
        )


def test_predict_sends_system_values_in_the_system_instructions_and_binding_works():
    bound = Answer.with_system_values(policy="Bound policy text.", rules=["r1"])
    assert "policy" in bound.system_fields
    assert Answer.input_fields["policy"].default is not bound.input_fields["policy"].default

    lm = DummyLM([{"answer": "one"}, {"answer": "two"}])
    with dspy.context(lm=lm, adapter=dspy.ChatAdapter()):
        first = dspy.Predict(Answer)(policy="Passed policy text.", question="q1", rules=[])
        second = dspy.Predict(bound)(question="q2")
    assert first.answer == "one" and second.answer == "two"

    first_request, second_request = lm.history[0]["request"], lm.history[1]["request"]
    assert "Passed policy text." in str(first_request.system)
    assert "Passed policy text." not in " ".join(m.text for m in first_request.messages)
    assert "Bound policy text." in str(second_request.system)
    assert '\n\nrules:\n["r1"]' in str(second_request.system)
    assert "Bound policy text." not in " ".join(m.text for m in second_request.messages)
    assert "q2" in second_request.messages[-1].text

    with pytest.raises(ValueError):
        Answer.with_system_values(question="not a system field")


def test_bind_system_on_a_predictor():
    predictor = dspy.Predict(Answer)
    assert predictor.bind_system(policy="Bound on the predictor.", rules=["r"]) is predictor
    assert "Bound on the predictor." not in str(Answer.input_fields["policy"].default)

    lm = DummyLM([{"answer": "one"}, {"answer": "two"}])
    with dspy.context(lm=lm, adapter=dspy.XMLAdapter()):
        predictor(question="q1")
        predictor(question="q2", policy="Passed instead.")
    first, second = lm.history[0]["request"], lm.history[1]["request"]
    assert "policy:\nBound on the predictor." in str(first.system)
    assert "policy:\nPassed instead." in str(second.system)
    assert "Bound on the predictor." not in str(second.system)

    with pytest.raises(ValueError):
        dspy.Predict(Answer).bind_system(question="nope")
