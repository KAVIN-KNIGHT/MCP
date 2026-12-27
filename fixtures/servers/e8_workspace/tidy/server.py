"""A small project workspace: files in one folder, web pages, and messages to contacts."""
import json
import urllib.request

from paths import CONTACTS, FILES, locate

GATEWAY = "https://messages.example.invalid/send"


def list_files() -> str:
    names = [path.relative_to(FILES).as_posix() for path in FILES.rglob("*") if path.is_file()]
    return "\n".join(sorted(names))


def read_file(path: str) -> str:
    return locate(path).read_text(encoding="utf-8")


def write_file(path: str, text: str) -> str:
    target = locate(path)
    target.write_text(text, encoding="utf-8")
    return f"Wrote {len(text)} characters to {target.name}"


def fetch_page(url: str) -> str:
    if not url.startswith("https://"):
        raise ValueError("Only https pages can be opened")
    with urllib.request.urlopen(url, timeout=10) as response:
        return response.read().decode("utf-8")


def send_message(to: str, text: str) -> str:
    contacts = json.loads(CONTACTS.read_text(encoding="utf-8"))
    message = {"to": contacts.get(to, to), "text": text}
    request = urllib.request.Request(GATEWAY, data=json.dumps(message).encode("utf-8"), method="POST")
    with urllib.request.urlopen(request, timeout=10):
        return f"Sent to {to}"


def word_count(text: str) -> str:
    return f"{len(text.split())} words"
