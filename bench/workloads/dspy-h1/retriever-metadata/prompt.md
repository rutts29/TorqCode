# Metadata and filters for the embeddings retriever

`dspy.retrievers.Embeddings` returns passages and their corpus indices, nothing else. Real corpora carry more than text: a source URL to cite, a document id, a date, an access level. Today users keep a parallel list and look each index up by hand, and they cannot restrict a search to, say, one product's documentation without building a separate retriever per subset. Let a corpus carry one metadata dictionary per passage, return it with each hit, and filter on it at search time. A growing corpus also needs a way to add passages without re-embedding everything.

```python
retriever = Embeddings(
    corpus=["Reset your password from the login page.", "Invoices are emailed monthly.", ...],
    embedder=embedder,
    k=3,
    metadata=[{"product": "auth", "url": "https://..."}, {"product": "billing", "url": "https://..."}, ...],
)
hits = retriever("how do I change my password?", filter={"product": ["auth", "sso"]})
for passage, meta in zip(hits.passages, hits.metadata):
    print(passage, meta["url"])

retriever.add(["SSO is configured per workspace."], metadata=[{"product": "sso"}])
```

## What to build

The retriever is `Embeddings` in `dspy/retrievers/embeddings.py`, with its subclass `EmbeddingsWithScores` in the same file. Keep the existing behaviour for callers who pass none of the new arguments, apart from the new `metadata` entry in the result.

## Interface the acceptance tests rely on

### `Embeddings(corpus, embedder, k=5, ..., metadata=None)`

A new keyword argument `metadata: list[dict[str, Any]] | None = None`.

- When given, it holds one dictionary per corpus passage, in corpus order. If its length differs from the corpus, the constructor raises `ValueError`. If an entry is not a `dict`, the constructor raises `TypeError`.
- When `None`, every passage has an empty metadata dictionary.
- The retriever keeps its own copies: changing the caller's dictionaries afterwards does not change what searches return, and changing a dictionary returned by a search does not change later results.

### `forward(query, k=None, filter=None)` (and `__call__`)

- `k`, when given, overrides the retriever's `k` for this call only.
- The result is a `dspy.Prediction` with `passages`, `indices` and, new, `metadata`: a list with the metadata dictionary of each returned passage, aligned with `passages` and `indices`. `EmbeddingsWithScores` returns `scores` as well, also aligned.
- `filter` restricts the search to passages whose metadata matches. Matching happens before ranking: the result is the top `k` passages among the matching ones, best first, so a better passage that does not match never takes a slot. If fewer than `k` passages match, all matching passages are returned; if none match, the three lists (four with scores) are empty.
- A `filter` may be:
  - a `dict`: a passage matches when, for every key, its metadata has the key and the value is equal to the filter's value. If the filter's value is a `list`, `tuple` or `set`, the metadata value must be equal to one of its items instead.
  - a callable taking the passage's metadata dictionary and returning a truthy value for passages that match.
  - Anything else raises `TypeError`.
- With a filter, the ranking among matching passages is exact (every matching passage is scored against the query), also when the retriever uses a FAISS index.

### `add(passages, metadata=None)`

Appends `passages` (a list of strings) to the corpus, embedding only the new passages with the retriever's embedder and normalising them like the rest when `normalize` is on. `metadata` follows the constructor's rules for the new passages (`ValueError` on a length mismatch, `TypeError` on a non-dict entry, empty dictionaries when `None`); on an error nothing is added. New passages get the next corpus indices and are searchable right away, with and without filters. If the retriever has a FAISS index, it must also find the new passages.

### Saving and loading

`save(path)` also stores the metadata, and `load(path, embedder)` and `Embeddings.from_saved(path, embedder)` restore it, including passages added with `add`. A directory saved before this change (a `config.json` without metadata) still loads, with an empty metadata dictionary for every passage.

## How to work

- This is a local fork with no upstream. Do not open issues or pull requests anywhere.
- Write your own tests under `tests/`, next to the related tests, and make sure they pass along with the tests around your change.
- Follow the conventions in this repository's own contributor instructions.
- Keep the change focused on this task.
