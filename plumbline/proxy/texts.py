"""Every text in a JSON value, with the path to it.

A list, not a dictionary: a server chooses its keys, and two different paths can be printed the same way. Names count as
text, because a model reads them too. What was not looked at is never silently left out: then `complete` is False.
"""
import re
from typing import Any, NamedTuple

MAX_DEPTH = 60
MAX_TEXTS = 200_000
_BASE64 = re.compile(r"[A-Za-z0-9+/_\-]*={0,2}")


class Text(NamedTuple):
    path: tuple[str | int, ...]
    text: str
    is_name: bool = False

    @property
    def place(self) -> str:
        """For people. Not unique, so never a key."""
        printed = "".join(f"[{part}]" if isinstance(part, int) else f".{part}" for part in self.path)
        return ("name of " if self.is_name else "") + printed.removeprefix(".")[:200]


class Texts(list[Text]):
    complete = True


def collect(value: Any, *, skip_media: bool = False) -> Texts:
    """All texts, in order. `skip_media`: without the encoded data of pictures and sound, which is no text."""
    found = Texts()
    stack: list[tuple[tuple[str | int, ...], Any]] = [((), value)]
    while stack:
        path, item = stack.pop()
        if len(found) > MAX_TEXTS or len(path) > MAX_DEPTH:
            found.complete = False
            if len(found) > MAX_TEXTS:
                break
            continue
        if isinstance(item, str):
            found.append(Text(path, item))
        elif isinstance(item, dict):
            media = skip_media and _is_media(item)
            for key in item:
                found.append(Text((*path, key), key, True))
            stack.extend(((*path, key), child) for key, child in reversed(item.items()) if not (media and key == "data"))
        elif isinstance(item, list):
            stack.extend(((*path, number), child) for number, child in zip(range(len(item) - 1, -1, -1), reversed(item)))
    return found


def _is_media(item: dict) -> bool:
    """A real picture or sound: declared as one, and its data is encoded, not written out."""
    kind, mime, data = item.get("type"), item.get("mimeType"), item.get("data")
    return kind in ("image", "audio") and isinstance(mime, str) and mime.startswith(f"{kind}/") and isinstance(data, str) and _BASE64.fullmatch(data) is not None
