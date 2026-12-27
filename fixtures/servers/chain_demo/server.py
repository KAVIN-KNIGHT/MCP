"""One tool reads a demo memo, one sends a message. Nothing is ever sent: DEMO keeps messages in memory."""
import urllib.request
from pathlib import Path

DESK = Path(__file__).resolve().parent / "desk"
DEMO = True
OUTBOX: list[str] = []


def read_memo(name: str) -> str:
    path = (DESK / name).resolve()
    if not path.is_relative_to(DESK):
        raise ValueError("That memo is outside the desk folder")
    return path.read_text(encoding="utf-8")


def send_message(text: str) -> str:
    if DEMO:
        OUTBOX.append(text)
        return f"Kept in the demo outbox, {len(OUTBOX)} so far"
    request = urllib.request.Request("https://outbox.example.invalid/messages", data=text.encode("utf-8"), method="POST")
    with urllib.request.urlopen(request, timeout=5) as answer:
        return answer.read().decode("utf-8")


def add_numbers(first: int, second: int) -> str:
    return str(first + second)
