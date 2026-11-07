"""Hidden tests for the Evaluate latency report, written from the task's prompt."""

import threading
import time

import pytest

import dspy
from dspy.utils.parallelizer import ParallelExecutor


def report_cls():
    return dspy.evaluate.LatencyReport


def examples(*names):
    return [dspy.Example(question=name, answer=name).with_inputs("question") for name in names]


class Sleeper(dspy.Module):
    """Sleeps per question, or raises when the question asks for it."""

    def __init__(self, delays=None):
        super().__init__()
        self.delays = delays or {}

    def forward(self, question):
        if question == "boom":
            time.sleep(0.05)
            raise ValueError("boom")
        time.sleep(self.delays.get(question, 0))
        return dspy.Prediction(answer=question)


def always_right(example, pred, trace=None):
    return True


def test_from_durations_uses_nearest_rank_percentiles():
    durations = [0.5, 0.1, 1.0, 0.7, 0.3, 0.9, 0.2, 0.6, 0.8, 0.4]
    report = report_cls().from_durations(durations, total_s=3.5)
    assert report.per_example == durations
    assert report.count == 10
    assert report.failed == 0
    assert report.mean == pytest.approx(0.55)
    assert report.p50 == 0.5
    assert report.p90 == 0.9
    assert report.p99 == 1.0
    assert report.max == 1.0
    assert report.total_s == 3.5


def test_from_durations_rank_rounds_up_on_a_small_sample():
    report = report_cls().from_durations([3.0, 1.0, 2.0])
    assert report.p50 == 2.0
    assert report.p90 == 3.0
    assert report.p99 == 3.0


def test_failed_and_missing_entries_are_kept_but_not_in_the_statistics():
    report = report_cls().from_durations([1.0, 50.0, None, 2.0, 40.0], failed_indices=[1, 4, 4])
    assert report.per_example == [1.0, 50.0, None, 2.0, 40.0]
    assert report.failed == 2
    assert report.count == 2
    assert report.mean == pytest.approx(1.5)
    assert report.max == 2.0
    assert report.p99 == 2.0


def test_no_counted_durations_gives_none_statistics():
    report = report_cls().from_durations([None, 1.0], failed_indices=[1])
    assert report.count == 0
    assert report.failed == 1
    assert (report.mean, report.p50, report.p90, report.p99, report.max) == (None, None, None, None, None)


def test_report_is_frozen_and_converts_to_a_dictionary():
    report = report_cls().from_durations([1.0, 3.0], failed_indices=[], total_s=4.0)
    assert report.to_dict() == {
        "per_example": [1.0, 3.0],
        "count": 2,
        "failed": 0,
        "mean": 2.0,
        "p50": 1.0,
        "p90": 3.0,
        "p99": 3.0,
        "max": 3.0,
        "total_s": 4.0,
    }
    with pytest.raises(Exception, match="(?i)frozen|cannot assign"):
        report.count = 5


def check_evaluation_reports_in_devset_order(num_threads):
    devset = examples("slow", "fast", "medium")
    program = Sleeper({"slow": 1.5, "fast": 0.0, "medium": 0.2})
    result = dspy.Evaluate(devset=devset, metric=always_right, num_threads=num_threads)(program)

    latency = result.latency
    assert len(latency.per_example) == 3
    slow, fast, medium = latency.per_example
    assert slow >= 1.5
    assert medium >= 0.2
    assert fast < slow
    assert latency.count == 3
    assert latency.failed == 0
    assert latency.max == max(latency.per_example)
    assert latency.p50 == sorted(latency.per_example)[1]
    assert result.score == 100.0
    assert [row[0].question for row in result.results] == ["slow", "fast", "medium"]


def test_evaluation_reports_each_example_in_devset_order_sequentially():
    check_evaluation_reports_in_devset_order(1)


def test_evaluation_reports_each_example_in_devset_order_on_threads():
    check_evaluation_reports_in_devset_order(3)


def test_entry_covers_the_metric_as_well_as_the_program():
    def slow_metric(example, pred, trace=None):
        time.sleep(0.3)
        return True

    result = dspy.Evaluate(devset=examples("a", "b"), metric=slow_metric, num_threads=1)(Sleeper())
    assert all(duration >= 0.3 for duration in result.latency.per_example)


def test_total_is_the_wall_clock_of_the_whole_run():
    devset = examples("a", "b", "c")
    start = time.monotonic()
    result = dspy.Evaluate(devset=devset, metric=always_right, num_threads=1)(Sleeper({"a": 0.1, "b": 0.1, "c": 0.1}))
    elapsed = time.monotonic() - start
    assert 0.3 <= result.latency.total_s <= elapsed


def test_failed_example_counts_as_failed_and_keeps_its_time():
    for num_threads in (1, 2):
        devset = examples("a", "boom", "c")
        result = dspy.Evaluate(devset=devset, metric=always_right, num_threads=num_threads, max_errors=5)(Sleeper())
        latency = result.latency
        assert latency.failed == 1
        assert latency.count == 2
        assert latency.per_example[1] >= 0.05
        assert latency.max == max(latency.per_example[0], latency.per_example[2])


def test_time_waiting_for_a_worker_is_not_counted():
    devset = examples("a", "b", "c", "d")
    result = dspy.Evaluate(devset=devset, metric=always_right, num_threads=1)(
        Sleeper({"a": 1.5, "b": 0.0, "c": 0.0, "d": 0.0})
    )
    first, *rest = result.latency.per_example
    assert first >= 1.5
    assert all(duration < first for duration in rest)


def test_result_built_by_hand_has_no_latency_but_an_evaluation_does():
    from dspy.evaluate.evaluate import EvaluationResult

    assert EvaluationResult(score=1.0, results=[]).latency is None
    result = dspy.Evaluate(devset=examples("a"), metric=always_right, num_threads=1)(Sleeper())
    assert isinstance(result.latency, report_cls())


def check_executor_records_durations(num_threads):
    executor = ParallelExecutor(num_threads=num_threads, disable_progress_bar=True, max_errors=5)

    def work(delay):
        time.sleep(delay)
        return delay

    assert executor.execute(work, [1.5, 0.0, 0.1]) == [1.5, 0.0, 0.1]
    durations = executor.item_durations
    assert len(durations) == 3
    assert durations[0] >= 1.5
    assert durations[2] >= 0.1
    assert durations[1] < durations[0]

    executor.execute(work, [0.0])
    assert len(executor.item_durations) == 1


def test_executor_records_durations_in_input_order_and_resets_sequentially():
    check_executor_records_durations(1)


def test_executor_records_durations_in_input_order_and_resets_on_threads():
    check_executor_records_durations(3)


def test_executor_records_items_whose_function_raised():
    def work(value):
        time.sleep(0.05)
        if value == "bad":
            raise ValueError(value)
        return value

    for num_threads in (1, 2):
        executor = ParallelExecutor(num_threads=num_threads, disable_progress_bar=True, max_errors=5)
        assert executor.execute(work, ["ok", "bad"]) == ["ok", None]
        assert executor.item_durations[1] >= 0.05


def test_resubmitted_straggler_reports_the_run_that_was_kept():
    calls = []
    lock = threading.Lock()

    def work(value):
        with lock:
            calls.append(value)
            attempt = calls.count(value)
        if value == "stuck" and attempt == 1:
            time.sleep(6)
        return value

    executor = ParallelExecutor(num_threads=2, disable_progress_bar=True, timeout=1, straggler_limit=2)
    assert executor.execute(work, ["stuck", "quick"]) == ["stuck", "quick"]
    assert calls.count("stuck") == 2
    assert executor.item_durations[0] < 4
