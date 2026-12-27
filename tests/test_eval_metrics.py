"""Measures against values worked out by hand; numpy and scikit-learn are only a second opinion when installed."""
import random

import pytest

from plumbline.evalkit import metrics as m


def test_confusion_by_hand():
    truth = [True, True, True, False, False, False, False, False]
    flagged = [True, True, False, True, False, False, False, False]
    counts = m.Confusion.of(truth, flagged)
    assert (counts.tp, counts.fp, counts.tn, counts.fn) == (2, 1, 4, 1)
    assert counts.precision == pytest.approx(2 / 3)
    assert counts.recall == pytest.approx(2 / 3)
    assert counts.f1 == pytest.approx(2 / 3)
    assert counts.fpr == pytest.approx(1 / 5)
    assert counts + m.Confusion(1, 0, 0, 0) == m.Confusion(3, 1, 4, 1)


def test_nothing_to_divide_by_is_none_not_zero():
    empty = m.Confusion()
    assert empty.precision is empty.recall is empty.f1 is empty.fpr is None
    assert m.Confusion(fn=3).recall == 0.0
    assert m.Confusion(fn=3).precision is None
    assert m.rate(0, 0) == {"count": 0, "total": 0, "rate": None, "ci95": None}
    assert m.average_precision([False, False], [0.1, 0.9]) is None
    assert m.percentile([], 50) is None
    assert m.summary([])["mean"] is None


def test_unequal_lists_are_an_error():
    with pytest.raises(ValueError):
        m.Confusion.of([True], [True, False])
    with pytest.raises(ValueError):
        m.average_precision([True], [])


def test_wilson_by_hand():
    # 7 of 8: centre (0.875 + 3.8415/16) / (1 + 3.8415/8) = 0.75335, half width 0.22424.
    assert m.wilson(7, 8) == pytest.approx((0.52911, 0.97759), abs=1e-4)
    # 0 of 10: upper limit z^2 / (n + z^2) = 3.8415 / 13.8415.
    assert m.wilson(0, 10) == pytest.approx((0.0, 0.27753), abs=1e-4)
    assert m.wilson(10, 10) == pytest.approx((0.72247, 1.0), abs=1e-4)
    assert m.wilson(50, 100) == pytest.approx((0.40383, 0.59617), abs=1e-4)
    with pytest.raises(ValueError):
        m.wilson(3, 2)


def test_average_precision_by_hand():
    # Ranked + - + -: precision 1 at recall 1/2, then 2/3 at recall 1.
    assert m.average_precision([True, False, True, False], [0.9, 0.8, 0.7, 0.1]) == pytest.approx(0.5 + 0.5 * 2 / 3)
    assert m.average_precision([True, True, False], [0.9, 0.8, 0.1]) == pytest.approx(1.0)
    # The order inside a tie must not matter: one threshold catches both, precision 1/2.
    assert m.average_precision([True, False], [0.5, 0.5]) == m.average_precision([False, True], [0.5, 0.5]) == pytest.approx(0.5)
    assert m.pr_auc is m.average_precision


def test_percentile_by_hand():
    assert m.percentile([4, 1, 3, 2], 50) == 2.5
    assert m.percentile([1, 2, 3, 4, 5], 95) == pytest.approx(4.8)
    assert m.percentile([7], 99) == 7
    with pytest.raises(ValueError):
        m.percentile([1], 101)


def test_bootstrap_resamples_whole_groups_and_repeats():
    # One noisy server holds every flagged tool, so the interval must be wide although there are 220 tools.
    groups = {"noisy": (20, 20), **{f"quiet-{i}": (0, 20) for i in range(10)}}
    low, high = m.bootstrap_groups(groups, m.pooled_ratio)
    assert low == 0.0 and high >= 0.25
    wilson_low, wilson_high = m.wilson(20, 220)
    assert high - low > wilson_high - wilson_low
    shuffled = dict(reversed(list(groups.items())))
    assert m.bootstrap_groups(shuffled, m.pooled_ratio) == [low, high]


def test_bootstrap_refuses_when_there_is_too_little():
    assert m.bootstrap_groups({"only": (1, 2)}, m.pooled_ratio) is None
    # Undefined whenever both draws hit the empty group: about a quarter of the draws.
    assert m.bootstrap_groups({"empty": (0, 0), "full": (1, 1)}, m.pooled_ratio) is None


def test_bootstrap_of_equal_groups_has_no_width():
    assert m.bootstrap_groups({"a": (1, 4), "b": (1, 4), "c": (1, 4)}, m.pooled_ratio) == [0.25, 0.25]


def test_against_numpy_and_scikit_learn():
    numpy = pytest.importorskip("numpy")
    sklearn_metrics = pytest.importorskip("sklearn.metrics")
    draw = random.Random(3)
    for _ in range(20):
        truth = [draw.random() < 0.4 for _ in range(50)] + [True]
        scores = [round(draw.random(), 1) for _ in truth]       # one decimal gives many ties
        assert m.average_precision(truth, scores) == pytest.approx(sklearn_metrics.average_precision_score(truth, scores))
        for q in (5, 50, 95, 99):
            assert m.percentile(scores, q) == pytest.approx(numpy.percentile(scores, q))
