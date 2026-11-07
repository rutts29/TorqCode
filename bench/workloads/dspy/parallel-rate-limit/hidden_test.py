"""Hidden tests for rate limiting parallel execution, written from the task's prompt."""

import threading
import time

import pytest

import dspy
from dspy.utils import parallelizer
from dspy.utils.parallelizer import ParallelExecutor


class Starts:
    """Records when each run of a function begins."""

    def __init__(self):
        self.times = []
        self.lock = threading.Lock()

    def __call__(self, value=None):
        with self.lock:
            self.times.append(time.monotonic())
        return value

    def span(self):
        return max(self.times) - min(self.times)


def assert_spaced(starts, per_second):
    # A grant is timed when the caller gets to run, and one late thread makes a single gap look short however correct
    # the limiter is. The span of all the starts is a lower bound however loaded the machine is.
    assert len(starts.times) >= 2, "nothing started"
    assert starts.span() >= 0.85 * (len(starts.times) - 1) / per_second


def test_limiter_spaces_grants_across_threads():
    limiter = parallelizer.RateLimiter(per_second=20)
    assert limiter.per_second == 20
    starts = Starts()

    def worker():
        for _ in range(3):
            assert limiter.acquire() is True
            starts()

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert len(starts.times) == 12
    assert_spaced(starts, 20)


def test_limiter_first_grant_is_immediate_and_rejects_bad_rates():
    limiter = parallelizer.RateLimiter(per_second=0.5)
    begin = time.monotonic()
    assert limiter.acquire() is True
    assert time.monotonic() - begin < 1.5  # A second grant would take 2 s.
    for bad in (0, -1, -0.5):
        with pytest.raises(ValueError):
            parallelizer.RateLimiter(per_second=bad)


def test_idle_time_is_not_saved_up():
    limiter = parallelizer.RateLimiter(per_second=10)
    assert limiter.acquire() is True
    time.sleep(0.5)
    starts = Starts()
    for _ in range(6):
        assert limiter.acquire() is True
        starts()
    assert_spaced(starts, 10)


def test_cancelled_acquire_returns_false_promptly():
    limiter = parallelizer.RateLimiter(per_second=0.2)
    assert limiter.acquire() is True

    cancel = threading.Event()
    cancel.set()
    begin = time.monotonic()
    assert limiter.acquire(cancel) is False
    assert time.monotonic() - begin < 4.0  # The rest of its turn would take 5 s.

    limiter = parallelizer.RateLimiter(per_second=0.2)
    assert limiter.acquire() is True
    late_cancel = threading.Event()

    def cancel_soon():
        time.sleep(0.2)
        late_cancel.set()

    threading.Thread(target=cancel_soon, daemon=True).start()
    begin = time.monotonic()
    assert limiter.acquire(late_cancel) is False
    assert time.monotonic() - begin < 4.0  # The rest of its turn would take 5 s.


def check_executor_paces(num_threads):
    starts = Starts()
    executor = ParallelExecutor(num_threads=num_threads, rate_limit=10.0, disable_progress_bar=True)
    assert executor.execute(starts, [1, 2, 3, 4, 5]) == [1, 2, 3, 4, 5]
    assert len(starts.times) == 5
    assert_spaced(starts, 10)


def test_executor_paces_task_starts_sequentially():
    check_executor_paces(1)


def test_executor_paces_task_starts_on_threads():
    check_executor_paces(4)


def test_executor_rejects_a_bad_rate():
    starts = Starts()
    assert ParallelExecutor(num_threads=2, rate_limit=100, disable_progress_bar=True).execute(starts, [1]) == [1]
    for bad in (0, -2.5):
        with pytest.raises(ValueError):
            ParallelExecutor(num_threads=2, rate_limit=bad)


def test_executors_can_share_one_limiter():
    limiter = parallelizer.RateLimiter(per_second=10)
    starts = Starts()

    def run():
        executor = ParallelExecutor(num_threads=2, rate_limit=limiter, disable_progress_bar=True)
        assert executor.execute(starts, [1, 2, 3]) == [1, 2, 3]

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert len(starts.times) == 6
    assert_spaced(starts, 10)


def test_waiting_tasks_do_not_start_after_cancellation():
    starts = Starts()

    def fail(value):
        starts(value)
        raise ValueError("no")

    executor = ParallelExecutor(num_threads=2, rate_limit=2.0, max_errors=1, disable_progress_bar=True)
    begin = time.monotonic()
    with pytest.raises(Exception, match="Execution cancelled"):
        executor.execute(fail, list(range(40)))
    time.sleep(1.2)
    assert len(starts.times) <= 3
    assert time.monotonic() - begin < 10


def test_waiting_for_a_grant_does_not_count_as_straggling():
    starts = Starts()
    executor = ParallelExecutor(num_threads=5, rate_limit=1.0, timeout=2, straggler_limit=5, disable_progress_bar=True)
    assert executor.execute(starts, [1, 2, 3, 4, 5]) == [1, 2, 3, 4, 5]
    # Each item started exactly once, though the last waits about two straggler timeouts for its turn.
    assert len(starts.times) == 5


def test_a_resubmitted_straggler_takes_a_grant():
    class Counting(parallelizer.RateLimiter):
        grants = 0

        def acquire(self, cancel=None):
            granted = super().acquire(cancel)
            if granted:
                Counting.grants += 1
            return granted

    calls = []
    lock = threading.Lock()

    def work(value):
        with lock:
            calls.append(value)
            attempt = calls.count(value)
        if attempt == 1:
            time.sleep(4)
        return value

    executor = ParallelExecutor(
        num_threads=2, rate_limit=Counting(per_second=100), timeout=1, straggler_limit=2, disable_progress_bar=True
    )
    assert executor.execute(work, ["only"]) == ["only"]
    assert len(calls) == 2
    assert Counting.grants == 2


def test_parallel_passes_the_limit_to_its_executor():
    starts = Starts()

    class Program(dspy.Module):
        def forward(self, value):
            starts(value)
            return value

    program = Program()
    pairs = [(program, {"value": value}) for value in range(4)]
    assert dspy.Parallel(num_threads=4, rate_limit=10.0, disable_progress_bar=True)(pairs) == [0, 1, 2, 3]
    assert_spaced(starts, 10)

    starts.times.clear()
    assert dspy.Parallel(num_threads=4, disable_progress_bar=True)(pairs, rate_limit=10.0) == [0, 1, 2, 3]
    assert_spaced(starts, 10)


def test_evaluate_passes_the_limit_to_its_executor():
    starts = Starts()

    class Program(dspy.Module):
        def forward(self, question):
            starts(question)
            return dspy.Prediction(answer=question)

    devset = [dspy.Example(question=str(i), answer=str(i)).with_inputs("question") for i in range(4)]
    metric = lambda example, pred, trace=None: True  # noqa: E731
    result = dspy.Evaluate(devset=devset, metric=metric, num_threads=4, rate_limit=10.0)(Program())
    assert result.score == 100.0
    assert_spaced(starts, 10)

    limiter = parallelizer.RateLimiter(per_second=10)
    starts.times.clear()
    dspy.Evaluate(devset=devset, metric=metric, num_threads=4, rate_limit=limiter)(Program())
    assert_spaced(starts, 10)


def test_evaluate_call_argument_overrides_the_constructor():
    starts = Starts()

    class Program(dspy.Module):
        def forward(self, question):
            starts(question)
            return dspy.Prediction(answer=question)

    devset = [dspy.Example(question=str(i), answer=str(i)).with_inputs("question") for i in range(4)]
    evaluate = dspy.Evaluate(devset=devset, metric=lambda example, pred, trace=None: True, num_threads=4)
    assert evaluate(Program(), rate_limit=10.0).score == 100.0
    assert_spaced(starts, 10)

    starts.times.clear()
    evaluate = dspy.Evaluate(devset=devset, metric=lambda example, pred, trace=None: True, num_threads=4, rate_limit=10.0)
    assert evaluate(Program()).score == 100.0
    assert_spaced(starts, 10)
