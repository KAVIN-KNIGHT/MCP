"""Compare the checks of an approved version with those of an update.

A check is a stable text written by plumbline.static.checks:

    if:<expression>             the code raises, returns, continues or breaks when this holds
    repeated:<expression> x2    the same condition stands in two places; three places give x2 and x3
    except:<type>               a handler of this type raises
    helper:<name>#<digest>      a local function used in a condition; the digest covers its code and settings, not names
    limit:<NAME> = <value>      a setting used in a condition; <configured: ...> when the code does not decide its value
    lookup, values, type,       restrictions of one argument on its way to an operation; on that way an "if" says that
    clean and start             the operation is only reached when the condition does not hold

A check that is gone is first looked for in another form (moved, merged, renamed, written differently), then for
something in its place, and only then called removed. "Kept" and "stricter" let an approval carry over, so they need
proof. What cannot be read in both versions counts as changed: "no difference" would only mean that nothing was compared.
"""
import re
from collections import Counter
from dataclasses import dataclass
from functools import cached_property, lru_cache
from typing import Iterable, Literal, Mapping

from plumbline.update.expressions import Atom, alike, atoms, called, covers, entries, features, names, number, parse, rename_calls, same_value, tightness

Kind = Literal["condition", "repeated", "helper", "limit", "lookup", "handler", "other"]
Result = Literal["kept", "stricter", "changed", "removed"]
# "told": another outcome of the same comparison already speaks of it.
Why = Literal["", "told", "elsewhere", "fewer", "switched off", "unreadable"]

CONFIGURED = "<configured:"
# Values that the person sets and not the update: an environment variable, or an installed program. Any other
# <configured: ...> names code or a default that a caller can replace, so equal texts do not mean equal values.
EXPLAINED = re.compile(r"<configured: (?:os\.environ\['\w+'\]|path of [\w.-]+)>")
_FORM = re.compile(r"(?P<kind>[a-z_]+):\s*(?P<rest>.+)", re.S)
_COPIES = re.compile(r"(?P<text>.+) x(?P<count>\d{1,6})", re.S)
_KINDS: dict[str, Kind] = {
    "if": "condition", "condition": "condition", "stop": "condition", "assert": "condition", "repeated": "repeated",
    "helper": "helper", "check": "helper", "limit": "limit", "lookup": "lookup", "try": "handler", "except": "handler",
}


_DIGEST = re.compile(r" #(?:[0-9a-f]+|\?)>")            # written by the scanner behind a value: the code that decides it


def explained(value: str) -> bool:
    """Does the text say everything about a value, so that an equal text means an equal value?"""
    return CONFIGURED not in EXPLAINED.sub("", value)


def vague(value: str) -> bool:
    """The scanner writes `<configured: ... #?>` when some of the code that decides a value may be missing from the record."""
    return " #?>" in value


@dataclass(frozen=True)
class CheckId:
    raw: str
    kind: Kind
    name: str = ""       # helper, limit, table or type of error
    detail: str = ""     # condition, value of a limit, or digest of a helper
    count: int = 1       # places in which a repeated condition stands


@lru_cache(maxsize=1 << 16)
def parse_check(raw: str) -> CheckId:
    match = _FORM.fullmatch(raw)
    kind = _KINDS.get(match["kind"], "other") if match else "condition" if parse(raw) else "other"
    rest = match["rest"].strip() if match and kind != "other" else raw
    if kind == "repeated":
        copies = _COPIES.fullmatch(rest)
        return CheckId(raw, kind, "", copies["text"], int(copies["count"])) if copies else CheckId(raw, "other", "", raw)
    if kind == "helper":
        name, _, digest = rest.partition("#")
        return CheckId(raw, kind, name, digest)
    if kind == "limit":
        name, _, value = rest.partition("=")
        return CheckId(raw, kind, name.strip(), value.strip())
    return CheckId(raw, kind, rest if kind in ("lookup", "handler") else "", rest)


class CheckSet:
    """The checks of one version, or of one argument on its way to an operation."""

    def __init__(self, identities: Iterable[str], constants: Mapping[str, str] | None = None, guards: Iterable[str] = (), one_argument: bool = False):
        self.ids = {raw: parse_check(raw) for raw in sorted(set(identities))}
        # The value in a limit's own text is always there; the constants add settings that conditions name as well.
        self.values = {**(constants or {}), **{check.name: check.detail for check in self.of("limit")}}
        self.guards = frozenset(parse_check(raw).detail for raw in guards)      # conditions in front of an operation: there, stopping means refusing
        self.one_argument = one_argument                                        # v1 is the same argument in every condition

    @classmethod
    def on_the_way(cls, identities: Iterable[str], values: Mapping[str, str]) -> "CheckSet":
        identities = frozenset(identities)
        return cls(identities, values, identities, True)

    def __contains__(self, check: CheckId) -> bool:
        return check.raw in self.ids

    def of(self, kind: Kind) -> list[CheckId]:
        return [check for check in self.ids.values() if check.kind == kind]

    @cached_property
    def conditions(self) -> dict[str, int]:
        """Every condition and the number of places in which it stands."""
        found = {check.detail: 1 for check in self.of("condition")}
        for check in self.of("repeated"):
            found[check.detail] = max(found.get(check.detail, 1), check.count)
        return found

    @cached_property
    def limits(self) -> dict[str, CheckId]:
        return {check.name: check for check in self.of("limit")}

    @cached_property
    def settings(self) -> dict[str, list[str]]:
        """Settings with the conditions that name them. A setting is a name whose value is recorded."""
        found: dict[str, list[str]] = {check.name: [] for check in self.of("limit")}
        for text in self.conditions:
            for name in names(text):
                if name in self.values:
                    found.setdefault(name, []).append(text)
        return found

    @cached_property
    def plain(self) -> Counter[Atom]:
        return self.count({})

    @cached_property
    def filled(self) -> Counter[Atom]:
        """The conditions with every setting replaced by its value, so that equal forms are really equal."""
        return self.count({}, self.values)

    def count(self, renamed: Mapping[str, str], values: Mapping[str, str] | None = None) -> Counter[Atom]:
        found: Counter[Atom] = Counter()
        for text, places in self.conditions.items():
            for atom in atoms(rename_calls(text, renamed), values) or ():
                found[atom] += places
        return found


@dataclass(frozen=True)
class Outcome:
    """What became of one approved check that is no longer there as it was."""
    check: CheckId
    result: Result
    other: CheckId | None = None     # what stands in its place
    why: Why = ""


def renamed_helpers(old: CheckSet, new: CheckSet) -> dict[str, str]:
    """Approved name to new name, where the code is the same. A name that is still in use was not renamed."""
    def by_digest(checks: CheckSet, others: CheckSet) -> dict[str, set[str]]:
        used = {check.name for check in others.of("helper")}
        found: dict[str, set[str]] = {}
        for check in checks.of("helper"):
            if check.detail and check.name not in used:
                found.setdefault(check.detail, set()).add(check.name)
        return found

    gone, came = by_digest(old, new), by_digest(new, old)
    return {next(iter(before)): next(iter(came[digest])) for digest, before in sorted(gone.items()) if len(before) == 1 and len(came.get(digest, ())) == 1}


def compare_checks(old: CheckSet, new: CheckSet, renamed: Mapping[str, str] | None = None) -> tuple[list[Outcome], list[CheckId]]:
    """What became of every approved check that changed, and which checks are really new.

    Every approved check that is not in the update as it was has an outcome. One cause is told once: a condition that
    is gone also explains the helper and the setting it names.
    """
    comparison = _Comparison(old, new, renamed_helpers(old, new) if renamed is None else renamed)
    return comparison.outcomes(), comparison.really_new()


def places(check: CheckId, home: CheckSet, other: CheckSet, renamed: Mapping[str, str] | None = None) -> int:
    """In how many places the other version has this condition, whatever its form there."""
    text = rename_calls(check.detail, renamed or {})
    return max(_least(atoms(text), other.plain), _least(atoms(text, home.values), other.filled), other.conditions.get(text, 0))


def _least(wanted: frozenset[Atom] | None, found: Counter[Atom]) -> int:
    return min((found[atom] for atom in wanted), default=0) if wanted else 0


def _never_stops(text: str) -> bool:
    """`if False and ...` looks like a check but cannot stop anything."""
    return atoms(text) == frozenset()


def _stops_more(before: frozenset[Atom] | None, after: frozenset[Atom] | None) -> bool:
    """Proof that a condition now holds in every case it held before, and in more."""
    if not before or not after or before == after:
        return False
    return all(any(covers(atom, part) or tightness(part, atom) > 0 for atom in after) for part in before)


class _Comparison:
    def __init__(self, old: CheckSet, new: CheckSet, renamed: Mapping[str, str]):
        self.old, self.new, self.renamed = old, new, dict(renamed)
        self.gone = [check for check in old.ids.values() if check not in new]
        self.added = [check for check in new.ids.values() if check not in old and not (check.kind == "condition" and _never_stops(check.detail))]

    def outcomes(self) -> list[Outcome]:
        conditions = [self._condition(check) for check in self.gone if check.kind == "condition"]
        lost = [outcome for outcome in conditions if outcome.result != "kept"]
        self.told = {name for outcome in lost for name in (*names(outcome.check.detail), *called(outcome.check.detail))}
        found = [*conditions, *self._copies(), *self._settings()]
        found += self._unrecorded_helpers()
        any_lost = any(outcome.result in ("changed", "removed") for outcome in found)
        return found + [self._helper(check, any_lost) if check.kind == "helper" else self._other(check)
                        for check in self.gone if check.kind in ("helper", "lookup", "handler", "other")]

    def _text(self, condition: str) -> str:
        """An approved condition with the helper names of the update."""
        return rename_calls(condition, self.renamed)

    # ------------------------------------------------------------ conditions

    def _condition(self, check: CheckId) -> Outcome:
        if _never_stops(check.detail) or places(check, self.old, self.new, self.renamed):
            return Outcome(check, "kept")            # the same condition; a setting it names is compared on its own
        other = self._closest(check)
        if other and other.kind == "condition" and self.old.one_argument and self.new.one_argument \
                and _stops_more(atoms(self._text(check.detail), self.old.values), atoms(other.detail, self.new.values)):
            return Outcome(check, "stricter", other)
        return Outcome(check, "changed" if other else "removed", other)

    def _closest(self, check: CheckId) -> CheckId | None:
        """The new check most like this one, if any looks at the same thing."""
        text = self._text(check.detail)
        wanted, calls = features(text), called(text)
        likely = [other for other in self.added if (other.kind == "condition" and alike(text, other.detail)) or (other.kind == "helper" and other.name in calls)]
        return max(likely, key=lambda other: (other.kind == "condition", len(wanted & features(other.detail)), other.raw), default=None)

    def _copies(self) -> list[Outcome]:
        """Conditions that stand in fewer places than before. One that is gone everywhere is told by its own entry."""
        found = []
        for check in self.old.of("repeated"):
            if check in self.new:
                continue
            after = places(check, self.old, self.new, self.renamed)
            if check.count < self.old.conditions[check.detail]:
                found.append(Outcome(check, "kept", why="told"))           # the entry with the full count speaks for all
                continue
            if after >= check.count:
                found.append(Outcome(check, "kept"))
            elif after == 0:
                found.append(Outcome(check, "kept", why="told") if f"if:{check.detail}" in self.old.ids else Outcome(check, "removed"))
            else:
                found.append(Outcome(check, "changed", CheckId(f"repeated:{check.detail} x{after}" if after > 1 else f"if:{check.detail}", "repeated", "", check.detail, after), "fewer"))
        return found

    # ------------------------------------------------------------ settings

    def _settings(self) -> list[Outcome]:
        """Settings are compared by value, whether or not the conditions that name them changed."""
        named_now = {name for text in self.new.conditions for name in names(text)}
        named_before = {name for text in self.old.conditions for name in names(text)}
        found = []
        for name in sorted({*self.old.settings, *(name for name in self.new.settings if name in named_before)}):
            before, after = self.old.values.get(name), self.new.values.get(name)
            check = self.old.limits.get(name) or CheckId(f"limit:{name} = {before or ''}", "limit", name, before or "")
            if before is not None and after is not None:
                other = CheckId(f"limit:{name} = {after}", "limit", name, after)
                if not same_value(before, after):
                    found.append(self._changed_setting(check, other))
                elif check not in self.new and check.raw in self.old.ids:
                    found.append(Outcome(check, "kept", other))
            elif name in named_now:
                found.append(Outcome(check, "changed", CheckId(f"limit:{name} = {after}", "limit", name, after) if after is not None else None, "unreadable"))
            elif self.old.settings.get(name):        # every condition that named it is gone, and told on its own
                found.append(Outcome(check, "kept", why="told"))
            else:
                moved = next((limit for limit in self.new.of("limit") if limit.name not in self.old.values and same_value(before or "", limit.detail)), None)
                found.append(Outcome(check, "kept" if moved else "removed", moved))
        return found

    def _changed_setting(self, check: CheckId, other: CheckId) -> Outcome:
        using = self.old.settings.get(check.name, [])
        pairs = [(text, atoms(self._text(text), self.old.values), atoms(self._text(text), self.new.values)) for text in using if self._text(text) in self.new.conditions]
        if any(before and after == frozenset() for _, before, after in pairs):
            return Outcome(check, "removed", other, "switched off")
        # `if host in ALLOWED: return True` also "stops", so a tighter limit is only safer where it stands in front of an operation.
        proven = bool(using) and len(pairs) == len(using) and all(self._guards(text) and _stops_more(before, after) for text, before, after in pairs)
        return Outcome(check, "stricter" if proven else "changed", other)

    def _guards(self, text: str) -> bool:
        """The condition stands once in each version, and there it is in front of an operation."""
        now = self._text(text)
        return self.old.conditions[text] == self.new.conditions[now] == 1 and text in self.old.guards and now in self.new.guards

    # ------------------------------------------------------------ the other kinds

    def _helper(self, check: CheckId, lost: bool) -> Outcome:
        if check.name in self.renamed:
            return Outcome(check, "kept")
        other = next((other for other in self.added if other.kind == "helper" and other.name == check.name), None)
        if other:
            return Outcome(check, "changed", other)
        if check.name in self.told:
            return Outcome(check, "kept", why="told")
        # When every condition is still there, the helper may only have been written out.
        return Outcome(check, "changed" if self.old.conditions and not lost else "removed")

    def _unrecorded_helpers(self) -> list[Outcome]:
        """Helpers the approved version called in a condition that is still there, without a record of their code."""
        calls = {name for text in self.old.conditions if self._text(text) in self.new.conditions for name in called(text)}
        recorded = {check.name for check in self.old.of("helper")} | set(self.renamed.values())
        return [Outcome(CheckId(f"helper:{other.name}", "helper", other.name), "changed", other, "unreadable")
                for other in self.added if other.kind == "helper" and other.name in calls - recorded]

    def _other(self, check: CheckId) -> Outcome:
        same_kind = [other for other in self.added if other.kind == check.kind and other.raw.partition(":")[0] == check.raw.partition(":")[0]]
        if check.kind == "handler":
            types = set(re.findall(r"\w+", check.name))
            wider = next((other for other in self.new.of("handler") if types and types <= set(re.findall(r"\w+", other.name))), None)
            if wider:
                return Outcome(check, "kept", wider)
            same_kind = [other for other in same_kind if types & set(re.findall(r"\w+", other.name))]
        other = next((other for other in same_kind if other.name == check.name), same_kind[0] if same_kind else None)
        if other and check.raw.startswith("values:") and self.old.one_argument and self.new.one_argument:
            before, after = entries(check.raw[7:]), entries(other.raw[7:])
            if before and after and set(after) < set(before):
                return Outcome(check, "stricter", other)
        return Outcome(check, "changed" if other else "removed", other)

    def really_new(self) -> list[CheckId]:
        """Checks the approved version did not have in any form."""
        plain, filled = self.old.count(self.renamed), self.old.count(self.renamed, self.old.values)
        renamed_to, values = set(self.renamed.values()), list(self.old.values.values())

        def known(check: CheckId) -> bool:
            if check.kind == "repeated" and check.count < self.new.conditions[check.detail]:
                return True
            if check.kind in ("condition", "repeated"):
                return max(_least(atoms(check.detail), plain), _least(atoms(check.detail, self.new.values), filled)) >= check.count
            if check.kind == "helper":
                return check.name in renamed_to or any(other.name == check.name for other in self.old.of("helper"))
            return check.kind == "limit" and (check.name in self.old.values or any(same_value(value, check.detail) for value in values))

        replaced = {outcome.other.raw for outcome in self.outcomes() if outcome.other}
        return [check for check in self.added if check.raw not in replaced and not known(check)]


# ---------------------------------------------------------------- in words

def value_change(before: str, after: str) -> str:
    """How a limit or list changed, for example "was raised from 10 to 20"."""
    if CONFIGURED in before and CONFIGURED in after and _DIGEST.sub(">", before) == _DIGEST.sub(">", after):
        return "may have another value, because the code that decides it is not the same"
    if CONFIGURED in before or CONFIGURED in after:
        return "is taken from the configuration in another way" if CONFIGURED in before and CONFIGURED in after \
            else "now comes from the configuration" if CONFIGURED in after else "no longer comes from the configuration"
    a, b = number(parse(before)), number(parse(after))
    if a is not None and b is not None:
        return f"was {'raised' if b > a else 'lowered'} from {a:,} to {b:,}"
    a, b = entries(before), entries(after)
    if a is None or b is None:
        return "has a different value"
    came, went = [item for item in b if item not in a], [item for item in a if item not in b]
    parts = ([f"now also contains {_items(came)}"] if came else []) + ([f"no longer contains {_items(went)}"] if went else [])
    return " and ".join(parts) or "has a different order"


def _items(items: list[str], shown: int = 3) -> str:
    text = ", ".join("`" + item.strip("'\"")[:60] + "`" for item in items[:shown])
    return text + (f" and {len(items) - shown} more" if len(items) > shown else "")
