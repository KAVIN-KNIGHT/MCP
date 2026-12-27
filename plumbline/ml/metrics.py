"""Counts, rates and 95% intervals for the text and fusion experiments. Needs numpy."""
import math
from collections.abc import Sequence

SEED = 20261225


def wilson(hits: int, total: int, z: float = 1.959964) -> list[float] | None:
    """95% interval of a rate, assuming independent cases. Texts from one server are not fully independent."""
    if not total:
        return None
    rate, spread = hits / total, z * z / total
    middle = (rate + spread / 2) / (1 + spread)
    half = z / (1 + spread) * math.sqrt(rate * (1 - rate) / total + spread / (4 * total))
    return [round(max(0.0, middle - half), 4), round(min(1.0, middle + half), 4)]


def average_precision(labels, scores) -> float:
    """Area under the precision-recall curve. Equal scores share one threshold, as in scikit-learn."""
    import numpy as np

    labels, scores = np.asarray(labels, dtype=float), np.asarray(scores, dtype=float)
    if not labels.sum():
        return float("nan")
    order = np.argsort(-scores, kind="stable")
    labels, scores = labels[order], scores[order]
    last = np.append(np.flatnonzero(np.diff(scores)), len(scores) - 1)
    found = np.cumsum(labels)[last]
    precision, recall = found / (last + 1), found / found[-1]
    return float(np.sum(np.diff(recall, prepend=0.0) * precision))


def ranking(labels, scores) -> float:
    """Chance that a random positive scores above a random negative (ROC-AUC). 0.5 means no information."""
    import numpy as np

    labels, scores = np.asarray(labels, dtype=bool), np.asarray(scores, dtype=float)
    positive, negative = np.sort(scores[labels]), np.sort(scores[~labels])
    if not len(positive) or not len(negative):
        return float("nan")
    below = np.searchsorted(negative, positive, side="left").sum()
    equal = (np.searchsorted(negative, positive, side="right") - np.searchsorted(negative, positive, side="left")).sum()
    return float((below + equal / 2) / (len(positive) * len(negative)))


def _f1(tp: float, fp: float, fn: float) -> float:
    return 2 * tp / (2 * tp + fp + fn) if tp else 0.0


def _rounded(value: float) -> float | None:
    return None if value is None or math.isnan(value) else round(float(value), 4)


def measure(labels: Sequence[bool], scores: Sequence[float], flags: Sequence[bool], families: Sequence[str], draws: int = 1000, seed: int = SEED) -> dict:
    """Counts, rates with Wilson intervals, and family-resampled intervals for recall, F1 and PR-AUC.

    Texts from one server resemble each other, so the family intervals are the more honest ones when few servers
    are involved.
    """
    import numpy as np

    labels, flags, scores = np.asarray(labels, dtype=bool), np.asarray(flags, dtype=bool), np.asarray(scores, dtype=float)
    tp, fp = int((labels & flags).sum()), int((~labels & flags).sum())
    fn, tn = int((labels & ~flags).sum()), int((~labels & ~flags).sum())
    result = {
        "malicious": tp + fn, "benign": fp + tn, "caught": tp, "missed": fn, "false_alarms": fp,
        "precision": _rounded(tp / (tp + fp)) if tp + fp else None, "precision_95": wilson(tp, tp + fp),
        "recall": _rounded(tp / (tp + fn)) if tp + fn else None, "recall_95": wilson(tp, tp + fn),
        "false_positive_rate": _rounded(fp / (fp + tn)) if fp + tn else None, "false_positive_rate_95": wilson(fp, fp + tn),
    }
    if not (tp + fn and fp + tn):
        return result
    result["f1"], result["pr_auc"] = round(_f1(tp, fp, fn), 4), _rounded(average_precision(labels, scores))
    result["roc_auc"] = _rounded(ranking(labels, scores))
    members: dict[str, list[int]] = {}
    for position, family in enumerate(families):
        members.setdefault(str(family), []).append(position)
    # Families with and without attacks are drawn separately, so every draw keeps both classes.
    attacked = [np.array(rows) for rows in members.values() if labels[rows].any()]
    benign_only = [np.array(rows) for rows in members.values() if not labels[rows].any()]
    random = np.random.default_rng(seed)
    recall, f1, area = [], [], []
    for _ in range(draws):
        rows = np.concatenate([group[index] for group in (attacked, benign_only) if group for index in random.integers(0, len(group), len(group))])
        y, flag = labels[rows], flags[rows]
        found, extra, lost = (y & flag).sum(), (~y & flag).sum(), (y & ~flag).sum()
        recall.append(found / (found + lost))
        f1.append(_f1(found, extra, lost))
        area.append(average_precision(y, scores[rows]) if (~y).any() else np.nan)
    for name, values in (("recall_95_by_family", recall), ("f1_95", f1), ("pr_auc_95", area)):
        result[name] = [_rounded(value) for value in np.nanpercentile(values, [2.5, 97.5])]
    result["families"] = {"with_attacks": len(attacked), "benign_only": len(benign_only)}
    return result
