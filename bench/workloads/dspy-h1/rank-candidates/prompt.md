# Choose the best of several attempts by comparing them

`dspy.BestOfN` and `dspy.Refine` score every attempt on its own with `reward_fn(args, pred) -> float` and return the attempt with the highest score. Many quality judgements are relative, not absolute: which of these four summaries is the most faithful, which answer the other answers agree with, which draft a judge prefers when it sees them side by side. Today that cannot be expressed: a reward function only ever sees one prediction. Add a ranking function that sees all the attempts at once and picks the winner.

```python
def most_agreed(args, preds):
    answers = [p.answer.strip().lower() for p in preds]
    return [answers.count(a) for a in answers]          # one score per attempt

best = dspy.BestOfN(module=qa, N=5, rank_fn=most_agreed)     # no reward_fn needed
result = best(question="...")

# Early stopping by reward, final choice by comparison:
best = dspy.BestOfN(module=qa, N=5, reward_fn=is_one_word, threshold=1.0, rank_fn=judge_pick_index)
```

## What to build

`BestOfN` is in `dspy/predict/best_of_n.py` and `Refine` in `dspy/predict/refine.py`. Both keep their current behaviour when no `rank_fn` is given.

## Interface the acceptance tests rely on

### The ranking function

`rank_fn(args: dict, preds: list[dspy.Prediction])` is called once per `forward` call, after the attempts have finished, with the call's keyword arguments and the predictions of the attempts that succeeded, in the order they were made. It returns either:

- an `int`: the position in `preds` of the winner; or
- a `list` or `tuple` of numbers, exactly one per prediction: the winner is the prediction with the highest number, and on a tie the earliest of the tied predictions.

Any other return value, an `int` below 0 or not less than `len(preds)`, or a list or tuple of the wrong length raises `ValueError`. An exception raised by `rank_fn` itself propagates unchanged. `rank_fn` is not called when no attempt succeeded.

### A built-in ranking: `dspy.predict.best_of_n.rank_by_agreement(field)`

Returns a `rank_fn` for self-consistency: each prediction's score is the number of predictions (itself included) whose `field` value equals its own, comparing `str(value).strip().lower()`. So the winner is the most common answer, and the earliest prediction with it on a tie.

### `dspy.BestOfN(module, N, reward_fn=None, threshold=None, fail_count=None, rank_fn=None)`

`reward_fn` and `threshold` become optional, so positional calls written for the old signature keep working.

- At least one of `reward_fn` and `rank_fn` must be given; with neither, the constructor raises `ValueError`.
- `reward_fn` with `threshold`: early stopping works as today; the loop stops at the first attempt whose reward is at or above `threshold`. `reward_fn` without `threshold` (or `threshold=None`): every one of the `N` attempts runs. Without `reward_fn`, every one of the `N` attempts runs and no reward is computed.
- Without `rank_fn`, the result is the attempt with the highest reward, as today.
- With `rank_fn`, the result is the attempt `rank_fn` picks among all the successful attempts that ran, whatever their rewards.
- The returned prediction is the attempt's own `Prediction` object, and the trace added to `dspy.settings.trace` is the trace of that attempt, as today for the highest reward.

### `dspy.Refine(module, N, reward_fn, threshold, fail_count=None, rank_fn=None)`

`reward_fn` and `threshold` keep their meaning: rewards still drive early stopping and the feedback given between attempts. With `rank_fn`, the attempt returned is the one `rank_fn` picks among all the successful attempts that ran, instead of the one with the highest reward, and its trace is the one added to `dspy.settings.trace`.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
