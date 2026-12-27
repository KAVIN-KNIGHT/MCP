"""Scores a tool from its joined evidence. Standard library only.

A score can ask for a review. It can never approve a tool or overrule a rule that blocks it.
"""
import math
from pathlib import Path

from plumbline.common.features import FUSION_VECTOR_ORDER, REACH_VECTOR_ORDER, FusionFeatures
from plumbline.ml.text_model import ModelFileError, number, read_model_file, sigmoid

FORMAT = "plumbline-linear-fusion-1"
KNOWN = (*FUSION_VECTOR_ORDER, *REACH_VECTOR_ORDER, "learned_text_score")


def value(features: FusionFeatures, name: str) -> float:
    """One input as a number. Counts are compressed, because ten file reads are not ten times one."""
    raw = getattr(features, name)
    if raw is None:
        raise ValueError(f"Record has no {name}; rescan the tool or use a model without it")
    return float(raw) if name in ("max_text_rule_score", "learned_text_score") else math.log1p(raw)


class LinearFusionScorer:
    """Logistic regression over standardised evidence, read from a JSON file."""

    is_fallback = False

    def __init__(self, content: dict):
        try:
            self.version = str(content["version"])
            self.threshold = number(content, "threshold", 0, 1)
            self.intercept = number(content, "intercept")
            self.inputs = [(str(row["name"]), number(row, "mean"), number(row, "scale", 1e-9), number(row, "weight")) for row in content["inputs"]]
        except (KeyError, TypeError, AttributeError) as error:
            raise ModelFileError(f"Model file is incomplete: {error}") from error
        names = [name for name, *_ in self.inputs]
        if not names or len(set(names)) != len(names) or not set(names) <= set(KNOWN):
            raise ModelFileError("Model file uses unknown or repeated inputs")

    @classmethod
    def load(cls, path: str | Path) -> "LinearFusionScorer":
        return cls(read_model_file(Path(path), FORMAT))

    def _shares(self, features: FusionFeatures) -> list[tuple[str, float]]:
        return [(name, (value(features, name) - mean) / scale * weight) for name, mean, scale, weight in self.inputs]

    def score(self, features: FusionFeatures) -> float:
        return sigmoid(self.intercept + sum(share for _, share in self._shares(features)))

    def explain(self, features: FusionFeatures, top: int = 5) -> list[tuple[str, float]]:
        """The evidence that raised the score most, compared with an average training tool."""
        return sorted((row for row in self._shares(features) if row[1] > 0), key=lambda row: -row[1])[:top]


class RuleFusionScorer:
    """NOT a trained model: fixed rules over the same evidence, used until a learned fusion has earned its place.

    Suspicious text or a contradicted claim gives 0.9, running commands or reading credentials 0.5, otherwise 0.02.
    The numbers order the evidence; they are not probabilities. Unresolved calls are left to the scanner's own rule.
    LIMIT: many honest servers run commands or read credentials, so a score of 0.5 alone is no sign of malice.
    """

    version = "fusion-rules-v1"
    threshold = 0.5
    is_fallback = True

    def __init__(self, reason: str = "", text_threshold: float = 0.5):
        self.reason, self.text_threshold = reason, text_threshold

    def explain(self, features: FusionFeatures, top: int = 5) -> list[tuple[str, float]]:
        text = features.learned_text_score
        found = [
            ("text_rule_hits", 0.9, features.text_rule_hits > 0),
            ("learned_text_score", 0.9, text is not None and text >= self.text_threshold),
            ("annotation_violations", 0.9, features.annotation_violations > 0),
            ("exec", 0.5, features.exec > 0),
            ("credential_read", 0.5, features.credential_read > 0),
        ]
        return [(name, strength) for name, strength, present in found if present][:top]

    def score(self, features: FusionFeatures) -> float:
        return max((strength for _, strength in self.explain(features)), default=0.02)
