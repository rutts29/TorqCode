# Rate limiting for parallel execution

Running `dspy.Evaluate` or `dspy.Parallel` with many threads hits provider rate limits, and `num_threads` is the only control: it limits how many tasks run at once, not how fast they start. Users ask how to restrict a run to N per second. Add a rate limit on task starts to the parallel runner, usable on its own and shareable between runs that use the same account.

```python
results = dspy.Parallel(num_threads=16, rate_limit=2.0)(exec_pairs)     # at most 2 task starts per second

limiter = RateLimiter(per_second=5.0)                                    # shared across runs
dspy.Evaluate(devset=a, metric=m, rate_limit=limiter)(program_a)
dspy.Evaluate(devset=b, metric=m, rate_limit=limiter)(program_b)
```

This limits task starts. It does not count the LM calls a task makes, so the LM layer does not change.

## What to build

The runner is `ParallelExecutor` in `dspy/utils/parallelizer.py`; `dspy.Parallel` is in `dspy/predict/parallel.py` and `dspy.Evaluate` in `dspy/evaluate/evaluate.py`.

## Interface the acceptance tests rely on

### `dspy.utils.parallelizer.RateLimiter`

```python
class RateLimiter:
    def __init__(self, per_second: float) -> None: ...
    per_second: float
    def acquire(self, cancel: threading.Event | None = None) -> bool: ...
```

- `per_second` must be greater than 0, otherwise `ValueError`.
- `acquire` blocks until the caller may start, and returns `True`. Successive grants, across all threads using this limiter, are at least `1 / per_second` seconds apart. The first grant is immediate.
- Unused time is not saved up: after a limiter has been idle, grants are still spaced, with no burst.
- If `cancel` is set, or becomes set while waiting, `acquire` returns `False` promptly, without waiting for the rest of its turn, and the caller must not start.
- It is safe to use from any number of threads.

### `ParallelExecutor(rate_limit=None)`

A new keyword argument: `float | RateLimiter | None`, default `None`, meaning no limit. A number creates a limiter for this executor, and a number that is not greater than 0 raises `ValueError` from the constructor. A `RateLimiter` is used as given, so several executors can share it.

- It applies on both the threaded path and the sequential path (`num_threads=1`).
- Each run of the function takes one grant, including a straggler's resubmission.
- Once the executor is cancelled, for example by reaching `max_errors`, tasks still waiting for a grant do not start.
- Time spent waiting for a grant does not count towards the straggler `timeout`: a task is only a straggler once it has actually started and been running that long.

### `dspy.Parallel(rate_limit=None)` and `dspy.Evaluate(rate_limit=None)`

A new keyword argument on each constructor, with the same meaning, passed to the executor they create. `Evaluate.__call__` and `Parallel.forward` also take `rate_limit=None`, where `None` means use the constructor's value, as their `num_threads` does.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
