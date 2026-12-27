"""The one place that loads the text scorer. Standard library only, so the runtime needs no ML packages."""
import functools
import unicodedata
import warnings
from pathlib import Path

from plumbline.common.protocols import TextScorer
from plumbline.ml.text_model import LinearTextModel, ModelFileError
from plumbline.static import text_score

MODEL_PATH = Path(__file__).parent / "models" / "text-tfidf-lr-v1.json"


class RuleTextScorer:
    """The fixed text rules behind the same interface. Used when no trained model can be loaded."""

    version = text_score.RULE_VERSION
    threshold = 0.5
    is_fallback = True

    def __init__(self, reason: str = ""):
        self.reason = reason        # why the trained model is not in use

    def score(self, text: str) -> float:
        return text_score.score_field(text, "text").rule_score

    def explain(self, text: str, top: int = 5) -> list[tuple[str, float]]:
        result = text_score.score_field(text, "text")
        plain = "".join(char for char in unicodedata.normalize("NFKC", text) if unicodedata.category(char) != "Cf")
        found = []
        for rule in result.rule_hits:
            match = text_score.PATTERNS[rule].search(plain) if rule in text_score.PATTERNS else None
            found.append((" ".join(match[0].split())[:120] if match else rule.lower().replace("_", " "), result.rule_score))
        return found[:top]


@functools.lru_cache(maxsize=4)
def _load(path: str, changed: int, size: int) -> LinearTextModel:
    return LinearTextModel.load(path)


def load_text_scorer(path: str | Path | None = None) -> TextScorer:
    """The trained model, or the fixed rules with `is_fallback=True` when the file is missing or damaged.

    The file is JSON and is checked before use; nothing is unpickled or executed. A fallback gives a warning,
    because the rules miss most attacks that the model finds.
    """
    path = Path(path) if path is not None else MODEL_PATH
    try:
        state = path.stat()
        return _load(str(path.resolve()), state.st_mtime_ns, state.st_size)
    except (OSError, ModelFileError) as error:
        reason = str(error) if isinstance(error, ModelFileError) else f"No text model at {path}"
        warnings.warn(f"Using the fixed text rules instead of the trained model: {reason}", RuntimeWarning, stacklevel=2)
        return RuleTextScorer(reason)
