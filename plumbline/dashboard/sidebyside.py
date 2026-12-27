"""Argument paths in words, and the same path in two versions on one row.

Paths are merged the way the update comparison merges them, and a row takes its severity from the comparison's
findings. So this view explains a grade; it never judges on its own.
"""
import difflib
import re
from collections.abc import Callable, Iterable

from plumbline.common.schemas import ArgumentLimit, ArgumentPath, Finding
from plumbline.dashboard import wording
from plumbline.dashboard.snapshot import GRADE_ORDER
from plumbline.update.reach import RANK, Route, routes

TONES = {"BLOCK": "stop", "REVIEW": "ask", "COSMETIC": "ok"}
_WORST = ("stop", "ask", "ok", "")
_ABOUT_DEFINITION = {"DEFINITION_CHANGED", "SCHEMA_WIDENED"}
_LABELS = {
    "new": "new", "gone": "no longer there", "unclear": "cannot tell any more", "wider": "reaches further", "check_gone": "check gone",
    "check_changed": "check changed", "limit_changed": "limit changed", "target": "new target", "narrower": "reaches less",
    "check_added": "check added", "renamed": "argument renamed", "call": "through another call", "same": "same",
}


def sides(paths: list[ArgumentPath]) -> list[dict]:
    """The paths of one version, widest reach first."""
    order = {"open": 0, "unknown": 1, "limited": 2, "fixed": 3}
    found = sorted(routes(paths).values(), key=lambda route: (route.operation is None, order[route.reach]))
    return [{**side(route), "checks": [wording.check(identity) for identity in _restrictions_first(route.checks)]} for route in found]


def side(route: Route) -> dict:
    label, note = wording.REACH[route.reach]
    targets = sorted(filter(None, route.targets))
    return {
        "text": wording.decides(route.argument, route.operation, route.reach, route.call), "can": wording.can(route.operation) if route.operation else "",
        "known": route.operation is not None, "call": wording.call(route.call) if route.operation else "",
        "reach": route.reach, "reach_label": label, "reach_note": note,
        "targets": [wording.place(target) for target in targets[:3]], "more_targets": max(0, len(targets) - 3),
        "limit": limit(route.limit), "places": [wording.one_line(place, 120) for place in route.places[:2]], "more_places": max(0, len(route.places) - 2),
    }


def limit(rule: ArgumentLimit | None) -> str:
    if rule is None:
        return ""
    if rule.kind == "folder":
        return f"Only inside {wording.place(rule.folder or rule.source or 'a configured folder')}"
    if rule.values:
        return f"Only {wording.listing([f'`{wording.one_line(value, 60)}`' for value in rule.values], 5)}"
    return f"Only values listed in `{wording.one_line(rule.source, 160)}`"


def pairs(before: list[ArgumentPath], after: list[ArgumentPath], findings: Iterable[Finding]) -> list[dict]:
    """Each path of the update next to the approved path it belongs to, most serious first."""
    findings = list(findings)
    old, new = list(routes(before).values()), list(routes(after).values())
    found: list[tuple[Route | None, Route | None]] = []
    for same in (_exact, _other_call, _other_name):
        for route in list(new):
            partner = next((item for item in old if same(item, route, before, after)), None)
            if partner is not None:
                found.append((partner, route))
                old.remove(partner)
                new.remove(route)
    found += [(None, route) for route in new] + [(route, None) for route in old]
    rows = [_row(left, right, findings) for left, right in found]
    return sorted(rows, key=lambda row: (_WORST.index(row["tone"]), row["change"] == "same"))


def _exact(old: Route, new: Route, *_) -> bool:
    return (old.argument, old.operation, old.call) == (new.argument, new.operation, new.call)


def _other_call(old: Route, new: Route, *_) -> bool:
    """The same operation through another call. Two calls nobody knows have nothing in common."""
    return old.operation is not None and (old.argument, old.operation) == (new.argument, new.operation)


def _other_name(old: Route, new: Route, before: list[ArgumentPath], after: list[ArgumentPath]) -> bool:
    """The same operation and call, where one input took the place of another."""
    return (old.operation, old.call) == (new.operation, new.call) and bool(old.argument and new.argument) \
        and old.argument not in {path.argument for path in after} and new.argument not in {path.argument for path in before}


def _row(before: Route | None, after: Route | None, findings: list[Finding]) -> dict:
    change = _change(before, after)
    shown = after or before
    about = [finding for finding in findings if (finding.argument, finding.operation) == (shown.argument, shown.operation) and finding.code not in _ABOUT_DEFINITION]
    if after is None:
        about = [finding for finding in about if finding.code == "EVIDENCE_LOST"]      # other findings are about what came, not about what went
    checks = _check_rows(before, after, about, findings) if before and after else _single_checks(before, after)
    grade = min((finding.grade for finding in about), key=GRADE_ORDER.__getitem__, default=None)
    # Without a finding, the comparison looked at this difference and did not count it. A finding can also name a check
    # without its argument; then the line of that check has the tone, and its row takes it over.
    tone = min([TONES[grade] if grade else "", *(check["tone"] for check in checks)], key=_WORST.index) if change != "same" else ""
    label = "checks written differently" if not tone and change in ("check_gone", "check_changed") else _LABELS[change]
    return {
        "change": change, "label": label, "tone": tone, "before": side(before) if before else None, "after": side(after) if after else None,
        "checks": checks,
    }


def _change(before: Route | None, after: Route | None) -> str:
    if before is None or after is None:
        return "new" if before is None else "gone"
    if after.reach == "unknown" and before.reach != "unknown":
        return "unclear"
    old, new = RANK.get(before.reach), RANK.get(after.reach)
    if old is not None and new is not None and new != old:
        return "wider" if new > old else "narrower"
    lost, gained = before.checks - after.checks, after.checks - before.checks
    if lost:
        return "check_changed" if gained else "check_gone"
    if before.limit is not None and before.limit != after.limit:
        return "limit_changed"
    if after.targets - before.targets:
        return "target"
    if gained:
        return "check_added"
    if before.argument != after.argument:
        return "renamed"
    return "same" if before.call == after.call else "call"


def _check_rows(before: Route, after: Route, about: list[Finding], findings: list[Finding]) -> list[dict]:
    """Checks of both versions, line by line, so a missing one leaves a visible gap."""
    lost, gained, rows = sorted(before.checks - after.checks), sorted(after.checks - before.checks), []
    whole = next((finding for finding in about if finding.code == "NEW_REACH"), None)      # says that the way is open, so every lost check counts
    for identity in lost:
        own = next((finding for finding in findings if finding.code in ("CHECK_REMOVED", "CHECK_CHANGED") and identity in finding.before.split("\n")), whole)
        now = [text for text in own.after.split("\n") if text in gained] if own and own.code == "CHECK_CHANGED" else []
        if now:
            other = max(now, key=lambda text: difflib.SequenceMatcher(None, identity, text).ratio())
            gained.remove(other)
            left, right = checks_side_by_side(identity, other)
            rows.append({"state": "changed", "tone": TONES[own.grade], "before": left, "after": right})
            continue
        rows.append({"state": "gone", "tone": TONES[own.grade] if own else "", "before": wording.check(identity), "after": None})
    rows += [{"state": "new", "tone": "ok" if not lost else "", "before": None, "after": wording.check(identity)} for identity in gained]
    for identity in _restrictions_first(before.checks & after.checks):
        # The condition is the same, but a list or number it uses may not be.
        moved = next((finding for finding in findings if any(re.search(rf"\b{re.escape(name)}\b", identity) for name in _limit_names(finding))), None)
        rows.append({"state": "limit" if moved else "same" if not identity.startswith("start:") else "begins", "tone": TONES[moved.grade] if moved else "",
                     "before": wording.check(identity), "after": wording.check(identity)})
    return rows


def _limit_names(finding: Finding) -> list[str]:
    return re.findall(r"^(?:limit:)?\s*(\w+) = ", finding.before, re.M) if finding.code == "CHECK_CHANGED" else []


def _single_checks(before: Route | None, after: Route | None) -> list[dict]:
    route, key = (before, "before") if before else (after, "after")
    return [{"state": "alone", "tone": "", "before": None, "after": None, key: wording.check(identity)} for identity in _restrictions_first(route.checks)]


def _restrictions_first(checks: Iterable[str]) -> list[str]:
    return sorted(checks, key=lambda text: (text.startswith("start:"), text))


def checks_side_by_side(old: str, new: str) -> tuple[dict, dict]:
    left, right = wording.check(old), wording.check(new)
    left["parts"], right["parts"] = wording.differences(left["code"], right["code"])
    return left, right


def widest(paths: list[ArgumentPath], keep: Callable[[Route], bool] = lambda route: route.operation is not None) -> list[dict]:
    """One line per kind of operation, with the widest reach anything has on it."""
    order = {"open": 0, "unknown": 1, "limited": 2, "fixed": 3}
    found: dict[str | None, Route] = {}
    for route in filter(keep, routes(paths).values()):
        if route.operation not in found or order[route.reach] < order[found[route.operation].reach]:
            found[route.operation] = route
    return [side(route) for route in sorted(found.values(), key=lambda route: order[route.reach])]
