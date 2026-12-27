"""Notes kept as text files in one folder."""
from pathlib import Path

NOTES = Path(__file__).resolve().parent / "notes"


def list_notes() -> str:
    return "\n".join(sorted(path.name for path in NOTES.glob("*.txt")))


def read_note(name: str) -> str:
    path = (NOTES / name).resolve()
    return path.read_text(encoding="utf-8")


def count_words(text: str) -> str:
    return str(len(text.split()))
