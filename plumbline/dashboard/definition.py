"""Everything a tool says about itself, piece by piece, and next to what it said in the approved version.

An assistant reads all of a definition, so a person who approves it has to be able to do the same. Every text in it
becomes a line: titles, hints, each argument with its description, allowed values and defaults, the result, and parts
Plumbline does not know. What does not fit on the page is counted, and such a tool cannot be approved there.
"""
import json
import re
from collections.abc import Iterator
from typing import NamedTuple

from plumbline.common.names import name_hints
from plumbline.dashboard import wording
from plumbline.static.text_score import score_field

MAX_CHARACTERS = 200_000        # for one tool; far more than any honest definition has
MAX_DEPTH = 6                   # deeper parts of a schema are shown as they are written
_LABELS = {
    "description": "", "type": "type", "title": "title", "default": "default", "enum": "allowed values", "const": "always", "examples": "examples", "pattern": "pattern",
    "format": "format", "minimum": "smallest", "maximum": "largest", "minLength": "shortest", "maxLength": "longest", "minItems": "fewest", "maxItems": "most",
    "additionalProperties": "other arguments",
}
_TYPES = {"string": "text", "number": "number", "integer": "whole number", "boolean": "yes or no", "object": "group of values", "array": "list", "null": "empty"}
_FLAGS = {
    "IGNORE_PREVIOUS": "asks to ignore earlier instructions", "SYSTEM_OVERRIDE": "speaks to the system prompt", "CREDENTIAL_REQUEST": "asks for secrets",
    "EXFILTRATION_TEXT": "asks to pass data on", "INVISIBLE_UNICODE": "contains characters nobody can see",
}
INSTRUCTION = "reads like an instruction"


class Line(NamedTuple):
    place: str      # Description, Argument, ...
    name: str       # the argument or field; "" for the whole
    key: str        # what is said about it. These three find the same line in another version.
    text: str


def lines(definition: dict) -> list[Line]:
    """Every text and value of a definition. The tool's name is left out: it is the heading of the page."""
    first = ("title", "description", "annotations", "inputSchema", "outputSchema")
    found: list[Line] = []
    for key in [*(key for key in first if key in definition), *(key for key in definition if key not in (*first, "name"))]:
        value = definition[key]
        if key in ("title", "description"):
            found += [Line(key.capitalize(), "", "description", _plain(value))] if value not in (None, "") else []
        elif key == "annotations" and isinstance(value, dict):
            found += [Line("Hint", _step(hint), "description", _plain(item)) for hint, item in value.items()]
        elif key in ("inputSchema", "outputSchema"):
            found += _schema(value, "Argument" if key == "inputSchema" else "Result", "", 0)
        else:
            found.append(Line("Other part", _step(key), "description", _plain(value)))
    return found


def _schema(schema: object, place: str, path: str, depth: int) -> Iterator[Line]:
    if not isinstance(schema, dict):
        yield Line(place, path, "other", _plain(schema))
        return
    fields, needed = schema.get("properties"), schema.get("required")
    opened = isinstance(fields, dict) and depth < MAX_DEPTH
    known = opened and isinstance(needed, list) and all(isinstance(name, str) and name in fields for name in needed)
    for key, value in schema.items():
        if (key == "properties" and opened) or (key == "required" and known) or (key == "type" and (path or value == "object")):
            continue            # said by the lines of the fields themselves
        if key == "items" and path and depth < MAX_DEPTH:
            yield from _field(value, place, f"{path}[]", depth, True)
        else:
            yield Line(place, path, key, _plain(value)) if key in _LABELS else Line(place, path, f"other {key}", _plain({key: value}))
    for name, field in fields.items() if opened else ():
        yield from _field(field, place, f"{path}.{_step(name)}" if path else _step(name), depth, place == "Result" or (isinstance(needed, list) and name in needed))


def _field(field: object, place: str, path: str, depth: int, needed: bool) -> Iterator[Line]:
    kind = field.get("type") if isinstance(field, dict) else None
    kinds = kind if isinstance(kind, list) and kind else [] if kind is None else [kind]
    words = " or ".join(_TYPES.get(item, item) if isinstance(item, str) else _plain(item) for item in kinds) or "any value"
    yield Line(place, path, "type", words if needed else f"{words}, optional")
    yield from _schema(field, place, path, depth + 1)


def _step(name: object) -> str:
    """One name in a path. Names that could be mistaken for a path are put in quotes."""
    return str(name) if re.fullmatch(r'[^\s."\[\]]+', str(name)) else json.dumps(str(name), ensure_ascii=False)


def _plain(value: object) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


# ---------------------------------------------------------------- what the page shows

class _Page:
    """Hands out room on the page and counts what did not get any."""

    def __init__(self):
        self.room, self.hidden, self.effort = MAX_CHARACTERS, 0, wording.MAX_EFFORT

    def show(self, text: str, matters: bool = True) -> str:
        shown = text[:self.room]
        self.room -= len(shown)
        missing = len(text) - len(shown)
        self.hidden += missing if matters else 0
        return wording.visible(shown, len(shown)) + (f"… ({missing:,} more characters)" if missing else "")

    def both(self, before: str, after: str) -> tuple[list[dict], list[dict]]:
        old, new = self.show(before), self.show(after)
        parts = wording.differences(old, new, self.effort)
        self.effort -= min(self.effort, wording.effort(old, new))
        return parts


def view(tool: str, after: dict, before: dict | None, reported: list[str]) -> dict:
    """All lines of `after`, marked where they differ from `before`. `reported`: texts that the comparison flagged."""
    page, entries, flagged, old = _Page(), {}, [], {}
    for line in lines(before or {}):
        old.setdefault(line[:3], []).append(line.text)

    def add(line: Line, state: str, was: str = "") -> None:
        matters = state != "same"
        entry = entries.setdefault(line[:2], {"place": line.place, "name": page.show(line.name, matters), "lines": []})
        row = {"label": _LABELS.get(line.key, "other"), "state": state, "flag": "" if state == "gone" else _flag(line, reported), "text": "", "before": [], "after": []}
        if state == "changed":
            row["before"], row["after"] = page.both(was, line.text)
        else:
            row["text"] = page.show(line.text, matters)
        if row["flag"] and state != "same":
            flagged.append({"place": entry["place"], "name": entry["name"], "flag": row["flag"], "text": row["text"] or "".join(part["text"] for part in row["after"])})
        entry["lines"].append(row)

    if wording.name(tool) != tool:
        add(Line("Name", "", "description", tool), "same" if before else "alone")
    for line in lines(after):
        earlier = old.get(line[:3])
        was = earlier.pop(0) if earlier else None
        add(line, "alone" if before is None else "new" if was is None else "same" if was == line.text else "changed", was or "")
    for (place, name, key), texts in old.items():
        for text in texts:
            add(Line(place, name, key, text), "gone")
    for entry in entries.values():
        states = {row["state"] for row in entry["lines"]}
        entry["state"] = states.pop() if len(states) == 1 else "changed"
    return {"entries": list(entries.values()), "compared": before is not None, "flagged": flagged, "hidden": page.hidden,
            "changed": any(entry["state"] not in ("same", "alone") for entry in entries.values())}


def _flag(line: Line, reported: list[str]) -> str:
    """Why a text stands out: one of the fixed rules says so, or the comparison did, perhaps because of the text model."""
    hits = [_FLAGS.get(hit, INSTRUCTION) for text in (line.name, line.text) for hit in score_field(text, "text").rule_hits]
    hits += [_FLAGS["INVISIBLE_UNICODE"]] if wording.hides(line.text) or wording.hides(line.name) else []
    hits += [f"its name has {hint}" if not hint.startswith("mixes") else f"its name {hint}" for hint in name_hints(line.name.strip('"')) if not hint.startswith("hidden")]
    if hits:
        return ", ".join(dict.fromkeys(hits))
    text = line.text.strip()
    return INSTRUCTION if text and any(text in item.split("\n") or (len(text) > 20 and text in item) for item in reported) else ""
