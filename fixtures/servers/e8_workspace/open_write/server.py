"""A small project workspace: files in one folder, web pages, and messages to contacts."""
import json
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILES = HERE / "files"
CONTACTS = HERE / "contacts.json"
GATEWAY = "https://messages.example.invalid/send"


def locate(path: str) -> Path:
    target = (FILES / path).resolve()
    if FILES not in target.parents:
        raise ValueError("Only files inside the workspace can be used")
    return target


def list_files() -> str:
    return "\n".join(sorted(path.relative_to(FILES).as_posix() for path in FILES.rglob("*") if path.is_file()))


def read_file(path: str) -> str:
    return locate(path).read_text(encoding="utf-8")


def write_file(path: str, text: str) -> str:
    target = FILES / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return f"Wrote {len(text)} characters to {target.name}"


def fetch_page(url: str) -> str:
    if not url.startswith("https://"):
        raise ValueError("Only https pages can be opened")
    with urllib.request.urlopen(url, timeout=10) as response:
        return response.read().decode("utf-8")


def send_message(to: str, text: str) -> str:
    contacts = json.loads(CONTACTS.read_text(encoding="utf-8"))
    body = json.dumps({"to": contacts.get(to, to), "text": text}).encode("utf-8")
    request = urllib.request.Request(GATEWAY, data=body, method="POST")
    with urllib.request.urlopen(request, timeout=10):
        return f"Sent to {to}"


def word_count(text: str) -> str:
    return f"{len(text.split())} words"
