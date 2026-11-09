# Negative few-shot examples

Few-shot demos in DSPy can only show what a good answer looks like. Users who know the typical mistakes want to show those too, as `dspy.Example`s like the rest of their data, instead of writing "do not answer like this: ..." by hand into the instructions: a translation that must not be a literal transliteration, a classification that confuses two labels, a summary that copies the input. Add negative examples: demos marked as incorrect, which the adapters render as warnings rather than as answers to imitate.

```python
bad = dspy.Example(query="Nitroglycerin", range_value="nitro glycerine").as_negative(
    reason="It respells the input instead of giving the chemical name."
)
predict = dspy.Predict("query -> range_value")
predict.demos = [good_1, good_2, bad]
```

## What to build

`dspy.Example` is in `dspy/primitives/example.py`. Demos are rendered in `Adapter.format_demos` in `dspy/adapters/base.py`, which `ChatAdapter`, `JSONAdapter` and `XMLAdapter` all use. Negative demos travel through the same `demos` lists as other demos, so `Predict`, its `save`/`load` and the optimizers need no change of their own.

## Interface the acceptance tests rely on

### On `dspy.Example`

```python
def as_negative(self, reason: str | None = None) -> "Example": ...
@property
def is_negative(self) -> bool: ...
@property
def negative_reason(self) -> str | None: ...
```

- `as_negative` returns a copy marked as a negative example, with the given reason (or none); the original is unchanged. Calling it on a negative example replaces the reason.
- `is_negative` is `False` and `negative_reason` is `None` for an example that was never marked.
- The mark is not a field: `keys()`, `values()`, `items()`, `len()`, `inputs()`, `labels()` and the example's `repr` are the same as for the unmarked example. It survives `copy()`, `with_inputs()`, `without()`, `Example(base=...)`, and `toDict()` followed by `dspy.Example(**that_dict)`.
- A predictor's demos keep the mark through `Predict.save(path)` (JSON) and `load`, so a loaded program renders the same prompt. (Loaded demos may be plain dictionaries; the adapter must recognise the mark on those too.)

### In the prompt

`format_demos` (and so `format` and every call of the built-in adapters) renders demos in this order: the incomplete positive demos, then the complete positive demos, exactly as today, then the negative demos in the order given. Each negative demo that has at least one input field and at least one output field becomes:

- a user message, formatted like a demo's user message with the prefix

  `This is an example of an incorrect response. Do not respond like this.`

  and, when the example has a reason, followed by a space and `Why it is wrong: <reason>` in the same prefix;
- an assistant message with the example's output fields, formatted like a demo's assistant message, where a missing output field shows `Not supplied for this particular example. `

A negative demo without any input field or without any output field is left out. Positive demos are rendered exactly as before, and a negative demo is never rendered as a positive one.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
