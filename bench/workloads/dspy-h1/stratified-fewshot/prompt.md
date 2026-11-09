# Few-shot demos that cover every label

For classification, the few-shot optimizers pick demos at random from the training set. With 41 intents and a skewed training set, a user found their "optimized" prompt showed examples of only 8 of them, because the frequent labels crowd out the rare ones. Add a way to choose labeled demos so that the labels are covered as evenly as the budget allows.

```python
optimizer = dspy.LabeledFewShot(k=12, stratify_by="intent")
compiled = optimizer.compile(classifier, trainset=trainset)

optimizer = dspy.BootstrapFewShot(metric=metric, max_labeled_demos=8, stratify_by=lambda ex: ex.intent.lower())
```

## What to build

`LabeledFewShot` is in `dspy/teleprompt/vanilla.py`; `BootstrapFewShot` in `dspy/teleprompt/bootstrap.py` uses it for the teacher and samples its own labeled demos in `_train`. Put the selection rule in one function and use it from both. Without `stratify_by`, both behave exactly as today.

## Interface the acceptance tests rely on

### `dspy.teleprompt.vanilla.stratified_sample`

```python
def stratified_sample(
    examples: list[dspy.Example],
    k: int,
    key: str | Callable[[dspy.Example], Hashable],
    rng: random.Random | None = None,
    per_label: int | None = None,
) -> list[dspy.Example]: ...
```

Returns at most `k` of `examples`, chosen as follows:

1. The label of an example is `example[key]` when `key` is a string, or `key(example)` when it is callable. Labels are compared by equality and must be hashable. If `key` is a string and an example has no such field, raise `ValueError` with a message that names the field.
2. Group the examples by label. Within a group, examples keep their order in `examples`; if `rng` is given, each group is shuffled with `rng.shuffle`, group by group in the order the labels first appear in `examples`.
3. If `per_label` is given, keep only the first `per_label` examples of each group.
4. Order the groups by size, largest first (after step 3), and break ties by the order in which the labels first appear in `examples`.
5. Take examples round by round: each round takes the next unused example from each group in that order, skipping groups that have none left. Stop as soon as `k` examples are taken or every group is used up.
6. Return the taken examples in their order in `examples` if `rng` is `None`; otherwise shuffle that list once more with `rng.shuffle` and return it.

So with `k` at least the number of labels every label appears, and no label has more than one example more than another unless the other has run out. With fewer slots than labels, the largest groups win. `k <= 0` or an empty `examples` gives `[]`.

### `LabeledFewShot(k=16, stratify_by=None, per_label=None)`

With `stratify_by` set (a field name or a callable, as `key` above), `compile(student, trainset=..., sample=True)` sets each predictor's demos to `stratified_sample(trainset, k, stratify_by, rng=..., per_label=per_label)`, where `rng` is one `random.Random(0)` per `compile` call, shared by the predictors in order, as the random path uses today. With `sample=False`, `rng` is `None`. `per_label` without `stratify_by` raises `ValueError` from the constructor.

### `BootstrapFewShot(..., stratify_by=None, per_label=None)`

Two new keyword arguments with the same meaning. When set, the teacher's `LabeledFewShot` uses them, and the labeled demos that `_train` adds after each predictor's bootstrapped demos are chosen with `stratified_sample` over the same candidates as today, with the same count and the `random.Random(0)` that `_train` already uses. `per_label` without `stratify_by` raises `ValueError`.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
