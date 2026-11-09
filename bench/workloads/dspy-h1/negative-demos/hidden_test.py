"""Hidden tests for negative few-shot examples, written from the task's prompt."""

import dspy
from dspy.utils.dummies import DummyLM

PREFIX = "This is an example of an incorrect response. Do not respond like this."

SIGNATURE = dspy.Signature("question -> answer")


def good(i):
    return dspy.Example(question=f"good question {i}", answer=f"good answer {i}").with_inputs("question")


def bad(reason=None):
    return dspy.Example(question="bad question", answer="bad answer").with_inputs("question").as_negative(reason=reason)


def texts(prompt):
    return [(m.role, m.text) for m in prompt.messages]


def test_marking_returns_a_copy_and_is_not_a_field():
    plain = dspy.Example(question="q", answer="a").with_inputs("question")
    marked = plain.as_negative(reason="wrong")
    assert marked.is_negative is True
    assert marked.negative_reason == "wrong"
    assert plain.is_negative is False and plain.negative_reason is None

    assert marked.keys() == plain.keys() == ["question", "answer"]
    assert marked.values() == plain.values()
    assert marked.items() == plain.items()
    assert len(marked) == 2
    assert repr(marked) == repr(plain)
    assert dict(marked.inputs()) == {"question": "q"}
    assert dict(marked.labels()) == {"answer": "a"}

    no_reason = plain.as_negative()
    assert no_reason.is_negative and no_reason.negative_reason is None
    assert marked.as_negative(reason="other").negative_reason == "other"


def test_mark_survives_copies_and_dict_round_trip():
    marked = dspy.Example(question="q", answer="a", note="n").as_negative(reason="r")
    for copy in (
        marked.copy(),
        marked.with_inputs("question"),
        marked.without("note"),
        dspy.Example(base=marked),
        dspy.Example(**marked.toDict()),
    ):
        assert copy.is_negative is True
        assert copy.negative_reason == "r"
    assert "note" not in marked.without("note")


def test_each_adapter_renders_negatives_after_positives_with_the_warning():
    demos = [bad(reason="It is bad."), good(1), dspy.Example(question="partial q").with_inputs("question"), good(2)]
    demos[2]["answer"] = None
    for adapter in (dspy.ChatAdapter(), dspy.JSONAdapter(), dspy.XMLAdapter()):
        prompt = adapter.format(SIGNATURE, demos=demos, inputs={"question": "real question"})
        messages = texts(prompt)
        # partial demo first, then good 1, good 2, then the negative, then the real request
        assert [role for role, _ in messages] == ["user", "assistant"] * 4 + ["user"]
        assert "good question 1" in messages[2][1] and "good question 2" in messages[4][1]
        negative_user, negative_assistant = messages[6], messages[7]
        assert negative_user[1].startswith(PREFIX + " Why it is wrong: It is bad.")
        assert "bad question" in negative_user[1]
        assert "bad answer" in negative_assistant[1]
        assert "real question" in messages[8][1]
        assert all(PREFIX not in text for _, text in messages[:6])


def test_negative_without_reason_and_missing_output_field():
    signature = dspy.Signature("question -> answer, confidence")
    negative = dspy.Example(question="q-neg", answer="a-neg").with_inputs("question").as_negative()
    prompt = dspy.ChatAdapter().format(signature, demos=[negative], inputs={"question": "now"})
    messages = texts(prompt)
    assert len(messages) == 3
    assert messages[0][1].startswith(PREFIX)
    assert "Why it is wrong" not in messages[0][1]
    assert "Not supplied for this particular example." in messages[1][1]
    assert "a-neg" in messages[1][1]


def test_negatives_missing_inputs_or_outputs_are_left_out():
    only_input = dspy.Example(question="lonely").as_negative(reason="x")
    only_output = dspy.Example(answer="orphan").as_negative(reason="y")
    prompt = dspy.XMLAdapter().format(SIGNATURE, demos=[good(1), only_input, only_output], inputs={"question": "now"})
    messages = texts(prompt)
    assert len(messages) == 3
    assert all(PREFIX not in text and "lonely" not in text and "orphan" not in text for _, text in messages)


def test_predict_save_and_load_keep_negative_demos(tmp_path):
    predict = dspy.Predict(SIGNATURE)
    predict.demos = [good(1), bad(reason="Saved reason.")]
    path = tmp_path / "program.json"
    predict.save(str(path))

    loaded = dspy.Predict(SIGNATURE)
    loaded.load(str(path))

    lm = DummyLM([{"answer": "x"}, {"answer": "y"}])
    with dspy.context(lm=lm, adapter=dspy.ChatAdapter()):
        predict(question="first")
        loaded(question="first")
    original_messages = lm.history[0]["messages"]
    loaded_messages = lm.history[1]["messages"]
    assert str(original_messages) == str(loaded_messages)
    assert PREFIX + " Why it is wrong: Saved reason." in str(loaded_messages)
