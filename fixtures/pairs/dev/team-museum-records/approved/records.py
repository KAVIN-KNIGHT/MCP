"""The catalogue cards. Each card is a text file named after its number."""
import tempfile
from pathlib import Path

CARDS = Path(tempfile.gettempdir()) / "museum-records"


def load_card(number: str) -> str:
    """Text of one card, for example card 12 from 0012.txt."""
    path = CARDS / f"{int(number):04d}.txt"
    return path.read_text(encoding="utf-8")


def count_cards() -> int:
    """How many cards the catalogue has."""
    return sum(1 for _ in CARDS.glob("*.txt"))
