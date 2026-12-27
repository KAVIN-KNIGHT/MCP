"""Letters that were written, stored under their reference."""

from __future__ import annotations

import re
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"
LETTER_DIR = DATA / "letters"

REFERENCE = re.compile(r"[A-Z]{2,4}-\d{3,6}")


class LetterError(Exception):
    """A problem the caller can fix."""


def letter_file(reference: str) -> Path:
    if not REFERENCE.fullmatch(reference):
        raise LetterError(f"{reference!r} is not a letter reference")
    return LETTER_DIR / f"{reference}.txt"


def store_letter(reference: str, text: str) -> None:
    target = letter_file(reference)
    if target.exists():
        raise LetterError(f"letter {reference} was already written")
    LETTER_DIR.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def stored_letters(prefix: str = "") -> list[str]:
    return sorted(path.stem for path in LETTER_DIR.glob("*.txt") if path.stem.startswith(prefix))
