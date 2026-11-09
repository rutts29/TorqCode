# Save and load programs compiled with `KNNFewShot`

`KNNFewShot` compiles a program that picks its few-shot demos at call time: for each input it finds the `k` most similar training examples and uses them as demos. Saving such a program does not work. `program.save("p.json")` writes only the predictors' (empty) demos, the retriever is lost, and the only way back is to build the optimizer again, which embeds the whole training set again: slow and, with a paid embedding API, costly. Make the retriever part of the program's saved state, and let a saved program be restored without re-embedding the training set.

```python
optimizer = KNNFewShot(k=3, trainset=trainset, vectorizer=embedder, max_bootstrapped_demos=0)
program = optimizer.compile(qa)
program.save("qa_knn.json")

# later, without embedding the trainset again:
restored = KNNFewShot.from_saved("qa_knn.json", vectorizer=embedder, max_bootstrapped_demos=0).compile(qa)
```

## What to build

The retriever is `KNN` in `dspy/predict/knn.py`; the optimizer is `KNNFewShot` in `dspy/teleprompt/knn_fewshot.py`. A module's saved state is the state of its named parameters (`dspy.predict.parameter.Parameter` instances found on it, see `dspy/primitives/base_module.py`), so a retriever that is a parameter of the program is saved and loaded with it.

## Interface the acceptance tests rely on

### `dspy.predict.knn.KNN`

- `KNN` is a subclass of `dspy.predict.parameter.Parameter`. It is not a `dspy.Predict`: `named_predictors()` of a program holding one does not list it.
- `dump_state(json_mode=True) -> dict`: a JSON-serialisable dict (with the default `json_mode`) with top-level keys `k`; `trainset`, one entry per training example holding its fields and input keys (the entry's layout is up to you); and `trainset_vectors`, the `trainset_vectors` attribute as it stands when dumped, one row (a list of numbers) per row of the array. The two lists are stored independently, so a `KNN` whose `trainset_vectors` has a different number of rows than its trainset dumps a dict with lists of different lengths.
- `load_state(state) -> KNN`: restores `k`, the training examples and the vectors from such a dict, without calling the vectorizer, and returns the `KNN`. The restored examples are equal to the originals and have the same `inputs()`. A dict whose `trainset_vectors` has a different length from its `trainset` raises `ValueError`, checked when loading.
- `KNN.from_state(state, vectorizer)`: a classmethod building a `KNN` from such a dict, without calling `vectorizer`; the vectorizer is then used only to embed queries.
- `reset()` keeps the training examples and vectors (so `reset_copy()` of a program holding a `KNN` works and keeps them).
- Calling a restored `KNN` returns the same neighbours, in the same order, as the original for the same query.

### `KNNFewShot`

- `compile(student, *, teacher=None)` returns a program that holds the optimizer's retriever as its attribute `knn`, and that uses `program.knn` (looked up when the program is called) to pick the neighbours. Everything else about the call is as today: the neighbours are compiled into demos with `BootstrapFewShot(**few_shot_bootstrap_args)`.
- This concerns students that are modules holding their predictors as attributes, such as `dspy.ChainOfThought` or your own `dspy.Module` subclass. (A bare `dspy.Predict` saves only its own state, as today; it is out of scope.)
- For such programs, `program.save(path)` (JSON) stores the retriever under the key `"knn"`, next to the predictors' state, and `program.load(path)` on a program compiled by any `KNNFewShot` restores it, so that the loaded program picks the saved neighbours.
- `KNNFewShot.from_saved(path, vectorizer, **few_shot_bootstrap_args)`: a classmethod returning a `KNNFewShot` whose retriever is restored from the `"knn"` state of the JSON file at `path`, without calling `vectorizer` on the training set. A file without `"knn"` state raises `ValueError`.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
