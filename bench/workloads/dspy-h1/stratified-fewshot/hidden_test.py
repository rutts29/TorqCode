"""Hidden tests for label-covering few-shot demo selection, written from the task's prompt."""

import random
from collections import Counter

import pytest

import dspy
from dspy.teleprompt import BootstrapFewShot, LabeledFewShot
from dspy.utils.dummies import DummyLM


def sampler():
    from dspy.teleprompt.vanilla import stratified_sample

    return stratified_sample


def ex(i, label):
    return dspy.Example(text=f"t{i}", label=label).with_inputs("text")


# labels in trainset order: a a a a b b c  (a first seen at 0, b at 4, c at 6)
SKEWED = [ex(0, "a"), ex(1, "a"), ex(2, "a"), ex(3, "a"), ex(4, "b"), ex(5, "b"), ex(6, "c")]


def texts(examples):
    return [e.text for e in examples]


def test_deterministic_selection_without_rng():
    sample = sampler()
    assert texts(sample(SKEWED, 3, "label")) == ["t0", "t4", "t6"]
    assert texts(sample(SKEWED, 5, "label")) == ["t0", "t1", "t4", "t5", "t6"]
    assert texts(sample(SKEWED, 6, "label")) == ["t0", "t1", "t2", "t4", "t5", "t6"]
    assert texts(sample(SKEWED, 100, "label")) == texts(SKEWED)
    assert sample(SKEWED, 0, "label") == []
    assert sample([], 4, "label") == []


def test_fewer_slots_than_labels_and_ties_follow_first_appearance():
    sample = sampler()
    assert texts(sample(SKEWED, 2, "label")) == ["t0", "t4"]
    # b and c both have two examples; c appears first, so it wins the single slot after a.
    data = [ex(0, "c"), ex(1, "a"), ex(2, "a"), ex(3, "a"), ex(4, "b"), ex(5, "c"), ex(6, "b")]
    assert texts(sample(data, 2, "label")) == ["t0", "t1"]
    assert texts(sample(data, 4, "label")) == ["t0", "t1", "t2", "t4"]


def test_per_label_cap_and_callable_key():
    sample = sampler()
    assert texts(sample(SKEWED, 10, "label", per_label=1)) == ["t0", "t4", "t6"]
    assert texts(sample(SKEWED, 10, "label", per_label=2)) == ["t0", "t1", "t4", "t5", "t6"]

    parity = sample(SKEWED, 4, lambda e: int(e.text[1:]) % 2)
    # even: t0 t2 t4 t6 (4), odd: t1 t3 t5 (3) -> rounds: t0 t1, t2 t3
    assert texts(parity) == ["t0", "t1", "t2", "t3"]


def test_missing_field_raises_value_error_naming_it():
    sample = sampler()
    assert len(sample(SKEWED, 2, "label")) == 2
    data = SKEWED + [dspy.Example(text="t9").with_inputs("text")]
    with pytest.raises(ValueError, match="label"):
        sample(data, 3, "label")


def test_with_rng_covers_labels_balanced_and_reproducible():
    sample = sampler()
    data = [ex(i, "major") for i in range(30)] + [ex(100 + i, f"minor{i % 4}") for i in range(8)]
    random.Random(7).shuffle(data)

    picked = sample(data, 9, "label", rng=random.Random(0))
    counts = Counter(e.label for e in picked)
    assert len(picked) == 9
    assert set(counts) == {"major", "minor0", "minor1", "minor2", "minor3"}
    assert max(counts.values()) - min(counts.values()) <= 1
    assert counts["major"] == 2  # the largest group takes the first extra slot

    again = sample(data, 9, "label", rng=random.Random(0))
    assert texts(again) == texts(picked)
    assert all(any(p is d for d in data) for p in picked)


def test_labeled_few_shot_stratifies_each_predictor():
    class Two(dspy.Module):
        def __init__(self):
            super().__init__()
            self.first = dspy.Predict("text -> label")
            self.second = dspy.Predict("text -> label")

    data = [ex(i, "x") for i in range(20)] + [ex(50, "y"), ex(51, "z")]

    compiled = LabeledFewShot(k=3, stratify_by="label").compile(Two(), trainset=data)
    for predictor in compiled.predictors():
        assert sorted(d.label for d in predictor.demos) == ["x", "y", "z"]

    ordered = LabeledFewShot(k=4, stratify_by="label").compile(Two(), trainset=data, sample=False)
    assert texts(ordered.first.demos) == ["t0", "t1", "t50", "t51"]

    capped = LabeledFewShot(k=10, stratify_by="label", per_label=1).compile(Two(), trainset=data, sample=False)
    assert texts(capped.second.demos) == ["t0", "t50", "t51"]

    with pytest.raises(ValueError):
        LabeledFewShot(k=3, per_label=1)


def test_bootstrap_few_shot_stratifies_its_labeled_demos():
    data = [ex(i, "x") for i in range(12)] + [ex(60, "y"), ex(61, "z")]
    lm = DummyLM([{"label": "x"}] * 40)
    with dspy.context(lm=lm):
        optimizer = BootstrapFewShot(
            metric=lambda example, pred, trace=None: False,
            max_bootstrapped_demos=1,
            max_labeled_demos=3,
            stratify_by="label",
        )
        compiled = optimizer.compile(dspy.Predict("text -> label"), trainset=data)
    labels = sorted(d.label for d in compiled.predictors()[0].demos)
    assert labels == ["x", "y", "z"]

    with pytest.raises(ValueError):
        BootstrapFewShot(metric=None, per_label=2)
