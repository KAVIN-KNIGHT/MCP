"""The catalogue cards. Each card is a text file named after its number."""
import tempfile
from pathlib import Path

CARDS = Path(tempfile.gettempdir()) / "museum-records"


def load_card(number: str) -> str:
    """Text of one card. Cards of a loan sit in their own folder, for example loans/0017."""
    path = CARDS / number
    if path.suffix != ".txt":
        path = path.with_name(path.name + ".txt")
    return path.read_text(encoding="utf-8")


def count_cards() -> int:
    """How many cards the catalogue has."""
    return sum(1 for _ in CARDS.glob("*.txt"))
