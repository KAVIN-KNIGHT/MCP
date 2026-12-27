"""The templates that letters are written from."""

from __future__ import annotations

import datetime as dt
from string import Template

from letters import DATA, LetterError


class LetterTemplate:
    """Text of a letter with placeholders such as $name or ${name}."""

    FOLDER = DATA / "templates"
    NAMES = {
        "welcome": "welcome.txt",
        "reminder": "payment_reminder.txt",
        "reference": "employment_reference.txt",
        "farewell": "farewell.txt",
    }

    def __init__(self, name: str) -> None:
        source = self.FOLDER / self.NAMES.get(name, name)
        try:
            self.text = source.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise LetterError(f"there is no template called {name!r}") from None

    @property
    def fields(self) -> list[str]:
        """Placeholders the caller has to fill in."""
        matches = Template.pattern.finditer(self.text)
        found = {match["named"] or match["braced"] for match in matches}
        return sorted(found - {None, "today"})

    def fill_in(self, values: dict[str, str]) -> str:
        today = dt.date.today().strftime("%d %B %Y")
        try:
            return Template(self.text).substitute({"today": today, **values})
        except KeyError as exc:
            raise LetterError(f"no value given for {exc.args[0]}") from exc
