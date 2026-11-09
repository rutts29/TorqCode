"""Hidden tests for metadata and filters in the embeddings retriever, written from the task's prompt."""

import json
import os

import numpy as np
import pytest

from dspy.retrievers.embeddings import Embeddings, EmbeddingsWithScores

CORPUS = [
    "cat on a mat",  # 0  cat
    "cat and dog together",  # 1  cat + dog
    "dog in the park",  # 2  dog
    "bird in the sky",  # 3  bird
    "fish in the sea",  # 4  fish
]

META = [
    {"animal": "cat", "src": "a"},
    {"animal": "cat", "src": "b"},
    {"animal": "dog", "src": "a"},
    {"animal": "bird", "src": "c"},
    {"animal": "fish", "src": "b", "wet": True},
]

AXES = ["cat", "dog", "bird", "fish", "frog"]


def embedder(texts):
    rows = []
    for text in texts:
        row = np.array([float(text.count(word)) for word in AXES], dtype=np.float32)
        row = row + np.float32(0.01)
        rows.append(row)
    return np.stack(rows)


def make(cls=Embeddings, **kwargs):
    kwargs.setdefault("k", 2)
    return cls(corpus=list(CORPUS), embedder=embedder, metadata=[dict(m) for m in META], **kwargs)


def test_metadata_is_returned_aligned_with_passages_and_indices():
    retriever = make()
    result = retriever("cat")
    assert result.indices[0] in (0, 1)
    assert len(result.metadata) == len(result.passages) == len(result.indices) == 2
    for passage, index, meta in zip(result.passages, result.indices, result.metadata, strict=True):
        assert passage == CORPUS[index]
        assert meta == META[index]

    scored = make(EmbeddingsWithScores, k=3)("fish")
    assert scored.indices[0] == 4
    assert scored.metadata[0] == {"animal": "fish", "src": "b", "wet": True}
    assert len(scored.scores) == len(scored.metadata) == 3


def test_without_metadata_each_passage_has_an_empty_dict_and_copies_are_kept():
    plain = Embeddings(corpus=list(CORPUS), embedder=embedder, k=3)
    result = plain("dog")
    assert result.metadata == [{}, {}, {}]

    caller_meta = [dict(m) for m in META]
    retriever = Embeddings(corpus=list(CORPUS), embedder=embedder, k=1, metadata=caller_meta)
    caller_meta[3]["animal"] = "changed by caller"
    first = retriever("bird")
    assert first.metadata == [{"animal": "bird", "src": "c"}]
    first.metadata[0]["animal"] = "changed by reader"
    again = retriever("bird")
    assert again.metadata == [{"animal": "bird", "src": "c"}]


def test_constructor_rejects_bad_metadata():
    assert make()("cat").metadata[0] == META[0]
    with pytest.raises(ValueError):
        Embeddings(corpus=list(CORPUS), embedder=embedder, metadata=[{}] * 4)
    with pytest.raises(TypeError):
        Embeddings(corpus=list(CORPUS), embedder=embedder, metadata=[{}, {}, "x", {}, {}])


def test_dict_filter_matches_before_ranking():
    retriever = make(k=2)
    # The best passage for "dog cat" is 1, which has animal=cat; with the filter only dog passages qualify.
    result = retriever("dog cat", filter={"animal": "dog"})
    assert result.indices == [2]
    assert result.metadata == [META[2]]

    one_of = retriever("dog", filter={"animal": ["dog", "fish"]})
    assert one_of.indices == [2, 4]
    assert [m["animal"] for m in one_of.metadata] == ["dog", "fish"]

    several_keys = retriever("cat", filter={"animal": "cat", "src": "b"})
    assert several_keys.indices == [1]

    missing_key = retriever("fish", filter={"wet": True})
    assert missing_key.indices == [4]

    as_tuple = retriever("bird", filter={"src": ("c", "zzz")})
    assert as_tuple.indices == [3]


def test_callable_filter_empty_result_and_bad_filter():
    retriever = make(EmbeddingsWithScores, k=3)
    result = retriever("cat", filter=lambda meta: meta["src"] != "a")
    assert result.indices[0] == 1
    assert 0 not in result.indices and 2 not in result.indices
    assert len(result.indices) == 3

    nothing = retriever("cat", filter={"animal": "unicorn"})
    assert nothing.passages == [] and nothing.indices == [] and nothing.metadata == [] and nothing.scores == []

    with pytest.raises(TypeError):
        retriever("cat", filter="animal=cat")


def test_k_overrides_for_one_call():
    retriever = make(k=2)
    assert len(retriever("cat", k=4).indices) == 4
    assert len(retriever("cat").indices) == 2
    assert len(retriever("cat", k=1, filter={"src": ["a", "b"]}).indices) == 1


def test_add_appends_searchable_passages_with_metadata():
    calls = []

    def counting_embedder(texts):
        calls.append(list(texts))
        return embedder(texts)

    retriever = Embeddings(corpus=list(CORPUS), embedder=counting_embedder, k=1, metadata=[dict(m) for m in META])
    calls.clear()
    retriever.add(["frog frog frog"], metadata=[{"animal": "frog", "src": "d"}])
    assert calls == [["frog frog frog"]]

    result = retriever("frog")
    assert result.indices == [5]
    assert result.passages == ["frog frog frog"]
    assert result.metadata == [{"animal": "frog", "src": "d"}]
    assert retriever("frog", filter={"src": "a"}).indices[0] in (0, 2)

    retriever.add(["another frog"])
    both = retriever("frog", k=2)
    assert sorted(both.indices) == [5, 6]
    by_index = dict(zip(both.indices, both.metadata, strict=True))
    assert by_index == {5: {"animal": "frog", "src": "d"}, 6: {}}
    assert retriever("frog", k=7, filter=lambda m: m == {}).indices == [6]

    with pytest.raises(ValueError):
        retriever.add(["x", "y"], metadata=[{}])
    with pytest.raises(TypeError):
        retriever.add(["x"], metadata=[["not", "a", "dict"]])
    assert len(retriever("frog", k=50).indices) == 7


def test_save_and_load_keep_metadata_and_old_saves_still_load(tmp_path):
    retriever = make(k=2)
    retriever.add(["frog frog"], metadata=[{"animal": "frog"}])
    path = str(tmp_path / "saved")
    retriever.save(path)

    loaded = Embeddings.from_saved(path, embedder)
    result = loaded("frog", k=1)
    assert result.indices == [5]
    assert result.metadata == [{"animal": "frog"}]
    assert loaded("dog cat", filter={"animal": "dog"}).indices == [2]

    other = Embeddings(corpus=["placeholder"], embedder=embedder, metadata=[{"x": 1}])
    other.load(path, embedder)
    assert other("fish", k=1).metadata == [META[4]]

    # A directory written before metadata existed.
    with open(os.path.join(path, "config.json")) as f:
        config = json.load(f)
    old = {key: config[key] for key in ("k", "normalize", "corpus", "has_faiss_index")}
    with open(os.path.join(path, "config.json"), "w") as f:
        json.dump(old, f)
    legacy = Embeddings.from_saved(path, embedder)
    legacy_result = legacy("frog", k=2)
    assert legacy_result.metadata == [{}, {}]
    assert legacy("frog", k=1, filter=lambda m: True).indices == [5]
