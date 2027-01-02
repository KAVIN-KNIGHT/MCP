"""One question for one cause: stopped tools that wait because of the very same change.

A helper that many tools share often changes once, and every one of these tools then waits. Tools are put together only
when nothing differs between them that a person would have to look at:

- the same functions changed, from the same old code to the same new code;
- the comparison found the same things, word for word except for the line they stand in, and compared with the same approved version;
- they can do the same kinds of things: a tool that only reads is never put together with one that deletes;
- their definitions did not change, and no other question about them is open.

So a group never hides a difference the comparison found. What it cannot show is a difference the comparison did not
find: the same changed helper can matter more in one tool than in another. That is why every tool is listed by name, and
why the decision is stored for each tool on its own, as if it had been made one by one.
"""
import hashlib
import json
import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass

from plumbline.common.protocols import Service
from plumbline.common.schemas import CapabilityProfile, Finding, ToolDiff, ToolProfile, ToolState


# Where a route ends in the code. Two tools that stand in different lines can still have the same reason.
_PLACE = re.compile(r", [^\s,]+\.pyi?:\d+$", re.M)


@dataclass(frozen=True)
class Cause:
    """Stopped tools with one reason in common. `key` names exactly these tools and this reason."""
    key: str
    tools: tuple[str, ...]
    changed: tuple[str, ...]            # functions whose code differs, as the scan names them
    findings: tuple[Finding, ...]       # the same for every tool in the group
    grade: str
    baseline_version: int


def causes(service: Service, server_id: str, version_id: int) -> list[Cause]:
    """Groups of at least two tools that wait in this version, largest first."""
    report, profile = service.diff(server_id, version_id), service.profile(server_id, version_id)
    if report is None or profile is None:
        return []
    states = service.states(server_id, version_id)
    # A question that says more than the comparison does, for example what a call tried to reach, has to be read on its own.
    # That holds also when nobody answered it in time.
    asked = {item.tool for item in service.store.requests(server_id, None) if item.version_id == version_id and item.status in ("pending", "expired")
             and (item.kind != "tool" and item.status == "pending" or item.tool not in states or item.kind == "tool" and set(item.reasons) - set(states[item.tool].reasons))}
    approved = {version: service.profile(server_id, version) for version in {diff.baseline_version for diff in report.tools} if version is not None}
    return group(states, report.tools, profile, approved, asked, f"{server_id}\n{profile.source_hash}")


def group(states: Mapping[str, ToolState], diffs: Iterable[ToolDiff], profile: CapabilityProfile, approved: Mapping[int, CapabilityProfile | None],
          asked: Collection[str] = (), about: str = "") -> list[Cause]:
    found: dict[str, list[ToolDiff]] = {}
    for diff in diffs:
        state, before = states.get(diff.tool), approved.get(diff.baseline_version)
        if state is None or state.status != "stopped" or diff.tool in asked or before is None:
            continue
        reason = _reason(diff, state, before.tool(diff.tool), profile.tool(diff.tool))
        if reason:
            found.setdefault(reason, []).append(diff)
    made = [_cause(reason, members, profile, approved, states, about) for reason, members in found.items() if len(members) > 1]
    return sorted(made, key=lambda cause: (-len(cause.tools), cause.tools))


def changed_code(old: ToolProfile, new: ToolProfile) -> dict[str, tuple[str, str]]:
    """{function: (digest before, digest now)} of the reachable code that differs. An empty digest: not there."""
    return {name: (old.reachable.get(name, ""), new.reachable.get(name, "")) for name in sorted({*old.reachable, *new.reachable})
            if old.reachable.get(name) != new.reachable.get(name)}


def _reason(diff: ToolDiff, state: ToolState, old: ToolProfile | None, new: ToolProfile | None) -> str:
    """Everything two tools must have in common. Empty: this tool needs a question of its own."""
    if old is None or new is None or diff.definition_changed or not serious(diff):
        return ""
    code = changed_code(old, new)
    if not code:
        return ""               # settings or something outside the code decided; nobody could say that the cause is one
    return json.dumps([diff.baseline_version, state.grade, _abilities(old), _abilities(new), new.followed, sorted(state.reasons), code, sorted(map(_same, diff.findings))], sort_keys=True)


def _abilities(tool: ToolProfile) -> list[str]:
    return sorted({f"{path.operation} {path.reach}" for path in tool.paths} | {sink.kind for sink in tool.observed.sinks})


def _same(finding: Finding) -> str:
    return finding.model_copy(update={"before": _PLACE.sub("", finding.before), "after": _PLACE.sub("", finding.after)}).model_dump_json()


def serious(diff: ToolDiff) -> list[Finding]:
    return [finding for finding in diff.findings if finding.grade != "COSMETIC"]


def _cause(reason: str, members: list[ToolDiff], profile: CapabilityProfile, approved: Mapping[int, CapabilityProfile | None],
           states: Mapping[str, ToolState], about: str) -> Cause:
    first, tools = members[0], tuple(sorted(diff.tool for diff in members))
    code = changed_code(approved[first.baseline_version].tool(first.tool), profile.tool(first.tool))
    key = hashlib.sha256("\n".join([about, reason, *tools]).encode("utf-8", "surrogatepass")).hexdigest()[:10]
    return Cause(key, tools, tuple(code), tuple(serious(first)), states[first.tool].grade or "REVIEW", first.baseline_version)
