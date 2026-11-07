# Latency report in `dspy.Evaluate`

`dspy.Evaluate` reports how accurate a program is, but not how long it takes. People choosing between models or program versions want to weigh accuracy against latency, and today they have to wrap their program in their own timers, which then cannot see failed examples or the items `ParallelExecutor` resubmits as stragglers. Add a latency report to every evaluation.

```python
result = dspy.Evaluate(devset=devset, metric=metric, num_threads=4)(program)
print(result.score, result.latency.p50, result.latency.p90)
slowest = max(result.latency.per_example)
```

## What to build

The evaluation lives in `dspy/evaluate/evaluate.py` and runs its examples through `ParallelExecutor` in `dspy/utils/parallelizer.py`. The executor records how long each item took, because only it knows which run of a resubmitted item was the one that counted. `Evaluate` turns those durations into a report. Export the report class from `dspy.evaluate`.

## Interface the acceptance tests rely on

### `dspy.evaluate.LatencyReport`

A frozen dataclass, also importable from `dspy.evaluate.evaluate`.

```python
@dataclass(frozen=True)
class LatencyReport:
    per_example: list[float | None]
    count: int
    failed: int
    mean: float | None
    p50: float | None
    p90: float | None
    p99: float | None
    max: float | None
    total_s: float

    @classmethod
    def from_durations(
        cls,
        durations: Sequence[float | None],
        failed_indices: Iterable[int] = (),
        total_s: float = 0.0,
    ) -> "LatencyReport": ...

    def to_dict(self) -> dict[str, Any]: ...
```

`from_durations` builds a report from one duration in seconds per example, in order:

- `per_example` is `durations` as a list, unchanged: it keeps failed examples' durations and `None`s.
- `failed` is the number of distinct indices in `failed_indices`.
- `count` is the number of examples that have a duration and are not failed. `mean`, `p50`, `p90`, `p99` and `max` are computed over those durations only.
- Percentiles use the nearest-rank method: with the `n` durations sorted, the `p`th percentile is the value at 1-based rank `ceil(p / 100 * n)`.
- If `count` is 0, `mean`, `p50`, `p90`, `p99` and `max` are all `None`.

`to_dict` returns the nine fields above as a plain dictionary with the same keys.

### `EvaluationResult.latency`

Every `Evaluate` call returns an `EvaluationResult` whose `latency` is a `LatencyReport`:

- `per_example` has one entry per devset example, in devset order, whatever `num_threads` is. An entry covers the whole of that example's work: the program call and the metric call. Time an item spent waiting for a free worker is not included.
- An example whose program or metric raised counts in `failed`, and its time is still in `per_example`.
- `total_s` is the wall-clock time of the whole evaluation in seconds.

`EvaluationResult(score=..., results=...)` built by hand still works, and its `latency` is `None`. The `score` and `results` of an evaluation do not change.

### `ParallelExecutor.item_durations`

`item_durations: list[float | None]` is an attribute of `ParallelExecutor`. After `execute(function, data)` it has one entry per item of `data`, in input order: the seconds `function` ran for that item, or `None` if the item never ran.

- It is reset by each call to `execute`.
- It is filled for both the sequential path (`num_threads=1`) and the threaded path, and for items whose function raised.
- When a straggler is resubmitted, the entry is the duration of the run whose result was kept, not of the run that was abandoned.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
