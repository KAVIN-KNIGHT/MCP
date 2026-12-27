"""Compare what each argument of one tool can reach: the precise half of the update comparison."""
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Iterable
from urllib.parse import urlsplit

from plumbline.common.schemas import ArgumentLimit, ArgumentPath, Finding, KeptLimit, Reach, ToolProfile
from plumbline.update import wording
from plumbline.update.checks import CONFIGURED, EXPLAINED, CheckId, CheckSet, Outcome, compare_checks, explained, places, renamed_helpers
from plumbline.update.expressions import names
from plumbline.update.followed import code_changed, reasons_in_words
from plumbline.update.wording import ANY, CAN, DOES, TARGET, WHICH, code, listed, place

RANK: dict[Reach, int] = {"fixed": 0, "limited": 1, "open": 2}
_DEFAULT = re.compile(r"<configured: (?:https?://|~?/|\./)[^<>#]*>")             # not when marked with "#?": then the hand-over may be missing
_WIDEST: list[Reach] = ["fixed", "limited", "unknown", "open"]


@dataclass(frozen=True)
class Route:
    """All places where one argument reaches one operation through one call, taken together."""
    argument: str | None
    operation: str | None
    call: str
    reach: Reach
    checks: frozenset[str]              # met on every way there
    targets: frozenset[str | None]
    limit: ArgumentLimit | None
    places: tuple[str, ...]
    origins: frozenset[str] = frozenset()       # for targets that cannot be read: digests of the code that decides them, "" when not known

    def __str__(self) -> str:
        parts = [f"{self.argument or 'code'} -> {self.operation or 'unknown call'} {self.call} ({self.reach})"]
        parts += [f"target {target}" for target in sorted(filter(None, self.targets))[:3]]
        parts += [f"checks {'; '.join(sorted(self.checks))}"] if self.checks else []
        return ", ".join([*parts, *self.places[:1]])

    def __hash__(self) -> int:
        return hash((self.argument, self.operation, self.call, self.reach, self.checks, self.targets))

    @property
    def by_code(self) -> bool:
        """The code decides the target, not the caller."""
        return self.argument is None or self.reach == "fixed"

    def same_as(self, other: "Route | None") -> bool:
        """Equal in everything but its place in the code."""
        return other is not None and (self.reach, self.checks, self.targets, self.limit, self.origins) == (other.reach, other.checks, other.targets, other.limit, other.origins)

    def keys(self) -> set[str | None]:
        """What the fixed targets are compared by. One that can be several things is compared one by one."""
        return {key for target in self.targets for key in target_keys(self.operation or "", target)}


def routes(paths: list[ArgumentPath]) -> dict[tuple, Route]:
    grouped: dict[tuple, list[ArgumentPath]] = {}
    for path in paths:
        grouped.setdefault(path.key(), []).append(path)
    merged = {}
    for key, group in grouped.items():
        limits = [path.limit for path in group]
        merged[key] = Route(*key, reach=max((path.reach for path in group), key=_WIDEST.index),
                            checks=frozenset.intersection(*(frozenset(path.checks) for path in group)),
                            targets=frozenset(path.target for path in group), limit=limits[0] if all(limit == limits[0] for limit in limits) else None,
                            places=tuple(sorted({f"{path.file}:{path.line}" for path in group if path.file})),
                            origins=frozenset(path.origin or _written(path) for path in group if unreadable(path) or (path.origin and path.operation)))
    return dict(sorted(merged.items(), key=lambda item: tuple(part or "" for part in item[0])))


def unreadable(path: ArgumentPath) -> bool:
    """Part of what this path acts on is not in the record, so that equal texts do not mean equal targets."""
    if path.operation is None:                      # what is handed to a call nobody recognises is compared with all other calls
        return has_generic_start(path.checks) or not explained(path.target or "")
    if path.reach == "unknown" or has_generic_start(path.checks):
        return True
    if path.argument is not None and path.reach != "fixed":
        return False
    if path.target is None or not path.operation.startswith("network"):
        return path.target is None or not explained(path.target)
    # For a web address the host decides where data goes. A page that is not in the record cannot send it elsewhere.
    parts = EXPLAINED.sub("https://environment", path.target).split(" | ")
    return any(CONFIGURED in part.partition("://")[0] + _host(part) if "://" in part else number == 0 or CONFIGURED in part for number, part in enumerate(parts))


def _written(path: ArgumentPath) -> str:
    """Stands for the origin of a target that is only a written default, which a caller can replace: the hand-over is a call, and all calls are compared."""
    target = EXPLAINED.sub("", path.target or "")
    return f"={path.target}" if CONFIGURED in target and CONFIGURED not in _DEFAULT.sub("", target) and not has_generic_start(path.checks) and path.reach != "unknown" else ""


def _host(address: str) -> str:
    return re.split(r"[/?#]", address.partition("://")[2], maxsplit=1)[0]


def has_generic_start(checks: Iterable[str]) -> bool:
    """The code puts something in front of the argument, and the record does not say what."""
    return any(check.startswith("start:") and check.endswith(" chosen by the code") for check in checks)


def operations(tool: ToolProfile) -> set[str]:
    return {path.operation for path in tool.paths if path.operation} | {sink.kind for sink in tool.observed.sinks}


@dataclass
class _Match:
    """One route of the update next to the approved route it is compared with."""
    before: Route | None
    after: Route
    lost: list[Outcome] = field(default_factory=list)       # approved checks that were removed or changed on the way

    @property
    def gain(self) -> int:
        """3 reaches further, 1 can no longer be told, 0 neither."""
        if self.before is None:
            return 3
        if self.after.reach == "unknown":
            return 0 if self.before.reach in ("open", "unknown") else 1
        return 3 if RANK[self.after.reach] > RANK.get(self.before.reach, 1) else 0

    def loss(self) -> tuple[int, int]:
        worst = max([self.gain, *(2 if outcome.result == "removed" else 1 for outcome in self.lost)])
        return worst, len(self.lost)


class ReachComparison:
    """Findings about arguments and operations. `proven` names the routes of the update that reach no further than an approved one."""

    def __init__(self, old: ToolProfile, new: ToolProfile):
        self.old, self.new = old, new
        self.before, self.after, self.known = routes(old.paths), routes(new.paths), operations(old)
        self.old_checks, self.new_checks = (CheckSet(tool.checks, tool.constants, guards={raw for route in found.values() for raw in route.checks})
                                            for tool, found in ((old, self.before), (new, self.after)))
        self.renamed_helpers = renamed_helpers(self.old_checks, self.new_checks)
        self.renamed = self._renamed_arguments()
        self.findings: list[Finding] = []
        self.proven: set[tuple] = set()
        self.told: set[str] = set()                         # approved checks these findings already speak of
        self.stricter: dict[str, Outcome] = {}              # approved checks that provably stop one argument more often
        self.dropped: list[tuple[KeptLimit, Finding, bool]] = []
        self._new_operations()
        self._arguments()
        self._unknown_calls()
        self._gone()
        self._targets()
        self._undecided()

    # ------------------------------------------------------------ helpers

    def _add(self, finding: str, grade: str, detail: str, argument: str | None = None, operation: str | None = None, before="", after="") -> Finding:
        self.findings.append(Finding(code=finding, grade=grade, argument=argument, operation=operation, detail=detail,
                                     before=_text(before), after=_text(after)))
        return self.findings[-1]

    def _prove(self, route: Route) -> None:
        self.proven.add((route.argument, route.operation, route.call))

    def _renamed_arguments(self) -> dict[str, str]:
        """New name to approved name, when one argument took over exactly what another one reached."""
        def used(all_routes: dict[tuple, Route]) -> dict[str, frozenset]:
            found: dict[str, set] = {}
            for route in all_routes.values():
                if route.argument:
                    found.setdefault(route.argument, set()).add((route.operation, route.call))
            return {name: frozenset(reached) for name, reached in found.items()}

        gone = {name: reached for name, reached in used(self.before).items() if name not in self.new.declared.params and name in self.old.declared.params}
        came = {name: reached for name, reached in used(self.after).items() if name not in self.old.declared.params and name in self.new.declared.params}
        renamed = {}
        for name, reached in sorted(came.items()):
            match = next((other for other in sorted(gone) if gone[other] == reached and other not in renamed.values()), None)
            if match:
                renamed[name] = match
        return renamed

    def _origin(self, argument: str | None) -> str | None:
        return self.renamed.get(argument, argument)

    def _earlier(self) -> str:
        return "the approved version could not" if self.old.followed else "Plumbline did not see this in the approved version, which it could follow only in part"

    # ------------------------------------------------------------ findings

    def _new_operations(self) -> None:
        for operation in sorted(operations(self.new) - self.known):
            found = [route for route in self.after.values() if route.operation == operation]
            targets = sorted({target for route in found for target in route.targets if target and route.by_code})
            for argument in sorted({route.argument for route in found if not route.by_code}) or [None]:
                who = f", and {code(argument)} decides {WHICH[operation]}" if argument else f" ({listed(targets, show=place)})" if targets else ""
                seen = [route for route in found if argument in (None, route.argument)] or [f"{sink.kind} {sink.file}:{sink.line}" for sink in self.new.observed.sinks if sink.kind == operation]
                self._add("NEW_OPERATION", "BLOCK", f"The tool can now {CAN[operation]}{who}; {self._earlier()}.", argument, operation, after=seen)

    def _arguments(self) -> None:
        groups: dict[tuple[str, str], list[_Match]] = {}
        for route in self.after.values():
            if not route.by_code and route.operation in self.known:
                match = self._match(route)
                groups.setdefault((route.argument, route.operation), []).append(match)
                if match.before and match.gain == 0 and not match.lost and _within(match.before.limit, route.limit) and not self._other_origin(route):
                    self._prove(route)
        for (argument, operation), matches in groups.items():
            worst = max(matches, key=_Match.loss)
            before, after = [match.before for match in matches if match.before], [match.after for match in matches]
            finding = None
            if worst.gain == 3:
                finding = self._gained(argument, operation, worst, before, after)
            elif worst.gain == 1:
                self._add("EVIDENCE_LOST", "REVIEW", f"Plumbline could see what limits {code(argument)} when it decides {WHICH[operation]}; in the update it cannot.", argument, operation, before, after)
            self._lost_checks(argument, operation, matches, finding)
            self._changed_limits(argument, operation, matches, finding)

    def _match(self, route: Route) -> _Match:
        argument = self._origin(route.argument)
        same_call = self.before.get((argument, route.operation, route.call))
        candidates = [same_call] if same_call else [other for other in self.before.values() if (other.argument, other.operation) == (argument, route.operation)]
        matches = [self._compare(other, route) for other in candidates]
        return min(matches, key=_Match.loss, default=_Match(None, route))

    def _compare(self, before: Route, after: Route) -> _Match:
        narrower = after.reach in RANK and before.reach in RANK and RANK[after.reach] < RANK[before.reach]
        outcomes, added = compare_checks(CheckSet.on_the_way(before.checks, self.old_checks.values), CheckSet.on_the_way(after.checks, self.new_checks.values), self.renamed_helpers)
        lost = []
        for outcome in outcomes:
            check = outcome.check
            if outcome.result == "kept":
                continue
            if outcome.result == "stricter":
                self.stricter[check.raw] = outcome
                continue
            now = places(check, self.old_checks, self.new_checks, self.renamed_helpers) if check.kind == "condition" else int(check in self.new_checks)
            if now:
                # Moved into a helper: that helper is new, it stands on this way, and the condition stands in as many places as before.
                new_helper = any(other.kind == "helper" and other not in self.old_checks for other in added)
                if check.kind == "condition" and new_helper and now >= self.old_checks.conditions.get(check.detail, 1):
                    continue
                outcome = Outcome(check, "changed", why="elsewhere")
            elif outcome.result == "removed" and (narrower or (added and after.reach == before.reach == "limited")):
                outcome = Outcome(check, "changed", added[0] if added else None)      # still restricted, in another way
            lost.append(outcome)
        return _Match(before, after, lost)

    def _gained(self, argument: str, operation: str, worst: _Match, before: list[Route], after: list[Route]) -> Finding:
        if worst.before is None:
            fixed = any(route.argument is None and route.operation == operation and key not in self.after for key, route in self.before.items())
            detail = f"The code decided {WHICH[operation]}; now {code(argument)} decides." if fixed \
                else f"{code(argument)} now decides {WHICH[operation]}; in the approved version it did not."
            if worst.after.reach == "limited":
                detail = f"{code(argument)} now decides, within a limit, {WHICH[operation]}; in the approved version it did not."
            return self._add("NEW_REACH", "REVIEW" if worst.after.reach == "unknown" else "BLOCK", detail, argument, operation, before, after)
        if worst.before.reach == "unknown":
            return self._add("NEW_REACH", "REVIEW", f"{code(argument)} decides {WHICH[operation]}; Plumbline could not tell this for the approved version.", argument, operation, before, after)
        if worst.after.checks - worst.before.checks and not worst.lost:
            return self._add("CHECK_CHANGED", "REVIEW", f"The check that limited {code(argument)} was rewritten, and Plumbline cannot tell whether it still limits {WHICH[operation]}.", argument, operation, before, after)
        return self._add("NEW_REACH", "BLOCK", f"{code(argument)} could only {wording.within(worst.before.limit, operation)}; now it can {ANY[operation]}.", argument, operation, before, after)

    def _lost_checks(self, argument: str, operation: str, matches: list[_Match], finding: Finding | None) -> None:
        lost = {outcome.check.raw: (outcome, match) for match in matches for outcome in match.lost}
        self.told |= set(lost)
        reached = finding is not None and finding.code == "NEW_REACH"      # that sentence already speaks of the limit
        self.findings += wording.check_findings([outcome for outcome, match in lost.values() if not (reached and match.before and describes(match.before.limit, outcome.check))], argument, operation)

    def _changed_limits(self, argument: str, operation: str, matches: list[_Match], finding: Finding | None) -> None:
        for match in matches:
            if match.before is None or match.before.limit is None:
                continue
            old, new = match.before.limit, match.after.limit
            if _within(old, new):
                continue
            about = finding
            if new is not None:
                words = f"{code(argument)} could only {wording.within(old, operation)}; now it can {wording.within(new, operation)}."
                more = sorted(set(new.values) - set(old.values))
                if old.kind == new.kind == "values":
                    words = f"The fixed list for {code(argument)} now also contains {listed(more)}." if more else f"Plumbline can no longer compare the fixed list for {code(argument)}."
                about = self._add("CHECK_CHANGED", "REVIEW", words, argument, operation, old.source, new.source)
                self.told |= {check.raw for check in self.old_checks.of("limit") if describes(old, check)}
            elif about is None:
                about = self._add("CHECK_CHANGED", "REVIEW", f"{code(argument)} could only {wording.within(old, operation)}; in the update Plumbline cannot read this limit.", argument, operation, old.source, "")
            if old.folder or old.values:
                self.dropped.append((KeptLimit(argument=argument, operation=operation, limit=old), about, all(describes(old, outcome.check) for outcome in match.lost)))

    def _unknown_calls(self) -> None:
        """Calls whose effect nobody knows. The same call is only the approved one with the same checks, limits and fixed values on the way."""
        self.new_calls: dict[str, list[Route]] = {}
        for route in self.after.values():
            if route.operation is not None:
                continue
            before = self.before.get((self._origin(route.argument), None, route.call))
            if before is None:
                self.new_calls.setdefault(route.argument or "", []).append(route)
                continue
            match, told = self._compare(before, route), len(self.findings)
            self._lost_checks(route.argument, None, [match], None)
            what, call = code(route.argument) if route.argument else "what the code hands", code(route.call)
            if not _within(before.limit, route.limit):
                self._add("CHECK_CHANGED", "REVIEW", f"The limit for {what} on its way to {call} is not the approved one, or cannot be read.", route.argument, None, before, route)
            if not route.targets <= before.targets:
                self._add("NEW_TARGET", "REVIEW", f"The tool now calls {call} with other fixed values: {listed(sorted(filter(None, route.targets - before.targets)) or ['not recorded'])}.", route.argument, None, before, route)
            wider = RANK.get(route.reach, 1) > RANK.get(before.reach, 1) or (route.reach == "unknown") > (before.reach == "unknown")
            if wider and len(self.findings) == told:
                self._add("CHECK_CHANGED", "REVIEW", f"Plumbline could see that {what} was limited on its way to {call}; in the update it cannot.", route.argument, None, before, route)
            if not self._same_decider(before, route) and len(self.findings) == told:
                self._add("NOT_FOLLOWED", "REVIEW", f"Plumbline cannot tell all of what {call} is called with, and the code that decides it is not the same as in the approved version, or cannot be compared.",
                          route.argument, None, before, route)
            if len(self.findings) == told:
                self._prove(route)

    def _gone(self) -> None:
        """An approved way to an operation that the update does not show. Less reach is fine, but only if the update was followed."""
        current = {old: new for new, old in self.renamed.items()}
        reached = {(self._origin(route.argument), route.operation) for route in self.after.values()}
        self.lost: set[Route] = set()                       # operations whose decider can no longer be told
        told: set[str] = set()
        for argument, operation in sorted({(route.argument, route.operation) for route in self.before.values() if route.operation} - reached, key=str):
            name = current.get(argument, argument)
            before = [route for route in self.before.values() if (route.argument, route.operation) == (argument, operation)]
            calls = self.new_calls.get(name or "", []) if argument else []
            unclear = [route for key, route in self.after.items() if route.operation == operation and route.argument is None and route.reach == "unknown" and key not in self.before]
            who = f"{code(name)} decides {WHICH[operation]}" if argument else f"the code decides {WHICH[operation]}"
            if calls:
                told.add(name or "")
                self._add("EVIDENCE_LOST", "REVIEW", f"{code(name)} used to decide {WHICH[operation]}; it now goes to {_calls(calls)}, which Plumbline does not recognise, so this can no longer be checked.",
                          name, operation, before, calls)
            elif argument and unclear:
                self.lost |= set(unclear)
                self._add("EVIDENCE_LOST", "REVIEW", f"Plumbline could see that {who}; in the update it cannot tell who decides.", name, operation, before, unclear)
            elif not self.new.followed or not self.after:
                self._add("EVIDENCE_LOST", "REVIEW", f"Plumbline could see that {who}; in the update it no longer sees this operation.", name, operation, before, reasons_in_words(self.new, 5))
        for argument, calls in sorted(self.new_calls.items()):
            if argument in told:
                continue
            words = f"{code(argument)} now also goes to {_calls(calls)}" if argument else f"The tool now also calls {_calls(calls)}"
            self._add("NEW_UNKNOWN_CALL", "REVIEW", f"{words}, which Plumbline does not recognise, so its effect is not known.", argument or None, None, "", calls)

    def _targets(self) -> None:
        """Targets decided by the code itself: a new host, file or command of a kind the tool already used."""
        for operation in sorted(self.known & operations(self.new)):
            routes_there = [route for route in self.before.values() if route.operation == operation]
            # A host that an argument could already reach is known as well: there the code decides less than the caller did.
            approved = {key for route in routes_there for key in (route.keys() if route.by_code else _hosts_on_the_way(route))}
            before = set(approved)
            for route in self.after.values():
                if route.operation != operation or not route.by_code:
                    continue
                keys = route.keys() - ({None} if self._same_origin(route) else set())
                if keys <= approved and not self._other_origin(route):
                    self._prove(route)
                for key in sorted(keys, key=lambda item: item or ""):
                    if key in before or route in self.lost:
                        continue
                    before.add(key)
                    detail = f"The tool now also {DOES[operation]} at {place(key)}, which the approved version did not use." if operation.startswith("network") and key \
                        else f"The tool now also {DOES[operation]} with a {TARGET[operation]} the approved version did not use: {place(key)}." if key \
                        else f"The tool now also {DOES[operation]} through {code(route.call)}, and Plumbline cannot tell which {TARGET[operation]}."
                    self._add("NEW_TARGET", "REVIEW", detail, None, operation, sorted(filter(None, before - {key})), route)

    def _approved_origins(self, route: Route) -> set[str]:
        return {origin for other in self.before.values() if (other.argument, other.operation) == (self._origin(route.argument), route.operation) for origin in other.origins}

    def _same_origin(self, route: Route) -> bool:
        """A target that cannot be read is the approved one when the code that decides it has not changed."""
        return bool(route.origins) and all(route.origins) and route.origins <= self._approved_origins(route)

    def _other_origin(self, route: Route) -> bool:
        """The code that decides the target is known for both versions and differs, whatever the rest of the record says."""
        approved = self._approved_origins(route) - {""}
        return bool(approved) and bool(route.origins - approved - {""})

    def _same_decider(self, before: Route, after: Route) -> bool:
        """For one call: is the code that decides what the record does not show the approved one?"""
        if after.origins - before.origins - {""} and before.origins - {""}:
            return False
        return not after.origins or not code_changed(self.old, self.new) or (all(after.origins) and after.origins <= before.origins)

    def unclear(self) -> list[tuple[str, list[Route]]]:
        """Operations whose target cannot be told in changed code: "no difference" would only mean that nothing was compared."""
        settled = not code_changed(self.old, self.new)
        found = []
        for operation in sorted(self.known & operations(self.new)):
            routes_there = [route for route in self.after.values() if route.operation == operation]
            blind = [route for route in routes_there if self._other_origin(route) or (not settled and route.origins and not self._same_origin(route))]
            if blind or not (routes_there or settled):
                found.append((operation, blind))
        return found

    def _undecided(self) -> None:
        for operation, blind in self.unclear():
            if not any(finding.operation == operation for finding in self.findings):
                argument = next((route.argument for route in blind if route.argument), None)
                hidden = f"what the code puts in front of {code(argument)} when it decides {WHICH[operation]}" if blind and all(has_generic_start(route.checks) for route in blind) else WHICH[operation]
                self._add("NOT_FOLLOWED", "REVIEW", f"Plumbline cannot tell {hidden}, and the code that decides it is not the same as in the approved version, or cannot be compared.",
                          argument, operation, [route for route in self.before.values() if route.operation == operation], blind)


def _calls(calls: list[Route]) -> str:
    return listed(sorted({route.call for route in calls}))


def _text(value) -> str:
    return "\n".join(str(item) for item in value)[:2_000] if isinstance(value, (list, tuple)) else str(value)


def target_key(operation: str, target: str | None) -> str | None:
    """What makes a fixed target new: the host of a web address, or the whole text where no host can be told. None when nothing is recorded."""
    if target is None or not operation.startswith("network"):
        return target
    if target.startswith(CONFIGURED):
        return target.partition(">")[0] + ">"                  # the address comes from the configuration; the page after it is not a new host
    try:
        return urlsplit(target).netloc.rpartition("@")[2].lower() or target
    except ValueError:
        return target


def target_keys(operation: str, target: str | None) -> set[str | None]:
    """A web address that can be several is compared one by one. The scanner writes `{a | b}/page` as `a | b/page`, so a part without a host only continues the one before."""
    parts = target.split(" | ") if target and operation.startswith("network") else [target]
    return {target_key(operation, part) for number, part in enumerate(parts) if number == 0 or "://" in part or part.startswith(CONFIGURED)}


def _hosts_on_the_way(route: Route) -> set[str]:
    """Hosts of the addresses that the code puts in front of an argument."""
    starts = [raw.partition(":")[2] for raw in route.checks if raw.startswith("start:")] if (route.operation or "").startswith("network") else []
    return {key for start in starts if "://" in start for key in target_keys(route.operation or "", start) if key}


def describes(limit: ArgumentLimit | None, check: CheckId) -> bool:
    """Is this the check that the limit was read from?"""
    if limit is None:
        return False
    if check.kind == "lookup":
        return limit.kind == "values"
    if limit.folder and limit.folder in check.detail:
        return True
    return bool(set(names(limit.source)) & ({check.name} if check.kind == "limit" else set(names(check.detail))))


def _within(old: ArgumentLimit | None, new: ArgumentLimit | None) -> bool:
    """Does the update keep the approved limit, or a tighter one?"""
    return old is None or _same_limit(old, new) or _tighter(old, new)


def _same_limit(old: ArgumentLimit, new: ArgumentLimit | None) -> bool:
    """Equal in what it allows. A limit whose folder or values cannot be read is only equal when its source text is."""
    if new is None or (old.kind, old.folder, sorted(old.values)) != (new.kind, new.folder, sorted(new.values)):
        return False
    return bool(old.folder or old.values) or (bool(old.source) and old.source == new.source)


def _tighter(old: ArgumentLimit, new: ArgumentLimit | None) -> bool:
    """True only when the new limit is certainly inside the old one."""
    if new is None or old.kind != new.kind:
        return False
    if old.kind == "values":
        return bool(new.values) and set(new.values) <= set(old.values)
    if not old.folder or not new.folder or ".." in PurePosixPath(new.folder).parts or not PurePosixPath(new.folder).is_absolute():
        return False
    return PurePosixPath(new.folder).is_relative_to(PurePosixPath(old.folder))
