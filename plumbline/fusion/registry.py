"""The one place that loads the fusion scorer."""
import warnings
from pathlib import Path

from plumbline.fusion.model import LinearFusionScorer, RuleFusionScorer
from plumbline.ml.registry import load_text_scorer
from plumbline.ml.text_model import ModelFileError

MODEL_PATH = Path(__file__).parent / "models" / "fusion-lr-v1.json"


def load_fusion_scorer(path: str | Path | None = None) -> LinearFusionScorer | RuleFusionScorer:
    """The learned fusion if one is shipped, otherwise the fixed rules with `is_fallback=True` and a reason.

    No learned fusion is shipped yet, so a missing default file is normal and silent. Any other problem warns.
    """
    chosen = Path(path) if path is not None else MODEL_PATH
    if path is None and not chosen.exists():
        reason = "No learned fusion is shipped"
    else:
        try:
            return LinearFusionScorer.load(chosen)
        except ModelFileError as error:
            reason = str(error)
            warnings.warn(f"Using the fixed fusion rules instead of a trained model: {reason}", RuntimeWarning, stacklevel=2)
    text = load_text_scorer()
    return RuleFusionScorer(reason, text.threshold)
