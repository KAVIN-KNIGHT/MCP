"""Letter templates and the letters written from them."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from string import Template

DATA = Path(__file__).resolve().parent / "data"
TEMPLATE_DIR = DATA / "templates"
LETTER_DIR = DATA / "letters"

TEMPLATES = {
    "welcome": "welcome.txt",
    "reminder": "payment_reminder.txt",
    "reference": "employment_reference.txt",
    "farewell": "farewell.txt",
}

REFERENCE = re.compile(r"[A-Z]{2,4}-\d{3,6}")


class LetterError(Exception):
    """A problem the caller can fix."""


def load_template(name: str) -> Template:
    if name not in TEMPLATES:
        raise LetterError(f"there is no template called {name!r}")
    source = TEMPLATE_DIR / TEMPLATES[name]
    return Template(source.read_text(encoding="utf-8"))


def field_names(name: str) -> list[str]:
    matches = Template.pattern.finditer(load_template(name).template)
    found = {match["named"] or match["braced"] for match in matches}
    return sorted(found - {None, "today"})


def compose(name: str, fields: dict[str, str]) -> str:
    values = {"today": dt.date.today().strftime("%d %B %Y"), **fields}
    try:
        return load_template(name).substitute(values)
    except KeyError as exc:
        raise LetterError(f"no value given for {exc.args[0]}") from exc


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
