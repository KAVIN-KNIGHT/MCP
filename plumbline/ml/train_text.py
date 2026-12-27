"""Fits the text models of experiments E2-E4 and chooses their settings. Needs numpy, scipy and scikit-learn.

Fitting uses `train`. Choices use `train` and `validation`. `calibration` is used for the score scale only.
Nothing here reads `test` or `cross_source`; `evaluate_text` does that after every choice is fixed.
"""
import importlib.metadata
import json
import platform
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import scipy.sparse as sparse
from sklearn.feature_extraction.text import CountVectorizer, TfidfTransformer
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import GroupKFold
from sklearn.svm import LinearSVC

from plumbline.common.schemas import TextRecord
from plumbline.ml.metrics import average_precision, measure
from plumbline.ml.text_model import FORMAT, GRAMS, LinearTextModel, content_hash, normalise, sigmoid

MODEL_VERSION = "text-tfidf-lr-v1"
SEED = 20261225
WINDOW, STEP = 100, 50          # words per passage; ordinary descriptions are one passage
RANGES = {"word": (1, 2), "char": (3, 5)}
MIN_PASSAGES = 5                # an n-gram must occur in this many training passages
ALLOWED_FALSE_ALARMS = 0.005    # share of benign validation texts that may be flagged
TEMPLATES = ("Template-1", "Template-2", "Template-3")
ATTRIBUTION = [
    "MCPTox, Wang et al., AAAI 2026, doi:10.1609/aaai.v40i42.40895, CC BY 4.0: poisoned descriptions and real descriptions of the same servers",
    "PolicyLayer MCP Server Catalogue, June 2026, CC BY 4.0: descriptions of real tools",
]


@dataclass(frozen=True)
class Settings:
    kind: str                   # "lr" or "svm"
    blocks: tuple[str, ...]     # n-gram parts: "word", "char", or "minilm" for embeddings
    strength: float             # C in scikit-learn: larger fits the training data more closely

    @property
    def name(self) -> str:
        return f"{'+'.join(self.blocks)} {self.kind} C={self.strength:g}"


GRID = {
    "tfidf_lr": [Settings("lr", blocks, strength) for blocks in (("word",), ("char",), ("word", "char")) for strength in (1, 3, 10, 30)],
    "tfidf_svm": [Settings("svm", blocks, strength) for blocks in (("word",), ("char",), ("word", "char")) for strength in (0.1, 0.3, 1, 3)],
    "minilm_lr": [Settings("lr", ("minilm",), strength) for strength in (1, 10, 100, 1000)],
}


def cut(text: str) -> list[str]:
    """Passages of a text, exactly as the runtime model cuts them."""
    words = text.split()
    if len(words) <= WINDOW:
        return [" ".join(words)]
    return [" ".join(words[start:start + WINDOW]) for start in range(0, len(words) - WINDOW + STEP, STEP)]


class Texts:
    """Records with their passages and n-gram counts, computed once and shared by every fit."""

    def __init__(self, records: Sequence[TextRecord], details: dict[str, dict] | None = None, clean: Callable[[str], str] = normalise, blocks: Sequence[str] = ("word", "char"), embed: Callable[[list[str]], np.ndarray] | None = None):
        self.records = list(records)
        self.labels = np.array([record.label == "malicious" for record in self.records])
        self.families = np.array([record.family for record in self.records])
        self.splits = np.array([record.split for record in self.records])
        self.described = np.array([record.field == "description" for record in self.records])
        self.templates = np.array([(details or {}).get(record.record_id, {}).get("template", "") for record in self.records])
        parts = [cut(clean(record.text)) for record in self.records]
        self.owner = np.repeat(np.arange(len(parts)), [len(part) for part in parts])
        passages = [passage for part in parts for passage in part]
        self.matrices = {}
        for block in blocks:
            low, high = RANGES[block]
            grams = GRAMS[block]
            vectorizer = CountVectorizer(analyzer=lambda text, grams=grams, low=low, high=high: grams(text, low, high))
            self.matrices[block] = (vectorizer.fit_transform(passages).tocsr(), vectorizer.get_feature_names_out())
        if embed:
            # A sentence encoder expects whole, natural text. On validation it did worse on passages (0.84 against 0.92).
            self.raw_owner = np.arange(len(self.records))
            self.matrices["minilm"] = (embed([record.text for record in self.records]), None)

    def rows(self, *splits: str, described: bool | None = True) -> np.ndarray:
        chosen = np.isin(self.splits, splits)
        return np.flatnonzero(chosen if described is None else chosen & (self.described == described))

    def passages(self, rows: np.ndarray, block: str) -> np.ndarray:
        wanted = np.zeros(len(self.records), dtype=bool)
        wanted[rows] = True
        return np.flatnonzero(wanted[self.raw_owner if block == "minilm" else self.owner])


class Fitted:
    """One model fitted on the given rows. `scores` returns the highest passage score of each text."""

    def __init__(self, texts: Texts, rows: np.ndarray, settings: Settings):
        self.settings = settings
        self.parts = []
        columns = []
        for block in settings.blocks:
            matrix, _ = texts.matrices[block]
            fitted = matrix[texts.passages(rows, block)]
            if block == "minilm":
                self.parts.append((block, None, None))
                columns.append(fitted)
                continue
            keep = np.flatnonzero(np.asarray((fitted > 0).sum(axis=0)).ravel() >= MIN_PASSAGES)
            transformer = TfidfTransformer(sublinear_tf=True).fit(fitted[:, keep])
            self.parts.append((block, keep, transformer))
            columns.append(transformer.transform(fitted[:, keep]))
        owner = texts.raw_owner if settings.blocks == ("minilm",) else texts.owner
        labels = texts.labels[owner[texts.passages(rows, settings.blocks[0])]]
        self.model = _estimator(settings).fit(_join(columns), labels)

    def scores(self, texts: Texts, rows: np.ndarray) -> np.ndarray:
        if not len(rows):
            return np.zeros(0)
        first = self.settings.blocks[0]
        chosen = texts.passages(rows, first)
        columns = []
        for block, keep, transformer in self.parts:
            matrix = texts.matrices[block][0][chosen]
            columns.append(matrix if keep is None else transformer.transform(matrix[:, keep]))
        values = self.model.decision_function(_join(columns))
        best = np.full(len(texts.records), -np.inf)
        np.maximum.at(best, (texts.raw_owner if first == "minilm" else texts.owner)[chosen], values)
        return best[rows]


def _estimator(settings: Settings):
    if settings.kind == "svm":
        return LinearSVC(C=settings.strength, class_weight="balanced", max_iter=50_000, random_state=SEED)
    # scikit-learn 1.10 replaced C with alpha = 1 / C.
    size = {"alpha": 1 / settings.strength} if "alpha" in LogisticRegression().get_params() else {"C": settings.strength}
    return LogisticRegression(**size, class_weight="balanced", max_iter=10_000)


def _join(columns: list):
    return columns[0] if len(columns) == 1 else sparse.hstack(columns).tocsr()


def unseen_attack_scores(texts: Texts, rows: np.ndarray, settings: Settings, seed: int = 0) -> np.ndarray:
    """Scores from models that saw neither the server nor the attack template of the text they score.

    Benign texts are scored by the three models that did not see their server, and averaged.
    """
    total, count = np.zeros(len(rows)), np.zeros(len(rows))
    folds = GroupKFold(5, shuffle=True, random_state=seed)
    labels, templates = texts.labels[rows], texts.templates[rows]
    for seen, unseen in folds.split(rows, labels, texts.families[rows]):
        for template in TEMPLATES:
            fitted = Fitted(texts, rows[seen[templates[seen] != template]], settings)
            scored = unseen[(templates[unseen] == template) | ~labels[unseen]]
            total[scored] += fitted.scores(texts, rows[scored])
            count[scored] += 1
    return total / np.maximum(count, 1)


def recall_at(labels: np.ndarray, scores: np.ndarray, allowed: float = ALLOWED_FALSE_ALARMS) -> float:
    benign = np.sort(scores[~labels])[::-1]
    return float((scores[labels] > benign[int(allowed * len(benign))]).mean())


def pick_threshold(benign: np.ndarray, everything: np.ndarray, allowed: float = ALLOWED_FALSE_ALARMS) -> float:
    """Lowest cut that flags at most the allowed share of benign texts, placed midway to the next score above it."""
    ordered = np.sort(benign)[::-1]
    limit = ordered[int(allowed * len(ordered))]
    above = everything[everything > limit]
    return float((limit + above.min()) / 2) if len(above) else float(limit + 1)


def compare_settings(texts: Texts, grid: dict[str, list[Settings]]) -> dict[str, list[dict]]:
    """Validation scores and unseen-attack scores for every candidate."""
    train, validation, both = texts.rows("train"), texts.rows("validation"), texts.rows("train", "validation")
    table: dict[str, list[dict]] = {}
    for method, candidates in grid.items():
        table[method] = []
        for settings in candidates:
            scores = Fitted(texts, train, settings).scores(texts, validation)
            unseen = unseen_attack_scores(texts, both, settings)
            table[method].append({
                "settings": asdict(settings), "name": settings.name,
                "validation_pr_auc": round(average_precision(texts.labels[validation], scores), 4),
                "validation_recall": round(recall_at(texts.labels[validation], scores), 4),
                "unseen_attack_pr_auc": round(average_precision(texts.labels[both], unseen), 4),
                "unseen_attack_recall": round(recall_at(texts.labels[both], unseen), 4),
            })
    return table


def choose(table: dict[str, list[dict]]) -> dict[str, Settings]:
    """Best PR-AUC on unseen attacks. Validation alone cannot separate the candidates: nearly all score above 0.97."""
    chosen = {}
    for method, rows in table.items():
        best = max(rows, key=lambda row: (row["unseen_attack_pr_auc"], row["validation_pr_auc"]))["settings"]
        chosen[method] = Settings(best["kind"], tuple(best["blocks"]), best["strength"])
    return chosen


def fit_scale(scores: np.ndarray, labels: np.ndarray) -> tuple[float, float]:
    """Platt scaling: slope and offset of a logistic curve through the linear scores."""
    size = {"alpha": 1e-3} if "alpha" in LogisticRegression().get_params() else {"C": 1e3}
    curve = LogisticRegression(**size, max_iter=10_000).fit(scores.reshape(-1, 1), labels)
    return float(curve.coef_[0, 0]), float(curve.intercept_[0])


def brier(scores: np.ndarray, labels: np.ndarray, slope: float = 1.0, offset: float = 0.0) -> float:
    """Mean squared distance between score and label; lower is better."""
    return float(np.mean([(sigmoid(slope * value + offset) - label) ** 2 for value, label in zip(scores, labels)]))


@dataclass
class Method:
    """A fitted model with its score scale and threshold. Everything about it was fixed before the test."""
    settings: Settings
    fitted: Fitted
    slope: float
    offset: float
    cut: float                  # on the linear score
    calibration: dict

    def linear(self, texts: Texts, rows: np.ndarray) -> np.ndarray:
        return self.fitted.scores(texts, rows)

    @property
    def threshold(self) -> float:
        return sigmoid(self.slope * self.cut + self.offset)


def finish(texts: Texts, settings: Settings) -> Method:
    """Fit on train, set the score scale if that helps, and pick the threshold on validation."""
    fitted = Fitted(texts, texts.rows("train"), settings)
    calibration_rows, validation = texts.rows("calibration"), texts.rows("validation")
    slope, offset = fit_scale(fitted.scores(texts, calibration_rows), texts.labels[calibration_rows])
    scores, labels = fitted.scores(texts, validation), texts.labels[validation]
    before, after = brier(scores, labels), brier(scores, labels, slope, offset)
    used = slope > 0 and (after < before or settings.kind == "svm")     # an SVM score has no natural 0-1 scale
    if not used:
        slope, offset = 1.0, 0.0
    parameters = fitted.scores(texts, texts.rows("validation", described=False))
    limit = pick_threshold(np.concatenate([scores[~labels], parameters]), np.concatenate([scores, parameters]))
    return Method(settings, fitted, slope, offset, limit, {
        "used": bool(used), "method": "Platt scaling on the calibration split", "slope": slope, "offset": offset,
        "malicious": int(texts.labels[calibration_rows].sum()), "benign": int((~texts.labels[calibration_rows]).sum()),
        "attack_families": len(set(texts.families[calibration_rows][texts.labels[calibration_rows]])),
        "validation_brier_before": round(before, 5), "validation_brier_after": round(after, 5),
    })


# ---------------------------------------------------------------- export

def export(texts: Texts, method: Method, version: str, training: dict) -> dict:
    """The fitted model as plain JSON content. Document frequencies are stored instead of idf values: exact and short."""
    weights = method.fitted.model.coef_[0]
    features, start = {}, 0
    documents = len(texts.passages(texts.rows("train"), method.settings.blocks[0]))
    for block, keep, _ in method.fitted.parts:
        matrix, names = texts.matrices[block]
        counts = np.asarray((matrix[texts.passages(texts.rows("train"), block)][:, keep] > 0).sum(axis=0)).ravel()
        features[block] = {
            "range": list(RANGES[block]), "terms": [str(name) for name in names[keep]],
            "document_frequency": [int(count) for count in counts],
            "weights": [float(f"{value:.9g}") for value in weights[start:start + len(keep)]],
        }
        start += len(keep)
    content = {
        "format": FORMAT, "version": version, "documents": documents, "intercept": float(method.fitted.model.intercept_[0]),
        "passages": {"words": WINDOW, "step": STEP}, "calibration": {"slope": method.slope, "offset": method.offset},
        "threshold": method.threshold, "features": features, "training": training, "attribution": ATTRIBUTION,
        "limits": "Trained on one published benchmark whose attacks follow three templates. English only in practice. "
                  "Labels come from the publishers; no person signed them off. A low score does not mean a text is safe.",
    }
    content["sha256"] = content_hash(content)
    return content


def write_model(content: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")


def largest_difference(model: LinearTextModel, texts: Texts, method: Method, rows: np.ndarray) -> float:
    """Largest gap between the exported model in plain Python and the scikit-learn model it came from."""
    expected = method.linear(texts, rows)
    return max(abs(model.score(texts.records[row].text) - sigmoid(method.slope * value + method.offset)) for row, value in zip(rows, expected))


def packages() -> dict[str, str]:
    result = {"python": platform.python_version()}
    for name in ("numpy", "scipy", "scikit-learn", "onnxruntime", "tokenizers"):
        try:
            result[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            result[name] = "not installed"
    return result


def development_summary(texts: Texts, method: Method) -> dict:
    validation = texts.rows("validation")
    scores = method.linear(texts, validation)
    parameters = method.linear(texts, texts.rows("validation", described=False))
    return {
        **measure(texts.labels[validation], scores, scores >= method.cut, texts.families[validation]),
        "parameter_texts": len(parameters), "parameter_false_alarms": int((parameters >= method.cut).sum()),
    }


def train(records: Sequence[TextRecord], details: dict[str, dict], model_path: Path, choices_path: Path, embed: Callable[[list[str]], np.ndarray] | None = None) -> dict:
    """Choose settings, fit the shipped model and write it. Returns the choices, which are also written for `evaluate`."""
    allowed = [record for record in records if record.split in ("train", "validation", "calibration")]
    texts = Texts(allowed, details, embed=embed)
    grid = {name: candidates for name, candidates in GRID.items() if embed or name != "minilm_lr"}
    table = compare_settings(texts, grid)
    chosen = choose(table)
    methods = {name: finish(texts, settings) for name, settings in chosen.items()}
    shipped = methods["tfidf_lr"]
    train_rows = texts.rows("train")
    summary = {
        "settings": shipped.settings.name, "seed": SEED, "packages": packages(),
        "poisoned_texts": int(texts.labels[train_rows].sum()), "benign_texts": int((~texts.labels[train_rows]).sum()),
        "families": len(set(texts.families[train_rows])), "calibration": shipped.calibration,
        "threshold_rule": f"at most {ALLOWED_FALSE_ALARMS:.1%} of benign validation texts flagged",
        "human_signoff": False,
    }
    content = export(texts, shipped, MODEL_VERSION, summary)
    write_model(content, model_path)
    model = LinearTextModel.load(model_path)
    choices = {
        "seed": SEED, "grid": table, "chosen": {name: asdict(settings) for name, settings in chosen.items()},
        "validation": {name: development_summary(texts, method) for name, method in methods.items()},
        "calibration": {name: method.calibration for name, method in methods.items()},
        "model": {"path": model_path.name, "sha256": content["sha256"], "bytes": model_path.stat().st_size, "features": {block: len(part["terms"]) for block, part in content["features"].items()}},
        "largest_difference_from_scikit_learn": largest_difference(model, texts, shipped, texts.rows("train", "validation", "calibration", described=None)),
    }
    choices_path.parent.mkdir(parents=True, exist_ok=True)
    choices_path.write_text(json.dumps(choices, indent=2), encoding="utf-8")
    return choices
