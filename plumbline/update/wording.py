"""Plain sentences for the approval screen. The technical identities stay in Finding.before and Finding.after."""
import ast
import re
from typing import Callable, Iterable

from plumbline.common.schemas import ArgumentLimit, Finding, SinkKind
from plumbline.update.checks import CheckId, Outcome, value_change
from plumbline.update.expressions import atoms, entries, is_local, number, only_missing, parse

# What a tool does, can do, and what the argument decides, per kind of operation.
DOES = {"fs_read": "reads files", "fs_write": "writes files", "fs_delete": "deletes files", "exec": "runs commands",
        "network_read": "fetches web addresses", "network_write": "sends data to web addresses", "credential_read": "reads secrets or settings"}
CAN = {"fs_read": "read files", "fs_write": "write files", "fs_delete": "delete files", "exec": "run commands",
       "network_read": "fetch web addresses", "network_write": "send data to web addresses", "credential_read": "read secrets or settings"}
ANY = {"fs_read": "read any file", "fs_write": "write any file", "fs_delete": "delete any file", "exec": "run any command",
       "network_read": "fetch any web address", "network_write": "send data to any web address", "credential_read": "read any secret or setting"}
WHICH = {"fs_read": "which file is read", "fs_write": "which file is written", "fs_delete": "which file is deleted", "exec": "which command runs",
         "network_read": "which web address is fetched", "network_write": "where data is sent", "credential_read": "which secret or setting is read"}
TARGET = {"fs_read": "file", "fs_write": "file", "fs_delete": "file", "exec": "command", "network_read": "web address",
          "network_write": "web address", "credential_read": "setting"}
CLAIMS = {"readOnlyHint": "it only reads data", "destructiveHint": "it never destroys or overwrites anything",
          "openWorldHint": "it does not contact other systems", "idempotentHint": "repeating a call has no extra effect"}
SPOKEN = 5      # checks told one by one; the rest are counted


def code(text: str, limit: int = 80) -> str:
    text = "".join(char if char.isprintable() else repr(char)[1:-1] for char in " ".join(str(text).split(" ")))
    return f"`{text if len(text) <= limit else text[:limit - 1] + '…'}`"


def place(text: str) -> str:
    """A file, folder or address as the scanner writes it. "<server>" is the folder of the scanned code."""
    if text == "<server>":
        return "the server's folder"
    if text.startswith("<server>/"):
        return f"{code(text[9:])} in the server's folder"
    setting = re.fullmatch(r"<configured: os\.environ\['(\w+)'\]>", text)
    return f"the place set in {code(setting[1])}" if setting else code(text)


def listed(names: Iterable[str], shown: int = 3, show: Callable[[str], str] = code) -> str:
    names = list(names)
    return ", ".join(show(name) for name in names[:shown]) + (f" and {len(names) - shown} more" if len(names) > shown else "")


def series(words: list[str]) -> str:
    return " and ".join([", ".join(words[:-1]), words[-1]]) if len(words) > 1 else "".join(words)


def within(limit: ArgumentLimit | None, operation: SinkKind) -> str:
    """The approved reach of an argument, for example "read files inside `NOTES`"."""
    if limit and limit.kind == "folder" and (limit.folder or limit.source):
        return f"{CAN[operation]} inside {place(limit.folder or limit.source)}"
    if limit and limit.kind == "values":
        return f"{CAN[operation]} from a fixed list"
    return f"{CAN[operation]} that passed a check"


# ---------------------------------------------------------------- when does a check stop the tool?

def stops_when(check: CheckId, argument: str | None = None) -> str | None:
    """For example "`target` starts with `-`". None when that cannot be said without showing code."""
    subject = code(argument) if argument else "a value"
    if check.kind == "helper":
        return f"its check {code(check.name)} fails"
    if check.kind == "lookup":
        return f"{subject} is not listed in {code(check.name)}"
    if check.kind not in ("condition", "repeated"):
        return None
    found = atoms(check.detail)
    if not found or len(found) > 3:
        return None
    phrases = [_all(sorted(atom.parts), subject) for atom in sorted(found, key=lambda atom: atom.text)]
    return " or ".join(dict.fromkeys(phrases)) if all(phrases) else None


def _all(parts: list[str], subject: str) -> str | None:
    phrases = [_phrase(parse(part), subject) for part in parts]
    return " and ".join(phrases) if len(phrases) <= 2 and all(phrases) else None


def _phrase(node: ast.expr | None, subject: str) -> str | None:
    negated = isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not)
    node = node.operand if negated else node
    node = node.value if isinstance(node, ast.NamedExpr) else node
    if isinstance(node, ast.Compare):
        return None if negated or len(node.ops) != 1 else _comparison(node.left, type(node.ops[0]), node.comparators[0], subject)
    if isinstance(node, ast.Call):
        return _call(node, negated, subject)
    if isinstance(node, (ast.ListComp, ast.SetComp)) and not negated and len(node.generators) == 1 and len(node.generators[0].ifs) == 1:
        return _phrase(node.generators[0].ifs[0], f"part of {subject}")
    if isinstance(node, ast.Attribute) and node.attr.startswith(("is_", "has_", "allow")):
        return f"its check {code(node.attr)} says {'no' if negated else 'yes'}"
    about = _about(node, subject)
    return f"{about} is {'empty' if negated else 'present'}" if about else None


def _about(node: ast.expr | None, subject: str) -> str | None:
    """The thing a condition looks at, without naming local variables."""
    if isinstance(node, ast.Name):
        return subject if is_local(node.id) else code(node.id)
    if isinstance(node, ast.Attribute):
        return code(node.attr)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("strip", "lower", "upper", "casefold", "get", "resolve") and len(node.args) <= 1:
        return code(node.args[0].value) if node.func.attr == "get" and node.args and isinstance(node.args[0], ast.Constant) else _about(node.func.value, subject)
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
        return code(node.slice.value)
    return None


def _named(node: ast.expr) -> str | None:
    """A literal, a constant or a literal list, but never a local variable."""
    items = entries(ast.unparse(node))
    if items is not None:
        return listed(item.strip("'\"") for item in items) if items else None
    if number(node) is not None:
        return code(f"{number(node):,}")
    if isinstance(node, ast.Constant):
        return code(node.value) if node.value != "" else "empty"
    return code(ast.unparse(node)) if isinstance(node, (ast.Name, ast.Attribute)) and not any(isinstance(part, ast.Name) and is_local(part.id) for part in ast.walk(node)) else None


def _comparison(left: ast.expr, op: type, right: ast.expr, subject: str) -> str | None:
    if op in (ast.In, ast.NotIn) and isinstance(left, ast.Constant):
        about = _about(right, subject)
        return f"{about} {'contains' if op is ast.In else 'does not contain'} {code(left.value)}" if about else None
    length = isinstance(left, ast.Call) and isinstance(left.func, ast.Name) and left.func.id == "len" and len(left.args) == 1
    about, value = _about(left.args[0] if length else left, subject), _named(right)
    if about is None:
        return None
    if op in (ast.Is, ast.IsNot, ast.Eq, ast.NotEq) and isinstance(right, ast.Constant) and right.value is None:
        return f"{about} is {'missing' if op in (ast.Is, ast.Eq) else 'present'}"
    if value is None:
        return None
    if op in (ast.In, ast.NotIn):
        many = entries(ast.unparse(right)) is not None
        return f"{about} is {'' if op is ast.In else 'not '}{'one of' if many else 'listed in'} {value}"
    if op in (ast.Eq, ast.NotEq):
        return f"{about} {'has' if length else 'is'} {'' if op is ast.Eq else 'not '}{value}{' items' if length else ''}"
    words = {ast.Gt: ("longer than", "above"), ast.GtE: ("at least as long as", "at least"), ast.Lt: ("shorter than", "below"), ast.LtE: ("at most as long as", "at most")}
    return f"{about} is {words[op][0 if length else 1]} {value}" if op in words else None


def _call(node: ast.Call, negated: bool, subject: str) -> str | None:
    name = node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id if isinstance(node.func, ast.Name) else ""
    argument = node.args[0] if node.args else None
    if name in ("any", "all") and isinstance(argument, (ast.GeneratorExp, ast.ListComp)):
        inner = ast.UnaryOp(ast.Not(), argument.elt) if name == "all" else argument.elt
        options = atoms(ast.unparse(inner)) if negated == (name == "all") else None        # "not any" and "all" speak of every value
        phrases = [_all(sorted(option.parts), f"part of {subject}") for option in sorted(options or (), key=lambda option: option.text)]
        return " or ".join(dict.fromkeys(phrases)) if phrases and len(phrases) <= 2 and all(phrases) else None
    about = _about(node.func.value, subject) if isinstance(node.func, ast.Attribute) else subject
    value = _named(argument) if argument is not None else None
    if name in ("is_relative_to", "relative_to") and about:
        return f"{about} is {'outside' if negated else 'inside'} {value or 'the allowed folder'}"
    if name in ("startswith", "endswith") and about:
        verb = name.removesuffix("swith")
        return f"{about} {'does not ' + verb if negated else verb + 's'} with {value or 'the expected text'}"
    if name in ("is_absolute", "isabs"):
        return f"{subject} is {'not ' if negated else ''}an absolute path"
    if name in ("is_symlink", "islink"):
        return f"{subject} is {'not ' if negated else ''}a link"
    if name in ("exists", "is_file", "is_dir", "isfile", "isdir"):
        return f"{subject} {'does not exist' if negated else 'exists'}"
    if name in ("match", "fullmatch", "search"):
        return f"{subject} {'does not match' if negated else 'matches'} a pattern"
    if name == "isinstance" and len(node.args) == 2:
        return f"{subject} is {'not ' if negated else ''}of type {_named(node.args[1]) or 'the expected type'}"
    if name in ("strip", "get") and (target := _about(node, subject)):
        return f"{target} is {'empty' if negated else 'present'}"
    return f"its check {code(name)} says {'no' if negated else 'yes'}" if name and name not in ("any", "all", "len", "bool", "next") else None


# ---------------------------------------------------------------- findings about checks

def _removed(outcome: Outcome, argument: str | None) -> str | None:
    if outcome.why == "switched off":
        return f"The setting {code(outcome.check.name)} now switches off a check that the approved version makes."
    if outcome.check.kind == "limit":
        return f"The approved version applies the limit {code(outcome.check.name)}; the update no longer does."
    when = stops_when(outcome.check, argument)
    if when:
        return f"The approved version stops when {when}; the update no longer does."
    rule = _restriction(outcome.check, code(argument) if argument else "the value")
    return f"The approved version {rule}; the update no longer does." if rule else None


def _start(text: str) -> str:
    """What the code puts in front of an argument: "folder /srv/notes", "program git" or an address."""
    what, _, name = text.partition(" ")
    if name == "chosen by the code":
        return f"{'an address' if what == 'address' else f'a {what}'} that the record does not show"
    if what not in ("folder", "program"):
        return f"the address {code(text)}"
    return place(name) if place(name).startswith("the ") else f"the {what} {place(name)}"


def _restriction(check: CheckId, subject: str) -> str | None:
    """What the code does to a value on its way, for the kinds that are not conditions."""
    kind, _, rest = check.raw.partition(":")
    if kind == "clean":
        return f"cleans {subject} with {code(rest)} before using it"
    if kind == "start":
        return f"puts {subject} behind {_start(rest)}"
    if kind == "values":
        return f"only accepts listed values for {subject}"
    return f"only accepts {subject} of a certain form ({code(rest)})" if kind == "type" else None


def _changed(outcome: Outcome, argument: str | None) -> str | None:
    check, other, about = outcome.check, outcome.other, f" on {code(argument)}" if argument else ""
    if outcome.why == "elsewhere":
        return f"A check{about} is still in the code, but Plumbline no longer sees it in front of this operation."
    if outcome.why == "unreadable" and check.kind == "helper":
        return f"Plumbline has no record of the check {code(check.name)} for the approved version, so it cannot tell whether it changed."
    if outcome.why == "unreadable":
        return f"Plumbline cannot read the value of the limit {code(check.name)} in both versions, so it cannot tell whether it changed."
    if outcome.why == "fewer":
        when = stops_when(check, argument)
        return f"The approved version stops in {check.count} places when {when}; the update does so in only {other.count}." if when \
            else f"A check that stands in {check.count} places of the approved version stands in only {other.count} of the update."
    if check.kind == "limit" and other:
        return f"The limit {code(check.name)} {value_change(check.detail, other.detail)}."
    if check.kind == "helper":
        return f"The check {code(check.name)}{about} works differently now, and Plumbline cannot tell whether it is still as strict." if other \
            else f"The check {code(check.name)}{about} is no longer called; its conditions may have been written out, so please compare."
    rule = _restriction(check, code(argument) if argument else "the value")
    if rule and other:
        if check.raw.startswith("start:") and other.raw.startswith("start:"):
            return f"The approved version {rule}; the update puts it behind {_start(other.raw.partition(':')[2])}."
        return f"The approved version {rule}; in the update this rule is a different one."
    before, after = stops_when(check, argument), stops_when(other, argument) if other else None
    return f"The approved version stops when {before}; the update stops when {after} instead." if before and after and before != after else None


def _stricter(outcome: Outcome, argument: str | None) -> str | None:
    if outcome.check.kind == "limit" and outcome.other:
        return f"The limit {code(outcome.check.name)} {value_change(outcome.check.detail, outcome.other.detail)}, which stops the tool in more cases."
    return None


# A lost test for a missing or empty value is asked about but does not block: past it, the tool goes on with nothing in hand.
_TOLD = {
    "missing": ("CHECK_REMOVED", "REVIEW", _removed, "The approved version stops{about} in {count} that the update no longer checks."),
    "removed": ("CHECK_REMOVED", "BLOCK", _removed, "The approved version stops{about} in {count} that the update no longer checks."),
    "changed": ("CHECK_CHANGED", "REVIEW", _changed, "{Count}{about} was rewritten, and Plumbline cannot tell whether it is still as strict."),
    "stricter": ("CHECK_CHANGED", "COSMETIC", _stricter, "{Count}{about} now stops the tool more often than before."),
}


def check_findings(outcomes: list[Outcome], argument: str | None = None, operation: str | None = None) -> list[Finding]:
    """One sentence for each check that can be put into words, and one that counts all others of the same kind."""
    findings = []
    about = f" on {code(argument)}" if argument else ""
    for result, (finding, grade, sentence, rest) in _TOLD.items():
        spoken: dict[str, list[Outcome]] = {}
        silent: list[Outcome] = []
        for outcome in outcomes:
            if _group(outcome) == result:
                words = sentence(outcome, argument)
                if words and (words in spoken or len(spoken) < SPOKEN):
                    spoken.setdefault(words, []).append(outcome)
                else:
                    silent.append(outcome)
        if silent:
            spoken[_count(rest, len(silent), about, result, bool(spoken))] = silent
        findings += [Finding(code=finding, grade=grade, argument=argument, operation=operation, detail=words,
                             before=_lines(outcome.check for outcome in group), after=_lines(outcome.other for outcome in group if outcome.other)) for words, group in spoken.items()]
    return findings


def _group(outcome: Outcome) -> str:
    return "missing" if outcome.result == "removed" and outcome.check.kind == "condition" and only_missing(outcome.check.detail) else outcome.result


def _count(sentence: str, count: int, about: str, result: str, more: bool) -> str:
    if result in ("removed", "missing"):
        cases = ("another case" if more else "a case") if count == 1 else f"{count} {'other ' if more else ''}cases"
        return sentence.format(about=about, count=cases)
    subject = ("Another check" if more else "A check") if count == 1 else f"{count} {'other ' if more else ''}checks"
    text = sentence.format(Count=subject, about=about)
    return text if count == 1 else text.replace(" was rewritten", " were rewritten").replace("whether it is", "whether they are").replace(" now stops ", " now stop ")


def _lines(checks: Iterable[CheckId]) -> str:
    return "\n".join(dict.fromkeys(check.raw for check in checks))[:2_000]


def looked_at(check: CheckId, before: list[str], after: list[str]) -> str:
    """For example "The check that stops when a value is not listed in `ADMINS` looked at `user`; now it looks at `note`."""
    when = stops_when(check) if check.kind in ("condition", "repeated") else None
    name = f"The check that stops when {when}" if when else f"The check {code(check.name)}" if check.name else "A check with an unchanged text"
    places = [_arguments(names) for names in dict.fromkeys(before)], [_arguments(names) for names in dict.fromkeys(after)]
    if None in (*places[0], *places[1]) or not places[0]:
        return f"{name if when or check.name else 'The text of a check'} has not changed, but Plumbline cannot tell for both versions which argument it looks at."
    return f"{name} looked at {series(places[0])}; now " + (f"it looks at {series(places[1])}." if places[1] else "it does so in fewer places.")


def _arguments(names: str) -> str | None:
    if names in ("?", "not recorded"):
        return None
    return series([code(name) for name in names.split(",")]) if names else "a value that comes from no argument"


def added(checks: list[CheckId]) -> str:
    if len(checks) > 1:
        return f"The update adds {len(checks)} checks."
    if checks[0].kind == "limit":
        return f"The update adds the limit {code(checks[0].name)}."
    when = stops_when(checks[0])
    return f"The update also stops when {when}." if when else "The update adds a check."
