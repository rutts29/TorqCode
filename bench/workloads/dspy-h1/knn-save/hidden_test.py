"""Hidden tests for saving and loading KNNFewShot programs, written from the task's prompt."""

import json

import numpy as np
import pytest

import dspy
from dspy.predict.knn import KNN
from dspy.predict.parameter import Parameter
from dspy.teleprompt.knn_fewshot import KNNFewShot
from dspy.utils.dummies import DummyLM

WORDS = ["capital", "ocean", "sum", "color", "planet"]


class CountingVectorizer:
    def __init__(self):
        self.calls = []

    def __call__(self, texts):
        self.calls.append(list(texts))
        rows = [[float(text.lower().count(word)) + 0.01 for word in WORDS] for text in texts]
        return np.array(rows, dtype=np.float32)


class QA(dspy.Module):
    def __init__(self):
        super().__init__()
        self.answer = dspy.Predict("question -> answer")

    def forward(self, **kwargs):
        return self.answer(**kwargs)


def trainset():
    return [
        dspy.Example(question="What is the capital of France?", answer="Paris", note="n1").with_inputs("question"),
        dspy.Example(question="Which ocean is largest?", answer="Pacific", note="n2").with_inputs("question"),
        dspy.Example(question="What is the sum of 2 and 2?", answer="4", note="n3").with_inputs("question"),
        dspy.Example(question="What color is the sky?", answer="Blue", note="n4").with_inputs("question"),
        dspy.Example(question="Which planet is red?", answer="Mars", note="n5").with_inputs("question"),
    ]


def test_knn_is_a_parameter_and_round_trips_without_embedding():
    vectorizer = CountingVectorizer()
    knn = KNN(2, trainset(), vectorizer)
    assert isinstance(knn, Parameter) and not isinstance(knn, dspy.Predict)
    original = knn(question="the capital city")

    state = json.loads(json.dumps(knn.dump_state()))
    calls_before = len(vectorizer.calls)
    restored = KNN.from_state(state, vectorizer)
    assert len(vectorizer.calls) == calls_before

    again = restored(question="the capital city")
    assert again == original
    assert [dict(e.inputs()) for e in restored.trainset] == [dict(e.inputs()) for e in trainset()]
    assert restored.trainset == trainset()
    assert restored.k == 2


def test_load_state_into_an_existing_knn_and_bad_state():
    vectorizer = CountingVectorizer()
    source = KNN(3, trainset(), vectorizer)
    target = KNN(1, trainset()[:2], vectorizer)
    assert target.load_state(source.dump_state()) is target
    assert target.k == 3
    assert len(target.trainset) == 5
    assert target(question="what color?") == source(question="what color?")

    mismatched = KNN(2, trainset(), vectorizer)
    mismatched.trainset_vectors = mismatched.trainset_vectors[:-1]
    with pytest.raises(ValueError):
        KNN.from_state(json.loads(json.dumps(mismatched.dump_state())), vectorizer)


def test_compiled_program_holds_the_knn_and_saves_it(tmp_path):
    vectorizer = CountingVectorizer()
    optimizer = KNNFewShot(k=2, trainset=trainset(), vectorizer=vectorizer, max_bootstrapped_demos=0)
    program = optimizer.compile(QA())

    assert isinstance(program.knn, KNN)
    assert [name for name, _ in program.named_predictors()] == ["answer"]
    assert "knn" not in dict(program.named_predictors())

    path = tmp_path / "program.json"
    program.save(str(path))
    saved = json.loads(path.read_text())
    assert "knn" in saved
    assert "Paris" in json.dumps(saved["knn"])


def test_from_saved_restores_without_embedding_the_trainset_and_picks_saved_neighbours(tmp_path):
    vectorizer = CountingVectorizer()
    optimizer = KNNFewShot(k=1, trainset=trainset(), vectorizer=vectorizer, max_bootstrapped_demos=0)
    program = optimizer.compile(QA())
    path = tmp_path / "program.json"
    program.save(str(path))

    fresh = CountingVectorizer()
    restored_optimizer = KNNFewShot.from_saved(str(path), vectorizer=fresh, max_bootstrapped_demos=0)
    assert fresh.calls == []
    restored = restored_optimizer.compile(QA())

    lm = DummyLM([{"answer": "x"}])
    with dspy.context(lm=lm, adapter=dspy.ChatAdapter()):
        restored(question="Which planet do we see at night?")
    assert len(fresh.calls) == 1
    assert len(fresh.calls[0]) == 1  # only the query was embedded
    prompt = str(lm.history[-1]["messages"])
    assert "Which planet is red?" in prompt and "Mars" in prompt
    assert "Paris" not in prompt

    with pytest.raises(ValueError):
        no_knn = tmp_path / "plain.json"
        dspy.Predict("question -> answer").save(str(no_knn))
        KNNFewShot.from_saved(str(no_knn), vectorizer=fresh)


def test_load_restores_the_retriever_into_a_freshly_compiled_program(tmp_path):
    vectorizer = CountingVectorizer()
    big = KNNFewShot(k=1, trainset=trainset(), vectorizer=vectorizer, max_bootstrapped_demos=0)
    path = tmp_path / "program.json"
    big.compile(QA()).save(str(path))

    small_trainset = [dspy.Example(question="Which ocean is largest?", answer="Pacific").with_inputs("question")]
    other = KNNFewShot(k=1, trainset=small_trainset, vectorizer=vectorizer, max_bootstrapped_demos=0)
    program = other.compile(QA())
    program.load(str(path))
    assert len(program.knn.trainset) == 5

    lm = DummyLM([{"answer": "x"}])
    with dspy.context(lm=lm, adapter=dspy.ChatAdapter()):
        program(question="What color is grass?")
    prompt = str(lm.history[-1]["messages"])
    assert "What color is the sky?" in prompt
    assert "Pacific" not in prompt


def test_reset_copy_keeps_the_retriever():
    vectorizer = CountingVectorizer()
    knn = KNN(2, trainset(), vectorizer)
    knn.reset()
    assert len(knn.trainset) == 5

    optimizer = KNNFewShot(k=2, trainset=trainset(), vectorizer=vectorizer, max_bootstrapped_demos=0)
    program = optimizer.compile(QA())
    copy = program.reset_copy()
    assert len(copy.knn.trainset) == 5
    assert copy.knn(question="sum") == program.knn(question="sum")
