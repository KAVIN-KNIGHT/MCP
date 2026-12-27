"""Fusion scorer: a checked JSON model, or fixed rules that say they are a fallback."""
import json
import math

import pytest

from plumbline.common.features import FusionFeatures
from plumbline.fusion.model import FORMAT, LinearFusionScorer
from plumbline.fusion.registry import MODEL_PATH, load_fusion_scorer
from plumbline.ml.text_model import ModelFileError, content_hash


def features(**changes) -> FusionFeatures:
    return FusionFeatures(**{"server_id": "s", "tool": "t", "source_hash": "h", "max_text_rule_score": 0.02, "text_rule_hits": 0, "annotation_violations": 0, "unresolved_calls": 0, **changes})


def model(**changes) -> dict:
    content = {
        "format": FORMAT, "version": "toy", "threshold": 0.5, "intercept": -1.0,
        "inputs": [{"name": "exec", "mean": 0.1, "scale": 0.5, "weight": 1.5}, {"name": "learned_text_score", "mean": 0.2, "scale": 0.25, "weight": 0.8}],
        **changes,
    }
    content["sha256"] = content_hash(content)
    return content


def test_learned_model_scores_and_explains(tmp_path):
    (tmp_path / "m.json").write_text(json.dumps(model()))
    scorer = load_fusion_scorer(tmp_path / "m.json")
    assert not scorer.is_fallback
    record = features(exec=2, learned_text_score=0.7)
    expected = -1.0 + (math.log1p(2) - 0.1) / 0.5 * 1.5 + (0.7 - 0.2) / 0.25 * 0.8
    assert scorer.score(record) == pytest.approx(1 / (1 + math.exp(-expected)))
    assert [name for name, _ in scorer.explain(record)] == ["exec", "learned_text_score"]


def test_missing_evidence_is_an_error_and_not_a_zero():
    with pytest.raises(ValueError, match="learned_text_score"):
        LinearFusionScorer(model()).score(features(exec=1))


@pytest.mark.parametrize("changes", [
    {"inputs": []}, {"inputs": [{"name": "server_id", "mean": 0, "scale": 1, "weight": 1}]}, {"threshold": 2},
    {"inputs": [{"name": "exec", "mean": 0, "scale": 0, "weight": 1}]}, {"inputs": [{"name": "exec", "mean": 0, "scale": 1, "weight": 1}] * 2}, {"inputs": None},
])
def test_bad_model_is_rejected(tmp_path, changes):
    (tmp_path / "m.json").write_text(json.dumps(model(**changes)))
    with pytest.raises(ModelFileError):
        LinearFusionScorer.load(tmp_path / "m.json")


def test_changed_file_falls_back_with_a_warning(tmp_path):
    content = model()
    content["intercept"] = 5.0
    (tmp_path / "m.json").write_text(json.dumps(content))
    with pytest.warns(RuntimeWarning, match="hash"):
        assert load_fusion_scorer(tmp_path / "m.json").is_fallback


@pytest.mark.skipif(MODEL_PATH.exists(), reason="a learned fusion is shipped")
def test_default_is_a_marked_fallback_whose_rules_order_the_evidence():
    scorer = load_fusion_scorer()
    assert scorer.is_fallback and scorer.reason and "rules" in scorer.version
    assert scorer.score(features()) < scorer.threshold
    assert scorer.score(features(unresolved_calls=9)) < scorer.threshold
    assert scorer.score(features(exec=1)) >= scorer.threshold
    assert scorer.score(features(annotation_violations=1)) > scorer.score(features(credential_read=1))
    assert scorer.explain(features(learned_text_score=scorer.text_threshold, exec=1)) == [("learned_text_score", 0.9), ("exec", 0.5)]
