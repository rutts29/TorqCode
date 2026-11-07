"""Hidden tests for partial Evaluate results, written from the task's prompt."""

import csv
import json
import os
import signal
import threading
import time

import pytest

import dspy


def examples(*names):
    return [dspy.Example(question=name, answer=name).with_inputs("question") for name in names]


def right_unless_wrong(example, pred, trace=None):
    return example.question != "wrong"


class Script(dspy.Module):
    """Plain examples answer at once; `interrupt` raises KeyboardInterrupt, `boom` raises ValueError."""

    def forward(self, question):
        if question == "interrupt":
            raise KeyboardInterrupt
        if question == "boom":
            raise ValueError("boom")
        return dspy.Prediction(answer=question)


def questions(result):
    return [row[0].question for row in result.results]


def run(evaluate, program, **kwargs):
    """A KeyboardInterrupt that escapes must fail one test, not end the whole pytest session."""
    try:
        return evaluate(program, **kwargs)
    except KeyboardInterrupt:
        pytest.fail("KeyboardInterrupt escaped Evaluate")


def test_sequential_interrupt_returns_the_finished_rows():
    devset = examples("a", "b", "wrong", "interrupt", "never")
    result = run(dspy.Evaluate(devset=devset, metric=right_unless_wrong, num_threads=1, partial_results=True), Script())
    assert questions(result) == ["a", "b", "wrong"]
    assert result.interrupted is True
    assert result.completed == 3
    assert result.total == 5
    assert result.score == round(100 * 2 / 3, 2)


def test_without_the_option_an_interrupt_still_raises():
    devset = examples("a", "interrupt", "b")
    with pytest.raises(KeyboardInterrupt):
        dspy.Evaluate(devset=devset, metric=right_unless_wrong, num_threads=1, partial_results=False)(Script())
    result = run(dspy.Evaluate(devset=devset, metric=right_unless_wrong, num_threads=1, partial_results=True), Script())
    assert questions(result) == ["a"]


def test_call_argument_overrides_the_constructor():
    devset = examples("a", "interrupt")
    off = dspy.Evaluate(devset=devset, metric=right_unless_wrong, num_threads=1)
    assert questions(run(off, Script(), partial_results=True)) == ["a"]
    with pytest.raises(KeyboardInterrupt):
        off(Script())

    on = dspy.Evaluate(devset=devset, metric=right_unless_wrong, num_threads=1, partial_results=True)
    assert questions(run(on, Script())) == ["a"]
    with pytest.raises(KeyboardInterrupt):
        on(Script(), partial_results=False)


def test_real_sigint_during_a_threaded_run_keeps_what_finished():
    release = threading.Event()
    quick_answered = threading.Event()
    late_workers_done = threading.Event()

    class Blocking(dspy.Module):
        def forward(self, question):
            if question == "trigger":
                # Let the quick example finish, including its metric call, then Ctrl-C.
                assert quick_answered.wait(20)
                time.sleep(1.0)
                os.kill(os.getpid(), signal.SIGINT)
                release.wait(20)
                return dspy.Prediction(answer=question)
            if question == "stuck":
                release.wait(20)
                late_workers_done.set()
                return dspy.Prediction(answer=question)
            quick_answered.set()
            return dspy.Prediction(answer=question)

    devset = examples("quick", "trigger", "stuck")
    evaluate = dspy.Evaluate(devset=devset, metric=right_unless_wrong, num_threads=3, partial_results=True)
    try:
        result = run(evaluate, Blocking())
        assert questions(result) == ["quick"]
        assert result.interrupted is True
        assert result.completed == 1
        assert result.total == 3
        assert result.score == 100.0
    finally:
        release.set()
    # A worker finishing after the stop must not change what was returned.
    assert late_workers_done.wait(20)
    time.sleep(0.2)
    assert questions(result) == ["quick"]


def max_errors_result(num_threads):
    devset = examples("a", "boom", "boom", "boom", "boom", "boom", "boom", "boom")
    evaluate = dspy.Evaluate(
        devset=devset, metric=right_unless_wrong, num_threads=num_threads, max_errors=2, partial_results=True, failure_score=0.0
    )
    result = evaluate(Script())
    assert result.interrupted is True
    assert result.total == 8
    assert result.completed == len(result.results) < 8
    return result


def test_reaching_max_errors_returns_partial_results_sequentially():
    result = max_errors_result(1)
    assert questions(result) == ["a", "boom", "boom"]
    assert [row[2] for row in result.results] == [True, 0.0, 0.0]
    assert isinstance(result.results[1][1], dspy.Prediction)


def test_reaching_max_errors_returns_partial_results_on_threads():
    # Which rows made it depends on timing. Each one must be right, in devset order, and the run must not raise.
    result = max_errors_result(2)
    for example, prediction, score in result.results:
        assert isinstance(prediction, dspy.Prediction)
        assert score == (0.0 if example.question == "boom" else True)
    positions = [devset_index for devset_index, question in enumerate(questions(result)) if question == "a"]
    assert positions in ([], [0])


def test_without_the_option_max_errors_still_raises():
    devset = examples("boom", "boom", "a")
    with pytest.raises(Exception, match="Execution cancelled"):
        dspy.Evaluate(devset=devset, metric=right_unless_wrong, num_threads=1, max_errors=1, partial_results=False)(Script())
    result = dspy.Evaluate(devset=devset, metric=right_unless_wrong, num_threads=1, max_errors=1, partial_results=True)(Script())
    assert result.interrupted is True


def test_failed_examples_before_the_stop_have_a_failure_row():
    devset = examples("a", "boom", "interrupt", "b")
    evaluate = dspy.Evaluate(
        devset=devset, metric=right_unless_wrong, num_threads=1, max_errors=10, failure_score=0.25, partial_results=True
    )
    result = run(evaluate, Script())
    assert questions(result) == ["a", "boom"]
    assert result.results[1][2] == 0.25
    assert result.score == round(100 * 1.25 / 2, 2)


def test_stop_before_anything_finished_scores_zero():
    result = run(
        dspy.Evaluate(devset=examples("interrupt", "a"), metric=right_unless_wrong, num_threads=1, partial_results=True),
        Script(),
    )
    assert result.results == []
    assert result.score == 0.0
    assert (result.interrupted, result.completed, result.total) == (True, 0, 2)


def test_other_exceptions_still_propagate_in_this_mode():
    def broken_metric(example, pred, trace=None):
        return "not a number"

    evaluate = dspy.Evaluate(devset=examples("a"), metric=broken_metric, num_threads=1, partial_results=True)
    with pytest.raises(TypeError):
        evaluate(Script())
    assert run(dspy.Evaluate(devset=examples("a"), metric=right_unless_wrong, num_threads=1, partial_results=True), Script()).completed == 1


def test_saved_files_hold_the_partial_rows(tmp_path):
    csv_path, json_path = tmp_path / "run.csv", tmp_path / "run.json"
    evaluate = dspy.Evaluate(
        devset=examples("a", "wrong", "interrupt", "b"),
        metric=right_unless_wrong,
        num_threads=1,
        partial_results=True,
        save_as_csv=str(csv_path),
        save_as_json=str(json_path),
    )
    result = run(evaluate, Script())
    assert result.completed == 2
    with open(csv_path) as f:
        rows = list(csv.DictReader(f))
    assert [row["example_question"] if "example_question" in row else row["question"] for row in rows] == ["a", "wrong"]
    with open(json_path) as f:
        assert len(json.load(f)) == 2


def test_complete_runs_report_themselves_as_complete():
    from dspy.evaluate.evaluate import EvaluationResult

    devset = examples("a", "wrong", "b")
    for partial in (False, True):
        result = dspy.Evaluate(devset=devset, metric=right_unless_wrong, num_threads=2, partial_results=partial)(Script())
        assert result.interrupted is False
        assert result.completed == result.total == 3
        assert questions(result) == ["a", "wrong", "b"]

    by_hand = EvaluationResult(score=50.0, results=[("x", "y", 1), ("x", "y", 0)])
    assert by_hand.interrupted is False
    assert by_hand.total == by_hand.completed == 2
