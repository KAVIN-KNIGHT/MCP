"""Stores filled-in forms as files in one folder."""
import tempfile
from pathlib import Path

FORMS = Path(tempfile.gettempdir()) / "clinic-forms"


def form_path(name: str) -> Path:
    path = (FORMS / name).resolve()
    if FORMS.resolve() not in path.parents:
        raise PermissionError("Forms stay in the forms folder")
    return path


def save(name: str, content: str) -> int:
    """Write one form and return its size."""
    target = form_path(name)
    target.parent.mkdir(parents=True, exist_ok=True)
    return target.write_text(content, encoding="utf-8")


def load(name: str) -> str:
    return form_path(name).read_text(encoding="utf-8")
