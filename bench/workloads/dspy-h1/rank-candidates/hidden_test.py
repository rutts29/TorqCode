"""Hidden tests for choosing among attempts with a ranking function, written from the task's prompt."""

import pytest

import dspy
from dspy.predict.best_of_n import BestOfN
from dspy.predict.refine import Refine
from dspy.utils.dummies import DummyLM


def make_counter():
    count = [0]

    def tick():
        count[0] += 1
        return count[0]

    tick.count = count
    return tick


class CountingModule(dspy.Module):
    """Counts attempts through a function, which survives the module's deepcopy per attempt."""

    def __init__(self, fail_on=()):
        super().__init__()
        self.predictor = dspy.Predict("question -> answer")
        self.fail_on = frozenset(fail_on)
        self.tick = make_counter()

    @property
    def calls(self):
        return self.tick.count

    def forward(self, **kwargs):
        attempt = self.tick()
        prediction = self.predictor(**kwargs)
        if attempt in self.fail_on:
            raise RuntimeError(f"attempt {attempt} failed")
        return prediction


def answers(*values):
    return DummyLM([{"answer": value} for value in values])


def test_score_list_picks_highest_and_earliest_on_tie():
    seen = []

    def rank(args, preds):
        seen.append((args, list(preds)))
        return [0.1, 0.9, 0.5, 0.9]

    module = CountingModule()
    with dspy.context(lm=answers("w", "x", "y", "z")):
        result = BestOfN(module=module, N=4, rank_fn=rank)(question="q")

    assert len(seen) == 1
    args, preds = seen[0]
    assert args == {"question": "q"}
    assert [p.answer for p in preds] == ["w", "x", "y", "z"]
    assert result is preds[1]
    assert result.answer == "x"
    assert module.calls[0] == 4


def test_index_return_and_tuple_scores():
    module = CountingModule()
    with dspy.context(lm=answers("a", "b", "c")):
        result = BestOfN(module=module, N=3, rank_fn=lambda args, preds: 2)(question="q")
    assert result.answer == "c"

    module = CountingModule()
    with dspy.context(lm=answers("a", "b", "c")):
        result = BestOfN(module=module, N=3, rank_fn=lambda args, preds: (3, 7, -1))(question="q")
    assert result.answer == "b"


def test_constructor_needs_reward_fn_or_rank_fn():
    module = CountingModule()
    assert BestOfN(module=module, N=2, rank_fn=lambda args, preds: 0).N == 2
    assert BestOfN(module, 2, lambda args, pred: 1.0, 1.0).threshold == 1.0
    with pytest.raises(ValueError):
        BestOfN(module=module, N=2)


def test_invalid_rankings_raise_value_error_and_rank_errors_propagate():
    class BoomError(Exception):
        pass

    def boom(args, preds):
        raise BoomError("no")

    module = CountingModule()
    with dspy.context(lm=answers("a", "b", "a", "b", "a", "b", "a", "b", "a", "b")):
        BestOfN(module=module, N=2, rank_fn=lambda args, preds: 0)(question="q")
        for bad in (5, [1.0], "first", -1):
            with pytest.raises(ValueError):
                BestOfN(module=module, N=2, rank_fn=lambda args, preds, bad=bad: bad)(question="q")
    with dspy.context(lm=answers("a", "b")):
        with pytest.raises(BoomError):
            BestOfN(module=module, N=2, rank_fn=boom)(question="q")


def test_reward_threshold_stops_early_then_rank_fn_chooses_among_attempts_run():
    seen = []

    def rank(args, preds):
        seen.append([p.answer for p in preds])
        return 0

    module = CountingModule()
    with dspy.context(lm=answers("A", "B", "C", "D")):
        result = BestOfN(
            module=module,
            N=4,
            reward_fn=lambda args, pred: 1.0 if pred.answer == "B" else 0.0,
            threshold=1.0,
            rank_fn=rank,
        )(question="q")
    assert module.calls[0] == 2
    assert seen == [["A", "B"]]
    assert result.answer == "A"


def test_reward_without_threshold_runs_every_attempt():
    rewards = {"A": 5.0, "B": 1.0, "C": 3.0}
    module = CountingModule()
    with dspy.context(lm=answers("A", "B", "C")):
        result = BestOfN(module=module, N=3, reward_fn=lambda args, pred: rewards[pred.answer])(question="q")
    assert module.calls[0] == 3
    assert result.answer == "A"


def test_failed_attempts_are_not_ranked_and_winner_trace_is_kept():
    seen = []

    def rank(args, preds):
        seen.append([p.answer for p in preds])
        return [1, 2]

    module = CountingModule(fail_on={2})
    with dspy.context(lm=answers("A", "B", "C"), trace=[]):
        result = BestOfN(module=module, N=3, rank_fn=rank)(question="q")
        trace = list(dspy.settings.trace)
    assert seen == [["A", "C"]]
    assert result.answer == "C"
    assert len(trace) == 1
    assert trace[0][2].answer == "C"


def test_refine_uses_rank_fn_for_the_final_choice():
    seen = []

    def rank(args, preds):
        seen.append([p.answer for p in preds])
        return [1.0 if p.answer == "B" else 0.0 for p in preds]

    lm = DummyLM(
        [
            {"answer": "A"},
            {"discussion": "too long", "advice": {"self": "be short"}},
            {"answer": "B"},
            {"discussion": "still long", "advice": {"self": "be shorter"}},
            {"answer": "C"},
        ]
    )
    module = CountingModule()
    with dspy.context(lm=lm, trace=[]):
        refine = Refine(
            module=module,
            N=3,
            reward_fn=lambda args, pred: {"A": 0.3, "B": 0.1, "C": 0.2}[pred.answer],
            threshold=1.0,
            rank_fn=rank,
        )
        result = refine(question="q")
        trace = list(dspy.settings.trace)
    assert module.calls[0] == 3
    assert seen == [["A", "B", "C"]]
    assert result.answer == "B"
    assert trace[-1][2].answer == "B"


def test_rank_by_agreement_picks_the_most_common_answer():
    from dspy.predict.best_of_n import rank_by_agreement

    rank = rank_by_agreement("answer")
    preds = [dspy.Prediction(answer=a) for a in ["Paris", "Lyon", " paris ", "LYON", "PARIS"]]
    assert list(rank({}, preds)) == [3, 2, 3, 2, 3]

    module = CountingModule()
    with dspy.context(lm=answers("Lyon", "Paris", "lyon ", "Nice", "PARIS", "paris")):
        result = BestOfN(module=module, N=6, rank_fn=rank_by_agreement("answer"))(question="q")
    assert result.answer == "Paris"
    assert module.calls[0] == 6
