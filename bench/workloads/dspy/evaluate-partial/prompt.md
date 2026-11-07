# Keep partial results when `dspy.Evaluate` is stopped early

A long evaluation that is interrupted loses everything. Press Ctrl-C at example 900 of 1,000, or hit `max_errors`, and `Evaluate` raises: the 899 finished examples, which cost real money, are gone. Add a mode where stopping early gives back the score and the results so far.

```python
evaluate = dspy.Evaluate(devset=devset, metric=metric, num_threads=8, partial_results=True, save_as_csv="run.csv")
result = evaluate(program)   # press Ctrl-C part-way through
if result.interrupted:
    print(f"stopped after {result.completed} of {result.total}: {result.score}")
```

## What to build

`Evaluate` is in `dspy/evaluate/evaluate.py`. `ParallelExecutor` in `dspy/utils/parallelizer.py` currently loses its results when it raises, in both its sequential and threaded paths, so it has to keep what finished somewhere `Evaluate` can read it.

## Interface the acceptance tests rely on

### `partial_results`

`dspy.Evaluate(..., partial_results: bool = False)`, a new keyword argument of the constructor, and `Evaluate.__call__(..., partial_results: bool | None = None)`, where `None` means use the constructor's value and a bool overrides it for that call.

With `partial_results` false, nothing changes: a `KeyboardInterrupt` propagates, and reaching `max_errors` raises the same exception as today.

With `partial_results` true, an evaluation that stops early returns an `EvaluationResult` instead of raising. "Stops early" means either of:

- a `KeyboardInterrupt`, whether delivered as a real `SIGINT` while the threaded executor is waiting, or raised while an example runs on the sequential path (`num_threads=1`);
- reaching `max_errors`.

Any other exception still propagates. In particular a `KeyboardInterrupt` must not escape `Evaluate` in this mode.

### The partial result

- `results` holds one `(example, prediction, score)` row for each example that finished before the stop, in devset order. Examples that were not started, or were still running at the stop, have no row, and a worker that finishes after the stop does not add one. An example whose program or metric raised has finished: its row is `(example, dspy.Prediction(), failure_score)`, as in a normal run.
- `score` is computed the normal way over those rows only: `round(100 * sum_of_scores / number_of_rows, 2)`. With no rows it is `0.0`.
- `save_as_csv`, `save_as_json` and `display_table` work as usual, over those rows.

### New attributes of `EvaluationResult`

Three read-only properties, on every `EvaluationResult`, partial or not:

```python
@property
def interrupted(self) -> bool: ...   # True only for a run that stopped early
@property
def completed(self) -> int: ...      # the number of rows in `results`
@property
def total(self) -> int: ...          # the size of the devset
```

An evaluation that ran to the end has `interrupted` false and `completed == total == len(devset)`, whichever `partial_results` was. An `EvaluationResult(score=..., results=...)` built by hand has `interrupted` false and `total == len(results)`.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
