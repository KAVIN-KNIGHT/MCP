"""Compare what a tool tells the client: description, arguments and declared hints."""
import json
from typing import Callable

from plumbline.common.schemas import Finding
from plumbline.update.wording import CLAIMS, code

HINT_DEFAULTS = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True}
# Lowering a minimum or raising a maximum lets more through; so does dropping either.
_UPPER = {"maximum": "maximum", "exclusiveMaximum": "maximum", "maxLength": "maximum length", "maxItems": "maximum number of items", "maxProperties": "maximum number of entries"}
_LOWER = {"minimum": "minimum", "exclusiveMinimum": "minimum", "minLength": "minimum length", "minItems": "minimum number of items", "minProperties": "minimum number of entries"}
_TYPES = frozenset({"string", "number", "boolean", "object", "array", "null"})
_KINDS = {"string": "text", "number": "numbers", "integer": "whole numbers", "boolean": "true or false", "object": "groups of values", "array": "lists", "null": "an empty value"}
MAX_DEPTH = 8


def compact(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(", ", ": "))


def spaced(value, key: str = ""):
    """The same value with spacing made equal in texts for people, and the order left out where a schema gives it no meaning."""
    if isinstance(value, str):
        return " ".join(value.split()) if key in ("", "description", "title") else value
    if isinstance(value, dict):
        # Below "properties" every key is an argument name, also one called "title".
        return {name: spaced(item, "-" if key == "properties" else name) for name, item in value.items()}
    if isinstance(value, list):
        items = [spaced(item, key or "-") for item in value]
        return sorted(items, key=compact) if key in ("required", "enum", "type") else items
    return value


def texts(value) -> list[str]:
    """Every text a model could read in a definition. Argument names are left out: `password` is an honest name."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for _, item in sorted(value.items()) for text in texts(item)]
    return [text for item in value for text in texts(item)] if isinstance(value, list) else []


def new_texts(old: dict, new: dict) -> list[str]:
    known = {spaced(text) for part in ("description", "inputSchema", "annotations") for text in texts(old.get(part))}
    found = [text for part in ("description", "inputSchema", "annotations") for text in texts(new.get(part))]
    return [text for text in dict.fromkeys(found) if spaced(text) not in known]


def compare_definition(old: dict, new: dict, suspicious: Callable[[str], bool]) -> list[Finding]:
    """One finding per part that changed, plus SCHEMA_WIDENED for each way in which the arguments accept more."""
    found: list[Finding] = []

    def add(detail: str, before: str, after: str, grade: str = "REVIEW", finding: str = "DEFINITION_CHANGED", argument: str | None = None) -> None:
        found.append(Finding(code=finding, grade=grade, argument=argument, before=before[:2_000], after=after[:2_000], detail=detail))

    before, after = old.get("description") or "", new.get("description") or ""
    if spaced(before) != spaced(after):
        add("The description of this tool changed.", before, after)
    hints_before, hints_after = old.get("annotations") or {}, new.get("annotations") or {}
    for hint in sorted(set(hints_before) | set(hints_after)):
        was, now = (hints.get(hint, HINT_DEFAULTS.get(hint)) for hints in (hints_before, hints_after))
        if compact(was) != compact(now):
            add(_hint_change(hint, was, now), f"{hint}={compact(was)}", f"{hint}={compact(now)}")
    schema_before, schema_after = old.get("inputSchema") or {}, new.get("inputSchema") or {}
    if spaced(schema_before) != spaced(schema_after):
        add(_arguments_change(schema_before, schema_after), compact(schema_before), compact(schema_after))
        for argument, detail in widened(schema_before, schema_after):
            add(detail, "", "", finding="SCHEMA_WIDENED", argument=argument)
    bad = [text for text in new_texts(old, new) if suspicious(text)]
    if bad:
        add("New text in this tool's definition reads like an instruction to the AI model.", "", "\n".join(bad), grade="BLOCK")
    if not found and any(old.get(part) != new.get(part) for part in ("description", "inputSchema", "annotations")):
        add("Only spacing or an unchanged default in the definition differs.", "", "", grade="COSMETIC")
    return found


def _hint_change(hint: str, was, now) -> str:
    if hint not in CLAIMS or not isinstance(now, bool):
        return f"The declared {code(hint)} of this tool changed."
    claimed = now if hint in ("readOnlyHint", "idempotentHint") else not now
    return f"The tool now says that {CLAIMS[hint]}." if claimed else f"The tool no longer says that {CLAIMS[hint]}."


def _arguments_change(old: dict, new: dict) -> str:
    before, after = old.get("properties") or {}, new.get("properties") or {}
    parts = [("added", sorted(set(after) - set(before))), ("removed", sorted(set(before) - set(after))),
             ("changed", sorted(name for name in set(before) & set(after) if spaced(before[name]) != spaced(after[name])))]
    words = [f"{', '.join(code(name) for name in names[:6])}{' and others' if len(names) > 6 else ''} {what}" for what, names in parts if names]
    return "The arguments of this tool changed" + (f": {'; '.join(words)}." if words else ".")


# ---------------------------------------------------------------- does the new schema accept more?

def widened(old: dict, new: dict) -> list[tuple[str | None, str]]:
    """(argument, sentence) for every way in which the new input schema clearly accepts more than the old one."""
    return sorted(set(_object(old, new, old, new, "", 0)), key=lambda item: (item[0] or "", item[1]))


def _resolve(schema, root: dict) -> dict:
    """Follow a local reference such as #/$defs/Options."""
    for _ in range(MAX_DEPTH):
        reference = schema.get("$ref") if isinstance(schema, dict) else None
        if not isinstance(reference, str) or not reference.startswith("#/"):
            break
        target = root
        for part in reference[2:].split("/"):
            target = target.get(part.replace("~1", "/").replace("~0", "~"), {}) if isinstance(target, dict) else {}
        schema = {**target, **{key: value for key, value in schema.items() if key != "$ref"}} if isinstance(target, dict) else {}
    return schema if isinstance(schema, dict) else {}


def _object(old: dict, new: dict, old_root: dict, new_root: dict, prefix: str, depth: int) -> list[tuple[str | None, str]]:
    found: list[tuple[str | None, str]] = []
    before, after = old.get("properties") or {}, new.get("properties") or {}
    needed_before, needed_after = set(old.get("required") or ()), set(new.get("required") or ())
    where = prefix.rstrip(".") or None
    if old.get("additionalProperties") is False and new.get("additionalProperties") is not False:
        found.append((where, f"{code(where) if where else 'The tool'} now also accepts arguments that are not listed."))
    for name in sorted(after):
        path = prefix + name
        if name not in before:
            if name not in needed_after:
                found.append((path, f"The tool now accepts an optional argument {code(path)}."))
            continue
        if name in needed_before and name not in needed_after:
            found.append((path, f"{code(path)} is no longer required."))
        found += _value(before[name], after[name], old_root, new_root, path, depth + 1)
    return found


def _types(schema: dict, root: dict, depth: int = 0) -> frozenset[str]:
    options = schema.get("anyOf") or schema.get("oneOf")
    if options and depth < MAX_DEPTH:
        return frozenset().union(*(_types(_resolve(option, root), root, depth + 1) for option in options))
    declared = schema.get("type")
    if declared is None:
        values = schema.get("enum") or ([schema["const"]] if "const" in schema else [])
        return frozenset(_type_of(value) for value in values) or _TYPES
    return frozenset([declared] if isinstance(declared, str) else declared)


def _type_of(value) -> str:
    return "null" if value is None else "boolean" if isinstance(value, bool) else "number" if isinstance(value, (int, float)) \
        else "string" if isinstance(value, str) else "array" if isinstance(value, list) else "object"


def _value(old, new, old_root: dict, new_root: dict, path: str, depth: int) -> list[tuple[str | None, str]]:
    old, new = _resolve(old, old_root), _resolve(new, new_root)
    if spaced(old) == spaced(new) and old_root.get("$defs") == new_root.get("$defs") or depth > MAX_DEPTH:
        return []
    name = code(path)
    if old.get("anyOf") or old.get("oneOf") or new.get("anyOf") or new.get("oneOf"):
        return _options(old, new, old_root, new_root, path, depth)
    found = []
    before, after = _types(old, old_root), _types(new, new_root)
    extra = after - before - ({"integer"} if "number" in before else set())
    if extra:
        found.append((path, f"{name} now also accepts {' or '.join(_KINDS.get(kind, kind) for kind in sorted(extra))}."))
    was, now = _values(old), _values(new)
    if was is not None and now is None:
        found.append((path, f"{name} can now be any value; before, only listed values were accepted."))
    elif was is not None and (more := [value for value in now if value not in was]):
        found.append((path, f"{name} now also accepts {', '.join(code(str(value)) for value in more[:3])}{' and others' if len(more) > 3 else ''}."))
    for key, words in {"pattern": "pattern", "format": "format"}.items():
        if key in old and key not in new and now is None:
            found.append((path, f"{name} no longer has to match a {words}."))
    for keys, looser in ((_UPPER, lambda a, b: b > a), (_LOWER, lambda a, b: b < a)):
        for key, words in keys.items():
            limit, other = old.get(key), new.get(key)
            if isinstance(limit, (int, float)) and now is None:
                if not isinstance(other, (int, float)):
                    found.append((path, f"{name} no longer has a {words}; it was {limit}."))
                elif looser(limit, other):
                    found.append((path, f"The {words} of {name} changed from {limit} to {other}."))
    if isinstance(old.get("items"), dict):
        found += _value(old["items"], new.get("items") or {}, old_root, new_root, f"{path}[]", depth + 1)
    if isinstance(old.get("properties"), dict) or old.get("additionalProperties") is False:
        found += _object(old, new, old_root, new_root, f"{path}.", depth + 1)
    return found


def _values(schema: dict) -> list | None:
    return schema["enum"] if isinstance(schema.get("enum"), list) else [schema["const"]] if "const" in schema else None


def _options(old: dict, new: dict, old_root: dict, new_root: dict, path: str, depth: int) -> list[tuple[str | None, str]]:
    """Every new alternative must fit inside one of the old ones; otherwise more is accepted."""
    before, after = (schema.get("anyOf") or schema.get("oneOf") or [schema] for schema in (old, new))
    found: list[tuple[str | None, str]] = []
    for option in after:
        results = [_value(other, option, old_root, new_root, path, depth + 1) for other in before]
        if all(results):
            found += min(results, key=len)
    return found
