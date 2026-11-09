"""Hidden tests for the bounded history window, written from the task's prompt."""

import json

import pytest

import dspy


class Chat(dspy.Signature):
    """Chat."""

    history: dspy.History = dspy.InputField()
    question: str = dspy.InputField()
    answer: str = dspy.OutputField()


def turns(n):
    return [{"question": f"q{i}", "answer": f"a{i}"} for i in range(n)]


def questions(history):
    return [m["question"] for m in history.visible_messages()]


def notice(n):
    return f"[{n} earlier messages of this conversation are omitted.]"


def test_window_selects_first_and_most_recent_messages():
    history = dspy.History(messages=turns(10), max_messages=4, keep_first=1)
    assert questions(history) == ["q0", "q7", "q8", "q9"]
    assert history.omitted_count == 6

    no_head = dspy.History(messages=turns(10), max_messages=3)
    assert questions(no_head) == ["q7", "q8", "q9"]
    assert no_head.omitted_count == 7

    only_head = dspy.History(messages=turns(5), max_messages=2, keep_first=2)
    assert questions(only_head) == ["q0", "q1"]

    short = dspy.History(messages=turns(3), max_messages=5, keep_first=2)
    assert questions(short) == ["q0", "q1", "q2"] and short.omitted_count == 0

    unlimited = dspy.History(messages=turns(30))
    assert len(unlimited.visible_messages()) == 30 and unlimited.omitted_count == 0


def test_max_chars_drops_oldest_recent_messages_but_keeps_head_and_newest():
    messages = [{"question": "x" * 50, "answer": str(i)} for i in range(6)]
    size = len(json.dumps(messages[0], ensure_ascii=False, default=str))

    history = dspy.History(messages=messages, keep_first=1, max_chars=3 * size)
    assert [m["answer"] for m in history.visible_messages()] == ["0", "4", "5"]
    assert history.omitted_count == 3

    tight = dspy.History(messages=messages, keep_first=1, max_chars=1)
    assert [m["answer"] for m in tight.visible_messages()] == ["0", "5"]

    both = dspy.History(messages=messages, max_messages=4, max_chars=2 * size + 1)
    assert [m["answer"] for m in both.visible_messages()] == ["4", "5"]


def test_validation_raises_value_error():
    assert dspy.History(messages=[], max_messages=1, keep_first=1, max_chars=1).max_messages == 1
    for kwargs in (
        {"max_messages": 0},
        {"keep_first": -1},
        {"max_messages": 2, "keep_first": 3},
        {"max_chars": 0},
    ):
        with pytest.raises(ValueError):
            dspy.History(messages=turns(2), **kwargs)


def test_add_keeps_settings_and_round_trips():
    history = dspy.History(messages=turns(2), max_messages=3, keep_first=1, max_chars=1000)
    longer = history.add({"question": "q2", "answer": "a2"}, {"question": "q3", "answer": "a3"})
    assert len(history.messages) == 2
    assert len(longer.messages) == 4
    assert (longer.max_messages, longer.keep_first, longer.max_chars) == (3, 1, 1000)
    assert questions(longer) == ["q0", "q2", "q3"]

    dumped = longer.model_dump()
    assert dumped["max_messages"] == 3 and dumped["keep_first"] == 1 and dumped["max_chars"] == 1000
    assert dspy.History(**dumped) == longer
    assert dspy.History.model_validate(longer.model_dump(mode="json")) == longer
    assert "max_chars" not in dspy.History(messages=turns(1), max_messages=2).model_dump()
    assert dspy.History(messages=turns(1)).model_dump() == {"messages": turns(1)}
    assert dspy.History(**{"messages": turns(1)}).visible_messages() == turns(1)


def test_adapters_render_only_the_window_with_a_notice_at_the_gap():
    history = dspy.History(messages=turns(6), max_messages=3, keep_first=1)
    for adapter in (dspy.ChatAdapter(), dspy.JSONAdapter(), dspy.XMLAdapter()):
        prompt = adapter.format(Chat, demos=[], inputs={"history": history, "question": "now"})
        texts = [(m.role, m.text) for m in prompt.messages]
        joined = "\n".join(text for _, text in texts)
        for kept in ("q0", "a0", "q4", "a4", "q5", "a5"):
            assert kept in joined
        for dropped in ("q1", "q2", "q3", "a1", "a2", "a3"):
            assert dropped not in joined
        notices = [i for i, (role, text) in enumerate(texts) if text == notice(3)]
        assert len(notices) == 1
        position = notices[0]
        assert texts[position][0] == "user"
        assert "q0" in texts[position - 2][1] and "a0" in texts[position - 1][1]
        assert "q4" in texts[position + 1][1]
        assert "now" in texts[-1][1]


def test_notice_at_start_without_keep_first_and_unchanged_without_window():
    adapter = dspy.ChatAdapter()
    windowed = dspy.History(messages=turns(5), max_messages=2)
    prompt = adapter.format(Chat, demos=[], inputs={"history": windowed, "question": "now"})
    assert prompt.messages[0].role == "user"
    assert prompt.messages[0].text == notice(3)
    assert "q3" in prompt.messages[1].text

    plain = dspy.History(messages=turns(3))
    plain_prompt = adapter.format(Chat, demos=[], inputs={"history": plain, "question": "now"})
    assert all("earlier messages" not in m.text for m in plain_prompt.messages)
    assert len(plain_prompt.messages) == 7
