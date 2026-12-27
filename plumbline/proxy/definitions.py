"""Compare what a server says about its tools now with what was approved. Pure functions over definitions."""
import json
import re
from typing import Any, NamedTuple

from plumbline.common.hashing import text_hash
from plumbline.proxy.texts import Text, Texts, collect

Tool = dict[str, Any]
HINTS = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")
MAX_DEPTH = 40
MISSING = "nothing"
SCHEMA_WORDS = frozenset("""
    $defs $ref $schema additionalProperties allOf annotations anyOf array boolean const contentEncoding contentMediaType default definitions deprecated
    description destructiveHint enum examples exclusiveMaximum exclusiveMinimum execution forbidden format icons idempotentHint inputSchema integer items
    maxItems maxLength maxProperties maximum minItems minLength minProperties minimum multipleOf name not null number object oneOf openWorldHint
    optional outputSchema path pattern patternProperties prefixItems properties propertyNames readOnly readOnlyHint required result string taskSupport
    title type uniqueItems uri uuid writeOnly date date-time email time _meta""".split())
_REFERENCE = re.compile(r"#/(?:\$defs|definitions)/[\w.\-]{1,80}")


class Change(NamedTuple):
    """One way in which a definition differs. `part` names it for people; `now` and `before` are complete."""
    part: str
    now: str
    before: str


class TooDeep(ValueError):
    """Nested too deeply to compare."""


def same(first: Any, second: Any) -> bool:
    """Equal as JSON. Python alone would call true, 1 and 1.0 equal."""
    return _canonical(first) == _canonical(second)


def tool_digest(tool: Tool) -> str:
    """Hash over every part of a definition, also those the approval hash leaves out."""
    return text_hash(_canonical(tool))


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=True)


# ---------------------------------------------------------------- against a definition the server gave before

def changes(served: Any, before: Any, part: str = "", depth: int = 0) -> list[Change]:
    """Every place that differs from an earlier definition. An addition or a loss is one change, shown whole."""
    if same(served, before):
        return []
    if depth > MAX_DEPTH:
        raise TooDeep
    if isinstance(served, dict) and isinstance(before, dict):
        found = []
        for key in [*before, *(key for key in served if key not in before)]:
            where = f"{part}.{key}" if part else key
            if key not in served or key not in before:
                found.append(Change(where, _shown(served, key), _shown(before, key)))
            else:
                found += changes(served[key], before[key], where, depth + 1)
        return found
    return [Change(part, _text(served), _text(before))]


def _shown(holder: dict, key: str) -> str:
    return _text(holder[key]) if key in holder else MISSING


def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


# ---------------------------------------------------------------- against the scan, which reads code

def contradictions(served: Tool, scanned: Tool) -> list[Change]:
    """Where a served definition contradicts the scanned one.

    The scan reads code, so it does not know generated titles, and it only comes close to a generated schema. Name,
    description, argument names and hints must agree, and so must every text and type of an argument that the scan did
    find. What the scan did not find is no contradiction; its texts are in `unseen_texts`.
    """
    found = []
    if spaced(served.get("description") or "") != spaced(scanned.get("description") or ""):
        found.append(Change("description", _text(served.get("description") or ""), _text(scanned.get("description") or "")))
    ours, theirs = _object(served, "inputSchema"), _object(scanned, "inputSchema")
    if parameters(served) != parameters(scanned):
        found.append(Change("arguments", ", ".join(sorted(parameters(served))) or MISSING, ", ".join(sorted(parameters(scanned))) or MISSING))
    else:
        found += _schema(ours, theirs, ours, theirs, "", 0)
    hints, scanned_hints = _object(served, "annotations"), _object(scanned, "annotations")
    found += [Change(name, _shown(hints, name), _shown(scanned_hints, name)) for name in HINTS if not same(hints.get(name), scanned_hints.get(name))]
    if "title" in scanned_hints and not same(hints.get("title"), scanned_hints["title"]):
        found.append(Change("annotations.title", _shown(hints, "title"), _text(scanned_hints["title"])))
    found += [Change(name, _shown(served, name), _text(scanned[name])) for name in sorted(set(scanned) - {"name", "description", "inputSchema", "annotations"})
              if not same(served.get(name), scanned[name])]
    return found


def _schema(ours: Any, theirs: Any, our_root: dict, their_root: dict, where: str, depth: int) -> list[Change]:
    """`theirs` is what the scan derived. An approximation, so only what both sides state is compared."""
    if depth > MAX_DEPTH:
        raise TooDeep
    if not isinstance(ours, dict) or not isinstance(theirs, dict):
        return []
    found = []
    for name in ("description", "title"):
        said, read = ours.get(name), theirs.get(name)
        if isinstance(said, str) and isinstance(read, str) and spaced(said) != spaced(read):
            found.append(Change(f"{name} of {where}" if where else f"inputSchema.{name}", said, read))
    if isinstance(ours.get("default"), str) and isinstance(theirs.get("default"), str) and ours["default"] != theirs["default"]:
        found.append(Change(f"default of {where}", ours["default"], theirs["default"]))
    ours, theirs = {**ours, **_resolve(ours, our_root)}, {**theirs, **_resolve(theirs, their_root)}
    values, known = _values(ours, our_root), _values(theirs, their_root)
    kinds, expected = _kinds(ours, our_root), _kinds(theirs, their_root)
    if known and values and values != known:
        found.append(Change(f"values of {where}", ", ".join(sorted(values)), ", ".join(sorted(known))))
    elif not known and kinds and expected and kinds != expected:
        found.append(Change(f"type of {where}", ", ".join(sorted(kinds)), ", ".join(sorted(expected))))
    our_parts, their_parts = _object(ours, "properties"), _object(theirs, "properties")
    for name in their_parts:
        inner = f"{where}.{name}" if where else f"argument {name}"
        if name in our_parts:
            found += _schema(our_parts[name], their_parts[name], our_root, their_root, inner, depth + 1)
        elif our_parts:
            found.append(Change(inner, MISSING, _text(their_parts[name])))
    if isinstance(ours.get("items"), dict) and isinstance(theirs.get("items"), dict):
        found += _schema(ours["items"], theirs["items"], our_root, their_root, f"{where}[]", depth + 1)
    return found


def _options(schema: dict, root: dict, depth: int = 0) -> list[dict]:
    """The alternatives of a schema, with local references followed. "or nothing" is left out: the scan leaves it out too."""
    schema = _resolve(schema, root)
    inner = schema.get("anyOf") or schema.get("oneOf")
    if not isinstance(inner, list) or depth > MAX_DEPTH:
        return [schema]
    return [option for item in inner if isinstance(item, dict) and item.get("type") != "null" for option in _options(item, root, depth + 1)]


def _resolve(schema: dict, root: dict) -> dict:
    for _ in range(MAX_DEPTH):
        reference = schema.get("$ref") if isinstance(schema, dict) else None
        if not isinstance(reference, str) or not reference.startswith("#/"):
            break
        target: Any = root
        for step in reference[2:].split("/"):
            target = target.get(step.replace("~1", "/").replace("~0", "~")) if isinstance(target, dict) else None
        schema = target if isinstance(target, dict) else {}
    return schema if isinstance(schema, dict) else {}


def _values(schema: dict, root: dict) -> set[str]:
    """The listed values of an argument, or an empty set when it is not a list of values."""
    found: set[str] = set()
    for option in _options(schema, root):
        listed = option["enum"] if isinstance(option.get("enum"), list) else [option["const"]] if "const" in option else None
        if listed is None:
            return set()
        found |= {_canonical(value) for value in listed if value is not None}
    return found


def _kinds(schema: dict, root: dict) -> set[str]:
    """The declared types, or an empty set when one alternative does not say."""
    found: set[str] = set()
    for option in _options(schema, root):
        kind = option.get("type")
        named = {kind} if isinstance(kind, str) else {item for item in kind if isinstance(item, str)} if isinstance(kind, list) else set()
        if not named:
            return set()
        found |= named - {"null"}
    return found


def unseen_texts(served: Tool, scanned: Tool) -> Texts:
    """Texts in a served definition that the scan did not find. A model may read any of them."""
    known = {spaced(item.text) for item in collect(scanned)}
    everything = collect(served)
    found = Texts(item for item in everything if item.path != ("name",) and spaced(item.text) not in known)
    found.complete = everything.complete
    return found


def worth_showing(unseen: Texts, scanned: Tool) -> list[Text]:
    """Without words of the schema language and titles that a library derives from a name the scan knows."""
    names = {str(scanned.get("name")), *(item.text for item in collect(_object(scanned, "inputSchema")) if item.is_name)}
    derived = {spaced(form).casefold() for name in names for form in (name, name.replace("_", " "), f"{name}Arguments", f"{name}Output", f"{name}_output")}
    return [item for item in unseen if not (item.text in SCHEMA_WORDS or _REFERENCE.fullmatch(item.text) or spaced(item.text).casefold() in derived)]


def parameters(tool: Tool) -> set[str]:
    return set(_object(_object(tool, "inputSchema"), "properties"))


def spaced(text: Any) -> str:
    return " ".join(text.split()) if isinstance(text, str) else _canonical(text)


def _object(value: Any, name: str) -> dict:
    part = value.get(name) if isinstance(value, dict) else None
    return part if isinstance(part, dict) else {}
