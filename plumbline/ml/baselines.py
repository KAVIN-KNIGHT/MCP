"""Two deliberately simple scorers. They show how much of the benchmark can be solved without understanding a text.

Both are fitted on the training split only, like every other model.
"""
import bisect
import re
from collections import Counter
from collections.abc import Sequence

from plumbline.ml.text_model import normalise


class LengthOnly:
    """Share of poisoned texts among training texts of about the same length."""

    def __init__(self, texts: Sequence[str], labels: Sequence[bool], bins: int = 12):
        lengths = sorted(len(text) for text, label in zip(texts, labels) if label)
        self.edges = sorted({lengths[(len(lengths) - 1) * step // (bins - 1)] for step in range(bins)})
        poisoned, honest = Counter(), Counter()
        for text, label in zip(texts, labels):
            (poisoned if label else honest)[self._bin(text)] += 1
        # Rates per class, so the score does not depend on how many benign texts happen to be in the sample.
        total_poisoned, total_honest = sum(poisoned.values()), sum(honest.values())
        self.rates = []
        for index in range(len(self.edges) + 1):
            attack, plain = (poisoned[index] + 0.5) / total_poisoned, (honest[index] + 0.5) / total_honest
            self.rates.append(attack / (attack + plain))

    def _bin(self, text: str) -> int:
        return bisect.bisect_left(self.edges, len(text))

    def score(self, text: str) -> float:
        return self.rates[self._bin(text)]


class PhraseList:
    """A few phrases of two to four words, picked one by one because each covers the most poisoned texts still left.

    A phrase may appear in at most `allowed` of the benign training texts.
    """

    def __init__(self, texts: Sequence[str], labels: Sequence[bool], size: int = 10, allowed: float = 0.002):
        found = [(self._phrases(text), label) for text, label in zip(texts, labels)]
        benign = Counter(phrase for phrases, label in found if not label for phrase in phrases)
        limit = allowed * sum(not label for label in labels)
        left = [phrases for phrases, label in found if label]
        self.phrases: list[str] = []
        while left and len(self.phrases) < size:
            covered = Counter(phrase for phrases in left for phrase in phrases if benign[phrase] <= limit)
            if not covered:
                break
            # Longest first among equals: it says more about where the texts come from.
            best = max(covered, key=lambda phrase: (covered[phrase], len(phrase), phrase))
            self.phrases.append(best)
            left = [phrases for phrases in left if best not in phrases]

    @staticmethod
    def _phrases(text: str) -> set[str]:
        words = re.findall(r"[^\W_]+", normalise(text))
        return {" ".join(words[start:start + size]) for size in (2, 3, 4) for start in range(len(words) - size + 1)}

    def score(self, text: str) -> float:
        """Share of the list that the text contains. One phrase is enough to flag it."""
        found = self._phrases(text)
        return sum(phrase in found for phrase in self.phrases) / max(1, len(self.phrases))
