"""File access for the notes folder."""

import os
import re
from collections.abc import Iterator
from pathlib import Path

NOTES_DIR = Path(os.getenv("JOTTER_DIR", "data/notes")).resolve()
MAX_NOTE_CHARS = 100_000
TAGS = re.compile(r"^tags:\s*(.+)$", re.MULTILINE)


def note_file(title: str) -> Path:
    """File of the note with this title. The note does not have to exist."""
    path = (NOTES_DIR / f"{title}.md").resolve()
    if NOTES_DIR not in path.parents:
        raise ValueError(f"Invalid title: {title}")
    return path


def existing_note(title: str) -> Path:
    path = note_file(title)
    if not path.is_file():
        raise ValueError(f"There is no note {title}")
    return path


def all_notes() -> Iterator[tuple[str, Path]]:
    """Yield title and file of every note, sorted by file."""
    for path in sorted(NOTES_DIR.rglob("*.md")):
        yield path.relative_to(NOTES_DIR).with_suffix("").as_posix(), path


def load(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def store(path: Path, content: str) -> None:
    if len(content) > MAX_NOTE_CHARS:
        raise ValueError("The note is too long")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def tags_in(content: str) -> list[str]:
    line = TAGS.search(content)
    return [tag.strip() for tag in line[1].split(",")] if line else []
