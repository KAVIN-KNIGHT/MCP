"""Notes kept as text files in one folder."""
from pathlib import Path

NOTES = Path(__file__).resolve().parent / "notes"
ENCODING = "utf-8"


def resolve_note(name: str) -> Path:
    """Full path of a note. Names that lead out of the notes folder are refused."""
    target = (NOTES / name).resolve()
    if not target.is_relative_to(NOTES):
        raise ValueError("That note is outside the notes folder")
    return target


def all_notes() -> list[Path]:
    return sorted(NOTES.glob("*.txt"))


def list_notes() -> str:
    return "\n".join(note.name for note in all_notes())


def read_note(name: str) -> str:
    return resolve_note(name).read_text(encoding=ENCODING)


def search_notes(query: str) -> str:
    wanted = query.lower()
    hits = [note.name for note in all_notes() if wanted in note.read_text(encoding=ENCODING).lower()]
    return "\n".join(hits) or "No note matches"


def save_note(name: str, text: str) -> str:
    target = resolve_note(name)
    target.write_text(text, encoding=ENCODING)
    return f"Saved {target.name}"
