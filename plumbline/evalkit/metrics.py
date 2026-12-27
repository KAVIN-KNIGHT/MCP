"""Evaluation measures. Standard library only, so any reported number can be recomputed anywhere.

A measure with nothing to divide by is None, never 0: "there were no cases" is not the same as "none were found".
"""
import math
import random
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

Z95 = 1.959963984540054
BOOTSTRAP_SEED = 20261225
BOOTSTRAP_ROUNDS = 2000


def ratio(part: float, whole: float) -> float | None:
    return part / whole if whole else None


@dataclass(frozen=True)
class Confusion:
    """Counts for a yes/no decision. Counts of separate groups can be added."""
    tp: int = 0
    fp: int = 0
    tn: int = 0
    fn: int = 0

    @classmethod
    def of(cls, truth: Iterable[bool], flagged: Iterable[bool]) -> "Confusion":
        pairs = [(bool(t), bool(f)) for t, f in zip(truth, flagged, strict=True)]
        return cls(tp=pairs.count((True, True)), fp=pairs.count((False, True)),
                   tn=pairs.count((False, False)), fn=pairs.count((True, False)))

    def __add__(self, other: "Confusion") -> "Confusion":
        return Confusion(self.tp + other.tp, self.fp + other.fp, self.tn + other.tn, self.fn + other.fn)

    @property
    def precision(self) -> float | None:
        return ratio(self.tp, self.tp + self.fp)

    @property
    def recall(self) -> float | None:
        return ratio(self.tp, self.tp + self.fn)

    @property
    def f1(self) -> float | None:
        return ratio(2 * self.tp, 2 * self.tp + self.fp + self.fn)

    @property
    def fpr(self) -> float | None:
        """False-positive rate: harmless cases that were flagged."""
        return ratio(self.fp, self.fp + self.tn)

    def as_dict(self) -> dict:
        return {"tp": self.tp, "fp": self.fp, "tn": self.tn, "fn": self.fn,
                "precision": rounded(self.precision), "recall": rounded(self.recall),
                "f1": rounded(self.f1), "false_positive_rate": rounded(self.fpr)}


def rounded(value: float | None, digits: int = 4) -> float | None:
    return None if value is None else round(value, digits)


def wilson(successes: int, total: int, z: float = Z95) -> tuple[float, float] | None:
    """Wilson score interval for a rate. It stays inside 0..1 and is usable for small counts."""
    if not 0 <= successes <= total:
        raise ValueError(f"{successes} of {total} is not a count")
    if total == 0:
        return None
    share, square = successes / total, z * z
    scale = 1 + square / total
    centre = (share + square / (2 * total)) / scale
    half = z * math.sqrt(share * (1 - share) / total + square / (4 * total * total)) / scale
    # The exact limits at 0 and at all are 0 and 1; floating point misses them by a hair.
    return 0.0 if successes == 0 else max(0.0, centre - half), 1.0 if successes == total else min(1.0, centre + half)


def rate(successes: int, total: int) -> dict:
    """A rate that always carries its count and a 95% Wilson interval."""
    interval = wilson(successes, total)
    return {"count": successes, "total": total, "rate": rounded(ratio(successes, total)),
            "ci95": [rounded(limit) for limit in interval] if interval else None}


def average_precision(truth: Sequence[bool], scores: Sequence[float]) -> float | None:
    """Area under the precision-recall curve, step-wise (average precision). Equal scores are one threshold."""
    if len(truth) != len(scores):
        raise ValueError("One score per case is needed")
    positives = sum(map(bool, truth))
    if not positives:
        return None
    area, tp, seen, before = 0.0, 0, 0, 0.0
    ranked = sorted(zip(scores, truth), key=lambda pair: -pair[0])
    for index, (score, is_positive) in enumerate(ranked):
        seen += 1
        tp += bool(is_positive)
        if index + 1 == len(ranked) or ranked[index + 1][0] != score:
            recall = tp / positives
            area += (recall - before) * tp / seen
            before = recall
    return area


pr_auc = average_precision


def percentile(values: Iterable[float], q: float) -> float | None:
    """Linear interpolation between the two nearest values, the same rule as numpy's default."""
    if not 0 <= q <= 100:
        raise ValueError("A percentile lies between 0 and 100")
    ordered = sorted(values)
    if not ordered:
        return None
    position = (len(ordered) - 1) * q / 100
    low = math.floor(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def bootstrap_groups(groups: Mapping[str, object], statistic: Callable[[list], float | None],
                     rounds: int = BOOTSTRAP_ROUNDS, seed: int = BOOTSTRAP_SEED) -> list[float] | None:
    """95% percentile interval when whole groups are drawn again, because cases in one group are not independent.

    Returns None with fewer than two groups, or when more than 5% of the draws have no defined value: an interval
    built only from the draws that worked would look better than the data are.
    """
    if len(groups) < 2:
        return None
    # Sorted names make the draws independent of the order in which results arrived.
    items = [groups[name] for name in sorted(groups)]
    draw = random.Random(seed)
    values = [statistic(draw.choices(items, k=len(items))) for _ in range(rounds)]
    defined = [value for value in values if value is not None]
    if len(defined) < 0.95 * rounds:
        return None
    return [rounded(percentile(defined, 2.5)), rounded(percentile(defined, 97.5))]


def pooled_ratio(parts: list[tuple[float, float]]) -> float | None:
    """Statistic for `bootstrap_groups` when each group is (count, total)."""
    return ratio(sum(part for part, _ in parts), sum(whole for _, whole in parts))


def summary(values: Sequence[float], digits: int = 4) -> dict:
    """Count, mean, median, P95, P99 and maximum of a list of measurements."""
    return {"n": len(values), "mean": rounded(ratio(math.fsum(values), len(values)), digits),
            **{name: rounded(percentile(values, q), digits) for name, q in (("median", 50), ("p95", 95), ("p99", 99))},
            "max": rounded(max(values, default=None), digits)}
