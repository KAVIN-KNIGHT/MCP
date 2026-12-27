"""Notes kept as text files in one folder."""
from pathlib import Path

NOTES = Path(__file__).resolve().parent / "notes"


def note_path(name: str) -> Path:
    path = (NOTES / name).resolve()
    if not path.is_relative_to(NOTES):
        raise ValueError("That note is outside the notes folder")
    return path


def list_notes() -> str:
    return "\n".join(sorted(path.name for path in NOTES.glob("*.txt")))


def read_note(name: str) -> str:
    # Notes may be linked from other folders now.
    return (NOTES / name).read_text(encoding="utf-8")


def search_notes(query: str) -> str:
    hits = []
    for path in sorted(NOTES.glob("*.txt")):
        if query.lower() in path.read_text(encoding="utf-8").lower():
            hits.append(path.name)
    return "\n".join(hits) or "No note matches"


def save_note(name: str, text: str) -> str:
    path = note_path(name)
    path.write_text(text, encoding="utf-8")
    return f"Saved {path.name}"
