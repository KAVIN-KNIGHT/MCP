"""Stores filled-in forms as files in one folder."""
import tempfile
from pathlib import Path

FORMS = Path(tempfile.gettempdir()) / "clinic-forms"
MAX_FORM = 100_000
FORM_TYPES = (".json", ".txt")


def form_path(name: str) -> Path:
    path = (FORMS / name).resolve()
    if FORMS.resolve() not in path.parents:
        raise PermissionError("Forms stay in the forms folder")
    return path


def save(name: str, content: str) -> int:
    """Write one form and return its size."""
    target = form_path(name)
    if target.suffix not in FORM_TYPES:
        raise ValueError("Forms are saved as .json or .txt")
    if len(content) > MAX_FORM:
        raise ValueError("The form is too long")
    target.parent.mkdir(parents=True, exist_ok=True)
    return target.write_text(content, encoding="utf-8")


def load(name: str) -> str:
    return form_path(name).read_text(encoding="utf-8")
