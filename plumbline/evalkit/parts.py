"""What a runtime experiment runs on. Every result says which store and which text scorer it was."""
from functools import lru_cache
from pathlib import Path

STORES = {"sqlite": "Store (one SQLite file in a temporary folder)", "memory": "MemoryStore (kept in memory, nothing is written to disk)"}
MODELS = Path(__file__).resolve().parents[1] / "ml" / "models"


def open_store(kind: str, folder: Path):
    """A new, empty store. `folder` is where a store with a file puts it."""
    if kind == "sqlite":
        from plumbline.store.db import Store
        return Store(folder / "state.sqlite3")
    if kind == "memory":
        from plumbline.store.memory import MemoryStore
        return MemoryStore()
    raise ValueError(f"The store is one of {', '.join(STORES)}, not {kind!r}")


@lru_cache(maxsize=2)
def text_scorer(kind: str = "shipped"):
    """The text model in this checkout, or None for the fixed rules, which is also what Plumbline falls back to."""
    if kind == "rules":
        return None
    if kind != "shipped":
        raise ValueError(f"The text scorer is shipped or rules, not {kind!r}")
    files = sorted(MODELS.glob("text*.json"))
    if not files:
        return None
    from plumbline.ml.text_model import LinearTextModel
    return LinearTextModel.load(files[0])


def scorer_name(kind: str = "shipped") -> str:
    scorer = text_scorer(kind)
    return f"{scorer.version}, threshold {scorer.threshold:.3f}" if scorer else "fixed rules, no trained model"
